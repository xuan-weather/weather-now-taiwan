#!/usr/bin/env python3
"""Render CWA OCM sea-surface-temperature grid into a transparent Taiwan PNG overlay."""
import json, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np
from netCDF4 import Dataset
from PIL import Image

UTC8=timezone(timedelta(hours=8))
def source_url(day):
 stamp=day.strftime("%Y%m%d")
 return f"https://oceanapi.cwa.gov.tw/opendap/OCM/{stamp}/00/9999/SST.{stamp}00.nc"
def noaa_url(day):
 stamp=day.strftime("%Y%m%d")
 return f"https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr/oisst-avhrr-v02r01.{stamp}.nc"
def colorize(values):
 values=np.asarray(values,dtype=float)
 stops=[(-2,(32,78,150)),(5,(35,143,190)),(12,(70,190,190)),(18,(125,205,130)),(24,(239,220,105)),(28,(241,151,68)),(32,(207,70,70))]
 valid=np.isfinite(values)&(values>-5)&(values<40)
 out=np.zeros(values.shape+(4,),dtype=np.uint8)
 clipped=np.clip(np.nan_to_num(values,nan=0.0),stops[0][0],stops[-1][0])
 xp=np.asarray([x for x,_ in stops],dtype=float)
 for channel in range(3):
  fp=np.asarray([rgb[channel] for _,rgb in stops],dtype=float)
  out[...,channel]=np.interp(clipped,xp,fp).astype(np.uint8)
 out[...,3]=np.where(valid,210,0).astype(np.uint8)
 return out
def main():
 today=datetime.now(timezone.utc).date()
 ds=None; used=None; source=""; variable_name=""
 errors=[]
 # Prefer CWA OCM when today's/previous day's model file is actually published.
 for day in (today,today-timedelta(days=1)):
  url=source_url(day)
  try:
   candidate=Dataset(url)
   if "SST" not in candidate.variables: candidate.close();raise RuntimeError("OCM file has no SST variable")
   ds=candidate;used=day;source="中央氣象署 OCM 海洋模式";variable_name="SST";break
  except Exception as e: errors.append(f"CWA OCM {day}: {e}")
 # OCM may not publish a new run every calendar date. Fall back to the latest available daily satellite analysis,
 # and identify the source explicitly in the map metadata rather than presenting it as CWA observation.
 if ds is None:
  for day in (today-timedelta(days=1),today-timedelta(days=2),today-timedelta(days=3)):
   url=noaa_url(day)
   try:
    import tempfile
    tmp=tempfile.NamedTemporaryFile(prefix="oisst-",suffix=".nc",delete=False);tmp.close()
    urllib.request.urlretrieve(url,tmp.name)
    candidate=Dataset(tmp.name)
    if "sst" not in candidate.variables:candidate.close();raise RuntimeError("NOAA file has no sst variable")
    ds=candidate;used=day;source="NOAA OISST v2.1 衛星海表溫度分析";variable_name="sst";break
   except Exception as e: errors.append(f"NOAA OISST {day}: {e}")
 if ds is None: raise RuntimeError("無法取得可用海溫資料："+"; ".join(errors))
 try:
  lat=np.asarray(ds.variables["lat"][:],dtype=float)
  lon=np.asarray(ds.variables["lon"][:],dtype=float)
  yi=np.where((lat>=17.0)&(lat<=28.0))[0]
  # NOAA OISST uses 0..360 longitudes; CWA OCM uses 0..360 compatible east longitudes too.
  lon360=np.mod(lon,360.0)
  xi=np.where((lon360>=115.0)&(lon360<=127.0))[0]
  if not len(yi) or not len(xi):raise RuntimeError("海溫網格未涵蓋台灣周邊")
  var=ds.variables[variable_name]
  dims=var.dimensions
  index=[]
  for dim in dims:
   if dim.lower()=="time":index.append(0)
   elif dim.lower() in ("lev","level","depth","zlev"):index.append(0)
   elif dim.lower() in ("lat","latitude"):index.append(slice(int(yi.min()),int(yi.max())+1))
   elif dim.lower() in ("lon","longitude"):index.append(slice(int(xi.min()),int(xi.max())+1))
   else:index.append(0)
  data=np.ma.filled(var[tuple(index)],np.nan).astype(float)
  data=np.squeeze(data)
  if data.ndim!=2:raise RuntimeError(f"海溫網格維度異常：{data.shape}")
  data=np.where((data>-5)&(data<40),data,np.nan)
  # Reorder longitude to ascending 115..127 and latitude north-to-south for image overlay.
  selected_lon=lon360[xi]
  lon_order=np.argsort(selected_lon)
  data=data[:,lon_order]
  selected_lat=lat[yi]
  lat_order=np.argsort(selected_lat)[::-1]
  data=data[lat_order,:]
  rgba=colorize(data)
  image=Image.fromarray(rgba,"RGBA").resize((1200,1100),Image.Resampling.BILINEAR)
  Path("data/cwa-ocm-sst.png").parent.mkdir(exist_ok=True)
  image.save("data/cwa-ocm-sst.png",optimize=True)
  meta={"success":True,"source":source,"product":"Sea Surface Temperature","validTime":used.strftime("%Y-%m-%d"),"updatedAt":datetime.now(UTC8).isoformat(timespec="seconds"),"bounds":{"south":17.0,"west":115.0,"north":28.0,"east":127.0},"unit":"°C","kind":"model" if "OCM" in source else "satellite-analysis","note":"資料來源及有效日期依實際成功取得的產品標示；非浮標即時實測。"}
  Path("data/cwa-ocm-sst.json").write_text(json.dumps(meta,ensure_ascii=False)+"\\n",encoding="utf-8")
  print(meta)
 finally: ds.close()
if __name__=="__main__":main()
