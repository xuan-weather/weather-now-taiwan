#!/usr/bin/env python3
"""Fetch WRA open river/reservoir observations and normalize them for Xuan Weather."""
import json, os, re, sys, urllib.request, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from pyproj import Transformer

BASE="https://opendata.wra.gov.tw/api/v2/"
URLS={
 "river":"73c4c3de-4045-4765-abeb-89f9f9cd5ff0",
 "river_meta":"c4acc691-7416-40ca-9464-292c0c00da92",
 "reservoir":"2be9044c-6e44-4856-aad5-dd108c2e6679",
 "reservoir_daily":"51023e88-4c76-4dbc-bbb9-470da690d539",
}
# Official WRA legacy OpenData downloads are fallback sources when the v2 gateway disconnects.
LEGACY_URLS={
 "river":"https://opendata.wra.gov.tw/Service/OpenData.aspx?format=json&id=2D09DB8B-6A1B-485E-88B5-923A462F475C",
 "reservoir":"https://opendata.wra.gov.tw/Service/OpenData.aspx?format=json&id=1602CA19-B224-4CC3-AA31-11B1B124530F",
}

def fetch(name):
 url=BASE+URLS[name]+"?format=JSON&sort=_importdate+asc"
 urls=[url]
 if name in LEGACY_URLS: urls.append(LEGACY_URLS[name])
 errors=[]
 import time
 for endpoint_index,endpoint in enumerate(urls):
  for attempt in range(3):
   try:
    req=urllib.request.Request(endpoint,headers={
     "User-Agent":"Mozilla/5.0 (compatible; XuanWeather/2.3)",
     "Accept":"application/json",
     "Cache-Control":"no-cache",
    })
    with urllib.request.urlopen(req,timeout=30) as response:
     raw=response.read()
     if response.status != 200: raise RuntimeError("HTTP status "+str(response.status))
    payload=json.loads(raw.decode("utf-8-sig"))
    if isinstance(payload,(dict,list)): return payload
    raise RuntimeError("API 回傳格式不是 JSON 物件或陣列")
   except Exception as exc:
    errors.append(("legacy" if endpoint_index else "v2")+" "+type(exc).__name__+": "+str(exc)[:180])
    if attempt < 2: time.sleep(2 ** (attempt + 1))
 raise RuntimeError("；".join(errors) or "WRA API 無有效回應")

FHY_BASE="https://fhy.wra.gov.tw/openapiv3"

def fetch_fhy(path, api_key):
 req=urllib.request.Request(FHY_BASE+path,headers={
  "User-Agent":"Mozilla/5.0 (compatible; XuanWeather/2.4)",
  "Accept":"application/json",
  "apikey":api_key,
 })
 with urllib.request.urlopen(req,timeout=30) as response:
  if response.status != 200: raise RuntimeError("FHY HTTP status "+str(response.status))
  payload=json.loads(response.read().decode("utf-8-sig"))
 if not isinstance(payload,dict) or not isinstance(payload.get("Data"),list):
  raise RuntimeError("FHY 回傳格式不符預期")
 return payload

def fhy_data(payload):
 return payload.get("Data",[]) if isinstance(payload,dict) else []

def records(obj):
 found=[]
 def walk(x):
  if isinstance(x,dict):
   for v in x.values(): walk(v)
  elif isinstance(x,list):
   if x and all(isinstance(i,dict) for i in x):
    keys=set().union(*(i.keys() for i in x))
    if keys & {"waterlevel","WaterLevel","waterheight","WaterHeight","observatoryidentifier","ReservoirIdentifier","reservoiridentifier","StationIdentifier","stationidentifier","stationid","StationID","StationNo","stationno"}:
     found.extend(x); return
   for v in x: walk(v)
 walk(obj)
 # de-duplicate by stable JSON
 out=[];seen=set()
 for row in found:
  key=json.dumps(row,sort_keys=True,ensure_ascii=False)
  if key not in seen: seen.add(key);out.append(row)
 return out

