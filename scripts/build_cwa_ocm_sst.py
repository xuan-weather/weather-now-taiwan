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
def colorize(values):
 stops=[(-2,(32,78,150)),(5,(35,143,190)),(12,(70,190,190)),(18,(125,205,130)),(24,(239,220,105)),(28,(241,151,68)),(32,(207,70,70))]
 out=np.zeros((*values.shape,4),dtype=np.uint8)
 valid=np.isfinite(values)&(values>-5)&(values<40)
 for idx,v in np.ndenumerate(values):
  if not valid[idx]:continue
  j=1
  while j<len(stops) and stops[j][0]<v:j+=1
  a,ca=stops[j-1];b,cb=stops[min(j,len(stops)-1)]
  t=0 if b==a else max(0,min(1,(v-a)/(b-a)))
  out[idx,:3]=[round(ca[k]+(cb[k]-ca[k])*t) for k in range(3)]
  out[idx,3]=210
 return out
def main():
 today=datetime.now(timezone.utc).date()
 ds=None; used=None; errors=[]
 for day in (today,today-timedelta(days=1)):
  url=source_url(day)
  try:
   req=urllib.request.Request(url+".info",headers={"User-Agent":"XuanWeather/1.0"})
   with urllib.request.urlopen(req,timeout=30) as r: info=r.read(200000).decode("utf-8","ignore")
   if "SST" not in info: raise RuntimeError("OCM metadata does not contain SST")
   ds=Dataset(url);used=day;break
  except Exception as e: errors.append(f"{url}: {e}")
 if ds is None: raise RuntimeError("Unable to open CWA OCM SST dataset: "+"; ".join(errors))
 try:
  lat=np.asarray(ds.variables["lat"][:],dtype=float)
  lon=np.asarray(ds.variables["lon"][:],dtype=float)
  yi=np.where((lat>=17.0)&(lat<=28.0))[0]
  xi=np.where((lon>=115.0)&(lon<=127.0))[0]
  if not len(yi) or not len(xi):raise RuntimeError("OCM grid does not cover Taiwan region")
  var=ds.variables["SST"]
  dims=var.dimensions
  index=[]
  for dim in dims:
   if dim.lower()=="time":index.append(0)
   elif dim.lower() in ("lev","level","depth"):index.append(0)
   elif dim.lower() in ("lat","latitude"):index.append(slice(int(yi.min()),int(yi.max())+1))
   elif dim.lower() in ("lon","longitude"):index.append(slice(int(xi.min()),int(xi.max())+1))
   else:index.append(0)
  data=np.ma.filled(var[tuple(index)],np.nan).astype(float)
  data=np.squeeze(data)
  if data.ndim!=2:raise RuntimeError(f"Unexpected SST grid dimensions after squeeze: {data.shape}")
  data=np.where((data>-5)&(data<40),data,np.nan)
  # PNG north is at the top; OCM latitude is ascending.
  rgba=colorize(np.flipud(data))
  image=Image.fromarray(rgba,"RGBA").resize((1200,1100),Image.Resampling.BILINEAR)
  Path("data/cwa-ocm-sst.png").parent.mkdir(exist_ok=True)
  image.save("data/cwa-ocm-sst.png",optimize=True)
  meta={"success":True,"source":"中央氣象署 OCM 海洋模式","product":"OCM SST","validTime":used.strftime("%Y-%m-%d")+" 08:00 +08:00","updatedAt":datetime.now(UTC8).isoformat(timespec="seconds"),"bounds":{"south":17.0,"west":115.0,"north":28.0,"east":127.0},"unit":"°C","kind":"model-analysis/forecast"}
  Path("data/cwa-ocm-sst.json").write_text(json.dumps(meta,ensure_ascii=False)+"\n",encoding="utf-8")
  print(meta)
 finally: ds.close()
if __name__=="__main__":main()
