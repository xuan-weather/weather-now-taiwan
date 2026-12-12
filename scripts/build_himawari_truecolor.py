#!/usr/bin/env python3
"""Build Xuan Weather-owned Himawari-9 true-colour XYZ tiles from NOAA public HSD."""
from __future__ import annotations
import concurrent.futures, json, math, os, re, shutil, sys, tempfile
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
# East Asia (0–60N) spans the northern-to-central full-disk strips.
# HSD segments are ordered north-to-south; fetch S01–S06 to cover the requested latitude band.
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
    """Warp once per zoom into a regional mosaic, then cut 256px tiles.

    Avoids reprojecting the complete source image separately for every XYZ tile,
    which made the earlier Taiwan-only implementation scale poorly for East Asia.
    """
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

        # Satpy/GeoTIFF can contain finite fill or saturated out-of-range values.
        # Do not turn those invalid samples into opaque white pixels.
        p999=float(np.nanpercentile(rgb[:,finite],99.9))
        normalized=p999<=1.5
        valid_max=1.5 if normalized else 255.0
        plausible=finite & np.all((rgb>=0.0)&(rgb<=valid_max),axis=0)
        if int(plausible.sum())<1000:
            raise RuntimeError("Too few physically plausible RGB pixels after fill-value masking")

        scale=255.0 if normalized else 1.0
        rgb=np.clip(np.nan_to_num(rgb,nan=0.0,posinf=0.0,neginf=0.0)*scale,0,255).astype(np.uint8)

        # Remove isolated bright fill/noise pixels (the white pin-dot pattern
        # visible over dark ocean) while retaining connected cloud structures.
        luminance=(0.2126*rgb[0].astype(np.float32)
                   +0.7152*rgb[1].astype(np.float32)
                   +0.0722*rgb[2].astype(np.float32))
        local_median=median_filter(luminance,size=3,mode="nearest")
        threshold=76.0
        bright_outlier=(luminance>local_median+threshold)&(luminance>190.0)&(local_median<95.0)
        neighbor_count=convolve(bright_outlier.astype(np.uint8),np.ones((3,3),dtype=np.uint8),mode="constant",cval=0)
        isolated_speckles=bright_outlier&(neighbor_count<=2)
        valid_mask=plausible&~isolated_speckles
        rgb[:,~valid_mask]=0
        alpha_src=(valid_mask & (np.max(rgb,axis=0)>0)).astype(np.uint8)*255
        print(
            f"RGB mask: {int(plausible.sum())} plausible pixels; "
            f"removed {int(isolated_speckles.sum())} isolated bright speckles",
            flush=True,
        )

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
                reproject(
                    source=rgb[band],destination=mosaic[band],
                    src_transform=src.transform,src_crs=src.crs,
                    dst_transform=dst_transform,dst_crs="EPSG:3857",
                    resampling=Resampling.bilinear,src_nodata=0,dst_nodata=0,
                    num_threads=2,
                )
            reproject(
                source=alpha_src,destination=mosaic[3],
                src_transform=src.transform,src_crs=src.crs,
                dst_transform=dst_transform,dst_crs="EPSG:3857",
                resampling=Resampling.nearest,src_nodata=0,dst_nodata=0,
                num_threads=2,
            )
            for x in range(min_x,max_x+1):
                left=(x-min_x)*256
                for y in range(min_y,max_y+1):
                    top=(y-min_y)*256
                    tile=mosaic[:,top:top+256,left:left+256]
                    if not np.any(tile[3]):
                        continue
                    target=root/str(z)/str(x)/f"{y}.webp"
                    target.parent.mkdir(parents=True,exist_ok=True)
                    Image.fromarray(np.moveaxis(tile,0,2),mode="RGBA").save(
                        target,format="WEBP",quality=95,method=4
                    )
                    total+=1
            print(f"Zoom {z}: wrote mosaic {width}x{height}",flush=True)
            del mosaic
    if total<5:
        raise RuntimeError(f"Only {total} non-empty tiles generated; refusing to publish")
    return total

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    fs=s3fs.S3FileSystem(anon=True,client_kwargs={"region_name":"us-east-1"})
    slot,keys=list_complete_scene(fs)
    with tempfile.TemporaryDirectory(prefix="xuan-himawari-") as tmp:
        files=download_files(fs,keys,Path(tmp)/"hsd")
        print(f"Downloaded {len(files)} raw HSD segment files",flush=True)
        # Synchronous Dask execution avoids spawning a large worker pool on
        # GitHub-hosted runners while Satpy resamples the East Asia composite.
        with dask.config.set(scheduler="synchronous"):
            scene=Scene(filenames=[str(p) for p in files],reader="ahi_hsd")
            print("Loading Satpy true_color composite",flush=True)
            scene.load(["true_color"])
            print("Satpy true_color composite loaded; preparing East Asia resampling",flush=True)
            xmin,ymin=mercator_xy(WEST,SOUTH); xmax,ymax=mercator_xy(EAST,NORTH)
            full_width,full_height=4096,5461
            geotiff=Path(tmp)/"himawari9-east-asia-truecolor.tif"
            full_transform=from_bounds(xmin,ymin,xmax,ymax,full_width,full_height)
            # Process four horizontal strips sequentially. Each Satpy resampling
            # task is only ~4096x1365 instead of one 4096x5461 task, reducing
            # peak runner memory while preserving the exact full-resolution grid.
            strip_edges=[0,1365,2730,4095,5461]
            print("Resampling East Asia composite in 4 sequential strips (4096x5461 total)",flush=True)
            with rasterio.open(
                geotiff,"w",driver="GTiff",width=full_width,height=full_height,
                count=3,dtype="float32",crs="EPSG:3857",transform=full_transform,
                tiled=True,blockxsize=256,blockysize=256,compress="deflate",
                predictor=3,bigtiff="IF_SAFER",
            ) as dst:
                for strip_index,(row_start,row_end) in enumerate(zip(strip_edges[:-1],strip_edges[1:]),start=1):
                    strip_height=row_end-row_start
                    strip_ymax=ymax-row_start*(ymax-ymin)/full_height
                    strip_ymin=ymax-row_end*(ymax-ymin)/full_height
                    area=create_area_def(
                        f"xuan_east_asia_webmercator_strip_{strip_index}",
                        "EPSG:3857",
                        area_extent=(xmin,strip_ymin,xmax,strip_ymax),
                        shape=(strip_height,full_width),
                    )
                    print(
                        f"Resampling strip {strip_index}/4: rows {row_start}-{row_end} "
                        f"({full_width}x{strip_height})",
                        flush=True,
                    )
                    regional=scene.resample(area,resampler="bilinear")
                    part=Path(tmp)/f"east-asia-strip-{strip_index}.tif"
                    regional.save_dataset("true_color",filename=str(part),writer="geotiff")
                    with rasterio.open(part) as src_part:
                        if src_part.count<3 or src_part.width!=full_width or src_part.height!=strip_height:
                            raise RuntimeError(f"Invalid resampled strip {strip_index}: {src_part.width}x{src_part.height}")
                        dst.write(
                            src_part.read([1,2,3],out_dtype="float32"),
                            indexes=[1,2,3],
                            window=rasterio.windows.Window(0,row_start,full_width,strip_height),
                        )
                    part.unlink(missing_ok=True)
                    del regional
                    print(f"Completed East Asia strip {strip_index}/4",flush=True)
            print(f"Completed full East Asia GeoTIFF: {full_width}x{full_height}",flush=True)
        if not geotiff.exists() or geotiff.stat().st_size<100_000: raise RuntimeError("Satpy did not produce valid East Asia GeoTIFF")
        if OUT.exists(): shutil.rmtree(OUT)
        OUT.mkdir(parents=True,exist_ok=True)
        timestamp=int(slot.timestamp()); tile_count=render_tiles(geotiff,timestamp,OUT)
    local=slot.astimezone(timezone(timedelta(hours=8)))
    manifest={"success":True,"product":"Himawari-9 AHI True Color RGB",
      "source":"JMA Himawari Standard Data via NOAA Open Data (noaa-himawari9)",
      "processing":"Xuan Weather Satpy RGB composite and XYZ WebP tile generation",
      "timestamp":timestamp,"observedAt":local.isoformat(timespec="minutes"),
      "updatedAt":datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
      "tileTemplate":f"tiles/{timestamp}/{{z}}/{{x}}/{{y}}.webp","minZoom":ZOOM_MIN,"maxZoom":ZOOM_MAX,
      "tileCount":tile_count,"coverage":{"west":WEST,"south":SOUTH,"east":EAST,"north":NORTH},"region":"East Asia"}
    (OUT/"latest.json").write_text(json.dumps(manifest,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
    print(json.dumps(manifest,ensure_ascii=False),flush=True)

if __name__=="__main__":
    try: main()
    except Exception as exc:
        print(f"FATAL: {exc}",file=sys.stderr,flush=True); raise