def val(row,*keys):
 for k in keys:
  if row.get(k) not in (None,""): return row[k]
 low={str(k).lower():v for k,v in row.items()}
 for k in keys:
  if low.get(k.lower()) not in (None,""): return low[k.lower()]
 return None

def parse_xy(value):
 if isinstance(value,(list,tuple)) and len(value)>=2:
  try:return float(value[0]),float(value[1])
  except:return None
 if isinstance(value,dict):
  for a,b in [("x","y"),("X","Y")]:
   if a in value and b in value:return parse_xy([value[a],value[b]])
 if isinstance(value,str):
  nums=re.findall(r"-?\d+(?:\.\d+)?",value)
  if len(nums)>=2:
   try:return float(nums[0]),float(nums[1])
   except:return None
 return None

to_wgs97=Transformer.from_crs("EPSG:3826","EPSG:4326",always_xy=True)
to_wgs67=Transformer.from_crs("EPSG:3828","EPSG:4326",always_xy=True)
def station_point(row):
 # Prefer explicit geographic coordinates when supplied.
 for latk,lonk in [("latitude","longitude"),("lat","lon"),("stationlatitude","stationlongitude")]:
  lat=val(row,latk);lon=val(row,lonk)
  try:
   lat=float(lat);lon=float(lon)
   if 5<=lat<=35 and 110<=lon<=130:return [round(lat,6),round(lon,6)]
  except:pass
 point=val(row,"point")
 if isinstance(point,dict):
  try:
   lat=float(val(point,"latitude","lat"));lon=float(val(point,"longitude","lon"))
   if 20<lat<27.5 and 118<lon<123:return [round(lat,6),round(lon,6)]
  except:pass
 for key,transformer in (("locationbytwd97_xy",to_wgs97),("locationbytwd67_xy",to_wgs67),("coordinates",to_wgs97),("coordinate",to_wgs97)):
  xy=parse_xy(val(row,key))
  if not xy:continue
  x,y=xy
  try:
   lon,lat=transformer.transform(x,y)
   if 20<lat<27.5 and 118<lon<123:return [round(lat,6),round(lon,6)]
  except:pass
 return None

def key_id(row):
 return str(val(row,"observatoryidentifier","stationidentifier","stationid","station_id","stationno","stationcode","StationNo") or "").strip().lower()

def reservoir_point(name,identifier):
 # Approximate reservoir-centre coordinates used only to place the symbol, not as a measurement.
 text=(str(name or "")+str(identifier or "")).replace("臺","台")
 places={
  "石門":[24.810,121.245],"翡翠":[24.910,121.575],"寶山":[24.735,121.090],
  "寶山第二":[24.720,121.075],"永和山":[24.690,120.930],"明德":[24.580,120.930],
  "鯉魚潭":[24.340,120.750],"德基":[24.250,121.170],"日月潭":[23.865,120.915],
  "霧社":[24.020,121.130],"仁義潭":[23.470,120.570],"蘭潭":[23.490,120.480],
  "曾文":[23.230,120.560],"烏山頭":[23.370,120.420],"南化":[22.960,120.550],
  "阿公店":[22.800,120.370],"牡丹":[22.130,120.790],"鳳山":[22.620,120.390],
  "白河":[23.350,120.470],"尖山埤":[23.270,120.380],"湖山":[23.650,120.600],
  "新山":[25.120,121.700],"羅東":[24.670,121.730],"龍鑾潭":[21.950,120.750]
 }
 for k,p in places.items():
  if k in text:return p
 return None

