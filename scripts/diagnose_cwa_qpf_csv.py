#!/usr/bin/env python3
"""Discover whether CWA History API exposes the 2.5km QPF CSV ZIP."""
import json, os, sys, urllib.request, urllib.error
from urllib.parse import urlencode

KEY=os.environ.get("CWA_API_KEY","").strip()
if not KEY:
    raise SystemExit("CWA_API_KEY secret is missing")
BASE="https://opendata.cwa.gov.tw/historyapi/v1"
def get(path, params=None):
    q={"Authorization":KEY}
    if params: q.update(params)
    req=urllib.request.Request(BASE+path+"?"+urlencode(q),headers={"User-Agent":"XuanWeather-QPF-History-Discovery/1.0"})
    with urllib.request.urlopen(req,timeout=45) as r:
        return json.loads(r.read().decode("utf-8-sig"))
try:
    listing=get("/getDataId/")
except urllib.error.HTTPError as e:
    print(f"History API list: HTTP {e.code}")
    raise SystemExit(2)
except Exception as e:
    print(f"History API list failed: {type(e).__name__}")
    raise SystemExit(2)
items=listing.get("data") or listing.get("Data") or listing.get("records") or []
if isinstance(items,dict): items=items.get("dataset") or items.get("Dataset") or []
print(f"History API list response keys: {','.join(map(str,listing.keys()))}")
print(f"History API candidate records: {len(items) if isinstance(items,list) else 'unknown'}")
candidates=[]
def walk(x):
    if isinstance(x,dict):
        s=" ".join(str(v) for v in x.values() if isinstance(v,(str,int,float)))
        if any(k in s.lower() for k in ("qpf","定量降水","降水預報")):
            candidates.append((x,s[:500]))
        for v in x.values(): walk(v)
    elif isinstance(x,list):
        for v in x: walk(v)
walk(listing)
seen=set()
for obj,s in candidates:
    dataid=obj.get("dataid") or obj.get("Dataid") or obj.get("dataId") or obj.get("DataID")
    if dataid and dataid not in seen:
        seen.add(dataid)
        print(f"CANDIDATE dataid={dataid}; metadata={s}")
if not seen:
    print("No QPF-named History API entries found in returned list.")
print("No files downloaded and no map data changed.")
