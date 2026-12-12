#!/usr/bin/env python3
"""Build Xuan Weather-owned Himawari-9 true-colour XYZ tiles from NOAA public HSD."""
from __future__ import annotations
import concurrent.futures, json, math, os, re, shutil, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np
import dask
import s3fs, rasterio
from PIL import Image
from pyresample import create_area_def
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.warp import reproject
from satpy import Scene
from scipy.ndimage import median_filter, convolve

BUCKET="noaa-himawari9"
PRODUCT="AHI-L1b-FLDK"
CHANNELS=("01","02","03","04")
EXPECTED_SEGMENTS={1,2,3,4,5,6}
LOOKBACK_MINUTES=int(os.environ.get("LOOKBACK_MINUTES","180"))
ZOOM_MIN, ZOOM_MAX=2,7
WEST,SOUTH,EAST,NORTH=80.0,0.0,160.0,60.0
OUT=Path(os.environ.get("SATELLITE_OUTPUT","build/satellite"))
FILE_RE=re.compile(r"HS_H09_(\d{8})_(\d{4})_B(01|02|03|04)_FLDK_R\d+_S(\d{2})(\d{2})\.DAT\.bz2$",re.I)

def candidate_slots(now):
    slot=now.replace(minute=(now.minute//10)*10,second=0,microsecond=0)
    for offset in range(10,LOOKBACK_MINUTES+1,10):
        yield slot-timedelta(minutes=offset)

def list_complete_scene(fs):
    for slot in candidate_slots(datetime.now(timezone.utc)):
        prefix=f"{BUCKET}/{PRODUCT}/{slot:%Y/%m/%d/%H%M}/"
        try: keys=fs.ls(prefix)
        except FileNotFoundError: continue
        except Exception as exc:
            print(f"S3 listing failed for {prefix}: {exc}",flush=True); continue
        selected={c:[] for c in CHANNELS}
        segments={c:set() for c in CHANNELS}
        for key in keys:
            m=FILE_RE.fullmatch(key.rsplit("/",1)[-1])
            if not m or m.group(1)+m.group(2)!=slot.strftime("%Y%m%d%H%M"): continue
            channel,segment,total_segments=m.group(3),int(m.group(4)),int(m.group(5))
            if total_segments!=10 or segment not in EXPECTED_SEGMENTS: continue
            selected[channel].append(key); segments[channel].add(segment)
        if all(segments[c]==EXPECTED_SEGMENTS for c in CHANNELS):
            print(f"Using East Asia coverage segments 01-06 from Himawari-9 scene {slot.isoformat()} ({sum(map(len,selected.values()))} files)",flush=True)
            return slot,[key for c in CHANNELS for key in sorted(selected[c])]
        print(f"Scene {slot:%Y%m%d%H%M} incomplete: "+", ".join(f"B{c}:{len(segments[c])}" for c in CHANNELS),flush=True)
    raise RuntimeError(f"No complete East Asia B01-B04 scene in last {LOOKBACK_MINUTES} minutes")

def download_files(fs,keys,folder):
    folder.mkdir(parents=True,exist_ok=True)
    def one(key):
        target=folder/key.rsplit("/",1)[-1]
        fs.get(key,str(target))
        if not target.exists() or target.stat().st_size<1024: raise RuntimeError(f"Bad segment: {target.name}")
        return target
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool: return list(pool.map(one,keys))

def mercator_xy(lon,lat):
    radius=6378137.0
    lat=max(-85.05112878,min(85.05112878,lat))
    return radius*math.radians(lon),radius*math.log(math.tan(math.pi/4+math.radians(lat)/2))

def tile_x(lon,z): return int(math.floor((lon+180)/360*(2**z)))
def tile_y(lat,z):
    lat=math.radians(max(-85.05112878,min(85.05112878,lat)))
    return int(math.floor((1-math.asinh(math.tan(lat))/math.pi)/2*(2**z)))

def tile_bounds(z,x,y):
    n=2**z
    west=x/n*360-180; east=(x+1)/n*360-180
    north=math.degrees(math.atan(math.sinh(math.pi*(1-2*y/n))))
    south=math.degrees(math.atan(math.sinh(math.pi*(1-2*(y+1)/n))))
    return mercator_xy(west,south)+mercator_xy(east,north)

def render_tiles(geotiff,timestamp,out_dir):
    """Warp once per zoom into a regional mosaic, then cut 256px tiles."""
    root=out_dir/"tiles"/str(timestamp)
    root.mkdir(parents=True,exist_ok=True)
    total=0
    with rasterio.open(geotiff) as src:
        if src.crs is None or src.count<3:
            raise RuntimeError("GeoTIFF must contain georeferenced RGB bands")
        rgb=src.read([1,2,3],out_dtype="float32")
        finite=np.all(np.isfinite(rgb),axis=0)
        if not finite.any():
            raise RuntimeError("No valid pixels in true-colour image")
        p999=float(np.nanpercentile(rgb[:,finite],99.9))
        normalized=p999<=1.5
        valid_max=1.5 if normalized else 255.0
        plausible=finite & np.all((rgb>=0.0)&(rgb<=valid_max),axis=0)
        if int(plausible.sum())<1000:
            raise RuntimeError("Too few physically plausible RGB pixels after fill-value masking")
        scale=255.0 if normalized else 1.0
        rgb=np.clip(np.nan_to_num(rgb,nan=0.0,posinf=0.0,neginf=0.0)*scale,0,255).astype(np.uint8)
        luminance=(0.2126*rgb[0].astype(np.float32)
                   +0.7152*rgb[1].astype(np.float32)
                   +0.0722*rgb[2].astype(np.float32))
        local_median=median_filter(luminance,size=3,mode="nearest")
        bright_outlier=(luminance>local_median+76.0)&(luminance>190.0)&(local_median<95.0)
        neighbor_count=convolve(bright_outlier.astype(np.uint8),np.ones((3,3),dtype=np.uint8),mode="constant",cval=0)
        isolated_speckles=bright_outlier&(neighbor_count<=2)
        valid_mask=plausible&~isolated_speckles
        rgb[:,~valid_mask]=0
        alpha_src=(valid_mask & (np.max(rgb,axis=0)>0)).astype(np.uint8)*255
        print(f"RGB mask: {int(plausible.sum())} plausible pixels; removed {int(isolated_speckles.sum())} isolated bright speckles",flush=True)
        for z in range(ZOOM_MIN,ZOOM_MAX+1):
            min_x,max_x=tile_x(WEST,z),tile_x(EAST,z)
            min_y,max_y=tile_y(NORTH,z),tile_y(SOUTH,z)
            first=tile_bounds(z,min_x,min_y)
            last=tile_bounds(z,max_x,max_y)
            mosaic_bounds=(first[0],last[1],last[2],first[3])
            width=(max_x-min_x+1)*256
            height=(max_y-min_y+1)*256
            dst_transform=from_bounds(*mosaic_bounds,width,height)
            mosaic=np.zeros((4,height,width),dtype=np.uint8)
            for band in range(3):
                reproject(source=rgb[band],destination=mosaic[band],
                    src_transform=src.transform,src_crs=src.crs,
                    dst_transform=dst_transform,dst_crs="EPSG:3857",
                    resampling=Resampling.bilinear,src_nodata=0,dst_nodata=0,num_threads=2)
            reproject(source=alpha_src,destination=mosaic[3],
                src_transform=src.transform,src_crs=src.crs,
                dst_transform=dst_transform,dst_crs="EPSG:3857",
                resampling=Resampling.nearest,src_nodata=0,dst_nodata=0,num_threads=2)
            for x in range(min_x,max_x+1):
                left=(x-min_x)*256
                for y in range(min_y,max_y+1):
                    top=(y-min_y)*256
                    tile=mosaic[:,top:top+256,left:left+256]
                    if not np.any(tile[3]): continue
                    target=root/str(z)/str(x)/f"{y}.webp"
                    target.parent.mkdir(parents=True,exist_ok=True)
                    Image.fromarray(np.moveaxis(tile,0,2),mode="RGBA").save(target,format="WEBP",quality=95,method=4)
                    total+=1
            print(f"Zoom {z}: wrote mosaic {width}x{height}",flush=True)
            del mosaic
    if total<5: raise RuntimeError(f"Only {total} non-empty tiles generated; refusing to publish")
    return total

def main():
    mode=os.environ.get("HIMAWARI_MODE","full").lower()
    OUT.mkdir(parents=True,exist_ok=True)
    hsd_dir=OUT/"hsd"
    scene_json=OUT/"scene.json"

    if mode=="prepare":
        fs=s3fs.S3FileSystem(anon=True,client_kwargs={"region_name":"us-east-1"})
        slot,keys=list_complete_scene(fs)
        files=download_files(fs,keys,hsd_dir)
        scene_json.write_text(json.dumps({"timestamp":int(slot.timestamp()),"slot":slot.isoformat()}),encoding="utf-8")
        print(f"Prepared {len(files)} HSD files for {slot.isoformat()}",flush=True)
        return

    if mode=="strip":
        if not scene_json.exists():
            raise RuntimeError("Missing prepared scene.json")
        strip_index=int(os.environ["STRIP_INDEX"])
        if strip_index not in (1,2,3,4):
            raise RuntimeError("STRIP_INDEX must be 1-4")
        files=sorted(str(p) for p in hsd_dir.glob("*.DAT.bz2"))
        if len(files)!=24:
            raise RuntimeError(f"Expected 24 HSD files, found {len(files)}")
        scheduler=os.environ.get("DASK_SCHEDULER","threads")
        workers=max(1,int(os.environ.get("DASK_NUM_WORKERS","1")))
        edges=[0,1365,2730,4095,5461]
        xmin,ymin=mercator_xy(WEST,SOUTH); xmax,ymax=mercator_xy(EAST,NORTH)
        full_width,full_height=4096,5461
        a,b=edges[strip_index-1],edges[strip_index]
        ytop=ymax-a*(ymax-ymin)/full_height
        ybottom=ymax-b*(ymax-ymin)/full_height
        area=create_area_def(f"xuan_east_asia_strip_{strip_index}","EPSG:3857",
            area_extent=(xmin,ybottom,xmax,ytop),shape=(b-a,full_width))
        with dask.config.set(scheduler=scheduler,num_workers=workers):
            scene=Scene(filenames=files,reader="ahi_hsd")
            print(f"Loading Satpy true_color for checkpoint strip {strip_index}",flush=True)
            scene.load(["true_color"])
            regional=scene.resample(area,resampler="bilinear")
            target=OUT/f"strip-{strip_index}.tif"
            regional.save_dataset("true_color",filename=str(target),writer="geotiff")
            with rasterio.open(target,"r+") as dst:
                if dst.count<3 or (dst.width,dst.height)!=(full_width,b-a):
                    raise RuntimeError(f"Invalid strip dimensions: {dst.width}x{dst.height}")
                data=dst.read([1,2,3],out_dtype="float32")
                data[~np.isfinite(data)]=0.0
                dst.write(data,indexes=[1,2,3])
            if target.stat().st_size<100_000:
                raise RuntimeError(f"Strip {strip_index} file too small")
            print(f"Checkpoint strip {strip_index}/4 saved: {target.stat().st_size} bytes",flush=True)
        return

    if mode=="merge":
        if not scene_json.exists():
            raise RuntimeError("Missing scene.json")
        meta=json.loads(scene_json.read_text(encoding="utf-8"))
        xmin,ymin=mercator_xy(WEST,SOUTH); xmax,ymax=mercator_xy(EAST,NORTH)
        full_width,full_height=4096,5461
        edges=[0,1365,2730,4095,5461]
        geotiff=OUT/"himawari9-east-asia-truecolor.tif"
        transform=from_bounds(xmin,ymin,xmax,ymax,full_width,full_height)
        with rasterio.open(geotiff,"w",driver="GTiff",width=full_width,height=full_height,
            count=3,dtype="float32",crs="EPSG:3857",transform=transform,
            tiled=True,blockxsize=256,blockysize=256,compress="deflate",predictor=3,bigtiff="IF_SAFER") as dst:
            for i in range(1,5):
                src_path=OUT/"strips"/f"strip-{i}.tif"
                if not src_path.exists():
                    raise RuntimeError(f"Missing saved checkpoint: {src_path}")
                a,b=edges[i-1],edges[i]
                with rasterio.open(src_path) as src:
                    if (src.width,src.height)!=(full_width,b-a) or src.count<3:
                        raise RuntimeError(f"Invalid saved strip {i}")
                    data=src.read([1,2,3],out_dtype="float32")
                    data[~np.isfinite(data)]=0.0
                    dst.write(data,indexes=[1,2,3],window=rasterio.windows.Window(0,a,full_width,b-a))
                print(f"Merged saved strip {i}/4",flush=True)
        timestamp=int(meta["timestamp"])
        tile_count=render_tiles(geotiff,timestamp,OUT)
        local=datetime.fromtimestamp(timestamp,timezone.utc).astimezone(timezone(timedelta(hours=8)))
        manifest={"success":True,"product":"Himawari-9 AHI True Color RGB",
          "source":"JMA Himawari Standard Data via NOAA Open Data (noaa-himawari9)",
          "processing":"Xuan Weather Satpy RGB composite and XYZ WebP tile generation",
          "timestamp":timestamp,"observedAt":local.isoformat(timespec="minutes"),
          "updatedAt":datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
          "tileTemplate":f"tiles/{timestamp}/{{z}}/{{x}}/{{y}}.webp","minZoom":ZOOM_MIN,"maxZoom":ZOOM_MAX,
          "tileCount":tile_count,"coverage":{"west":WEST,"south":SOUTH,"east":EAST,"north":NORTH},"region":"East Asia"}
        (OUT/"latest.json").write_text(json.dumps(manifest,ensure_ascii=False,separators=(",",":"))+"\\n",encoding="utf-8")
        print(json.dumps(manifest,ensure_ascii=False),flush=True)
        return

    # Legacy full mode remains available for manual fallback.
    fs=s3fs.S3FileSystem(anon=True,client_kwargs={"region_name":"us-east-1"})
    slot,keys=list_complete_scene(fs)
    with tempfile.TemporaryDirectory(prefix="xuan-himawari-") as tmp:
        files=download_files(fs,keys,Path(tmp)/"hsd")
        scheduler=os.environ.get("DASK_SCHEDULER","threads")
        workers=max(1,int(os.environ.get("DASK_NUM_WORKERS","1")))
        with dask.config.set(scheduler=scheduler,num_workers=workers):
            scene=Scene(filenames=[str(p) for p in files],reader="ahi_hsd")
            scene.load(["true_color"])
            xmin,ymin=mercator_xy(WEST,SOUTH); xmax,ymax=mercator_xy(EAST,NORTH)
            full_width,full_height=4096,5461
            geotiff=Path(tmp)/"himawari9-east-asia-truecolor.tif"
            transform=from_bounds(xmin,ymin,xmax,ymax,full_width,full_height)
            edges=[0,1365,2730,4095,5461]
            with rasterio.open(geotiff,"w",driver="GTiff",width=full_width,height=full_height,
                count=3,dtype="float32",crs="EPSG:3857",transform=transform,
                tiled=True,blockxsize=256,blockysize=256,compress="deflate",predictor=3,bigtiff="IF_SAFER") as dst:
                for i,(a,b) in enumerate(zip(edges[:-1],edges[1:]),1):
                    yt=ymax-a*(ymax-ymin)/full_height; yb=ymax-b*(ymax-ymin)/full_height
                    area=create_area_def(f"xuan_east_asia_strip_{i}","EPSG:3857",
                        area_extent=(xmin,yb,xmax,yt),shape=(b-a,full_width))
                    print(f"Resampling strip {i}/4",flush=True)
                    regional=scene.resample(area,resampler="bilinear")
                    part=Path(tmp)/f"strip-{i}.tif"
                    regional.save_dataset("true_color",filename=str(part),writer="geotiff")
                    with rasterio.open(part) as src:
                        data=src.read([1,2,3],out_dtype="float32")
                        data[~np.isfinite(data)]=0.0
                        dst.write(data,indexes=[1,2,3],window=rasterio.windows.Window(0,a,full_width,b-a))
        timestamp=int(slot.timestamp())
        tile_count=render_tiles(geotiff,timestamp,OUT)
    local=slot.astimezone(timezone(timedelta(hours=8)))
    manifest={"success":True,"product":"Himawari-9 AHI True Color RGB",
      "source":"JMA Himawari Standard Data via NOAA Open Data (noaa-himawari9)",
      "processing":"Xuan Weather Satpy RGB composite and XYZ WebP tile generation",
      "timestamp":timestamp,"observedAt":local.isoformat(timespec="minutes"),
      "updatedAt":datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
      "tileTemplate":f"tiles/{timestamp}/{{z}}/{{x}}/{{y}}.webp","minZoom":ZOOM_MIN,"maxZoom":ZOOM_MAX,
      "tileCount":tile_count,"coverage":{"west":WEST,"south":SOUTH,"east":EAST,"north":NORTH},"region":"East Asia"}
    (OUT/"latest.json").write_text(json.dumps(manifest,ensure_ascii=False,separators=(",",":"))+"\\n",encoding="utf-8")
    print(json.dumps(manifest,ensure_ascii=False),flush=True)

if __name__=="__main__":
    try: main()
    except Exception as exc:
        print(f"FATAL: {exc}",file=sys.stderr,flush=True)
        raise