def main():
 errors={}
 snapshot_path=Path("data/wra-hydrology.json")
 try:
  previous=json.loads(snapshot_path.read_text(encoding="utf-8"))
 except Exception:
  previous={}
 previous_rivers=previous.get("riverStations",[]) if isinstance(previous,dict) else []
 previous_reservoirs=previous.get("reservoirs",[]) if isinstance(previous,dict) else []
 payloads={}
 # Query the WRA gateway sequentially. The provider documents that excessive
 # request frequency can trigger security blocking; parallel bursts caused
 # repeated RemoteDisconnected responses. Each feed still has independent retries.
 for name in URLS:
  try:
   payloads[name]=fetch(name)
  except Exception as e:
   errors[name]=str(e)

 # FHY is a separate official gateway and requires a registered API key.
 # Credentials are supplied through GitHub Actions secrets, never hard-coded.
 fhy_key=os.environ.get("WRA_FHY_API_KEY","").strip()
 if fhy_key and (not payloads.get("river") or not payloads.get("river_meta")):
  try:
   if not payloads.get("river_meta"):
    payloads["river_meta"]={"Data":fhy_data(fetch_fhy("/v2/WaterLevel/Station",fhy_key))}
    errors.pop("river_meta",None)
   if not payloads.get("river"):
    payloads["river"]={"Data":fhy_data(fetch_fhy("/v2/WaterLevel/Info/RealTime",fhy_key))}
    errors.pop("river",None)
  except Exception as e:
   errors["fhy_river"]=type(e).__name__+": "+str(e)[:240]
 if fhy_key and not payloads.get("reservoir"):
  try:
   payloads["reservoir_meta"]={"Data":fhy_data(fetch_fhy("/v2/Reservoir/Station",fhy_key))}
   payloads["reservoir"]={"Data":fhy_data(fetch_fhy("/v2/Reservoir/Info/RealTime",fhy_key))}
   errors.pop("reservoir",None)
   try:
    payloads["reservoir_daily"]={"Data":fhy_data(fetch_fhy("/v2/Reservoir/Daily",fhy_key))}
    errors.pop("reservoir_daily",None)
   except Exception as e:
    errors["fhy_reservoir_daily"]=type(e).__name__+": "+str(e)[:240]
  except Exception as e:
   errors["fhy_reservoir"]=type(e).__name__+": "+str(e)[:240]

 meta_rows=records(payloads.get("river_meta",{}))
 meta={}
 for row in meta_rows:
  ident=key_id(row)
  if ident: meta[ident]=row
 river_rows=[]
 for row in records(payloads.get("river",{})):
  ident=key_id(row)
  station_meta=meta.get(ident,{})
  merged={**station_meta,**row}
  point=station_point(merged)
  try: level=float(val(row,"waterlevel"))
  except: continue
  if not (-5<=level<=100):continue
  river_rows.append({
   "id":ident,"name":str(val(merged,"observatoryname","stationname","station_name","StationName") or ident or "河川水位站"),
   "river":str(val(merged,"rivername","affiliatedbasin") or ""),
   "county":str(val(merged,"countyname","county","city") or ""),
   "lat":point[0] if point else None,"lon":point[1] if point else None,
   "waterLevel":round(level,2),
   "time":str(val(row,"datetime","observationtime","obsTime","recordtime","RecordTime","Time") or ""),
   "alert1":val(merged,"alertlevel1","warninglevel1"),"alert2":val(merged,"alertlevel2","warninglevel2"),"alert3":val(merged,"alertlevel3","warninglevel3"),
   "checkResult":str(val(row,"checkresult") or "")
  })
 # Keep the last known-good river observations if the upstream feed is temporarily unavailable.
 river_fresh=bool(river_rows)
 if not river_rows and previous_rivers:
  errors["river_fallback"]="本次河川水位資料未取得有效紀錄，沿用上次成功快照"
  river_rows=previous_rivers

 # Reservoir records include different update cadences; preserve each source timestamp.
 reservoir_rows=[]
 for row in records(payloads.get("reservoir",{})):
  ident=str(val(row,"reservoiridentifier","stationno","StationNo") or "")
  daily_by_id={str(val(item,"reservoiridentifier","stationno","StationNo") or ""):item for item in records(payloads.get("reservoir_daily",{}))}
  daily=daily_by_id.get(ident,{})
  reservoir_meta_by_id={str(val(item,"reservoiridentifier","stationno","StationNo") or ""):item for item in records(payloads.get("reservoir_meta",{}))}
  reservoir_meta=reservoir_meta_by_id.get(ident,{})
  merged_reservoir={**reservoir_meta,**row}
  name=str(val(merged_reservoir,"reservoirname","name","reservoir_name","stationname","StationName") or val(daily,"reservoirname") or ident or "水庫")
  try: level=float(val(row,"waterlevel","waterheight","WaterHeight"))
  except: level=None
  try: storage=float(val(row,"effectivewaterstoragecapacity","effectivestorage","storage"))
  except: storage=None
  try: percent=float(val(row,"percentageofeffectivewaterstoragecapacity","effectivewaterstoragepercentage","waterstoragepercentage","percentage","percentageofstorage"))
  except: percent=None
  if percent is None:
   try:
    full_capacity=float(val(daily,"capacity","effectivecapacity"))
    if storage is not None and full_capacity>0: percent=storage/full_capacity*100
   except: pass
  if percent is not None and not (0<=percent<=100):percent=None
  point=station_point(merged_reservoir) or reservoir_point(name,ident)
  reservoir_rows.append({
   "id":ident,"name":name,"lat":point[0] if point else None,"lon":point[1] if point else None,
   "waterLevel":round(level,2) if level is not None else None,
   "storage":round(storage,2) if storage is not None else None,
   "storagePercent":round(percent,1) if percent is not None else None,
   "inflow":val(row,"inflowdischarge","inflow"),"outflow":val(row,"totaloutflow","outflow","discharge"),
   "catchmentRain":val(row,"accumulaterainfallincatchment","accumulatedrainfall"),
   "time":str(val(row,"observationtime","datetime","time","Time") or "")
  })
 reservoir_fresh=bool(reservoir_rows)
 if not reservoir_rows and previous_reservoirs:
  errors["reservoir_fallback"]="本次水庫水情資料未取得有效紀錄，沿用上次成功快照"
  reservoir_rows=previous_reservoirs

 # Never publish an empty snapshot. Print endpoint-level diagnostics before stopping,
 # so a failed Actions run identifies whether the API was unreachable or its schema changed.
 if not river_rows and not reservoir_rows:
  print("WRA endpoint diagnostics:",json.dumps(errors,ensure_ascii=False),file=sys.stderr)
  print("WRA payload record counts:",json.dumps({name:len(records(payload)) for name,payload in payloads.items()},ensure_ascii=False),file=sys.stderr)
  print("ERROR: no fresh WRA records; refusing to report a successful sync.",file=sys.stderr)
  # A missing/empty snapshot must be visible as a failed Actions run.
  # Never create an empty file or overwrite the last known-good snapshot.
  raise SystemExit(2)

 primary_fresh=river_fresh or reservoir_fresh
 if not primary_fresh:
  print("ERROR: upstream returned no fresh river or reservoir observations; keeping the last snapshot unchanged.",file=sys.stderr)
  raise SystemExit(3)
 now=datetime.now(timezone.utc).isoformat(timespec="seconds")
 def latest_time(rows):
  values=[str(x.get("time") or "") for x in rows if x.get("time")]
  return max(values) if values else None
 out={
  "success":True,
  "updatedAt":now,
  "checkedAt":now,
  "stale":not (river_fresh and reservoir_fresh),
  "freshness":{"river":river_fresh,"reservoir":reservoir_fresh},
  "observedAt":{"river":latest_time(river_rows) if river_fresh else previous.get("observedAt",{}).get("river"),
                "reservoir":latest_time(reservoir_rows) if reservoir_fresh else previous.get("observedAt",{}).get("reservoir")},
  "sources":{"river":"經濟部水利署即時水位資料（備援：FHY 水利防災 API）","riverMeta":"經濟部水利署河川水位測站站況／FHY 測站基本資料","reservoir":"經濟部水利署水庫水情資料（備援：FHY 水利防災 API）","reservoirDaily":"經濟部水利署水庫每日營運狀況／FHY 水庫每日統計"},
  "riverStations":river_rows,"reservoirs":reservoir_rows,"errors":errors
 }
 snapshot_path.write_text(json.dumps(out,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
 print("WRA hydrology:",len(river_rows),"river stations;",len(reservoir_rows),"reservoir rows; fresh:",primary_fresh,"; errors:",errors)

if __name__=="__main__": main()
