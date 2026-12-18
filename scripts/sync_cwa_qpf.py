#!/usr/bin/env python3
"""Sync official CWA quantitative precipitation forecast chart metadata."""
import json, os, sys, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

API_KEY=os.environ.get("CWA_API_KEY","").strip()
if not API_KEY:
    raise SystemExit("Missing CWA_API_KEY repository secret")
PRODUCTS=[
    ("0-12h","F-C0035-015","未來 0–12 小時"),
    ("12-24h","F-C0035-017","未來 12–24 小時"),
]
BASE="https://opendata.cwa.gov.tw/api/v1/rest/datastore/{}?Authorization={}&format=JSON"

def find_urls(obj, found):
    if isinstance(obj, dict):
        for k,v in obj.items():
            if str(k).lower()=="producturl" and isinstance(v,str) and v.startswith("https://"):
                found.append(v)
            else: find_urls(v,found)
    elif isinstance(obj,list):
        for v in obj: find_urls(v,found)

def fetch(product_id):
    url=BASE.format(product_id,API_KEY)
    req=urllib.request.Request(url,headers={"User-Agent":"XuanWeather/1.0"})
    with urllib.request.urlopen(req,timeout=30) as response:
        raw=response.read()
    text=raw.decode("utf-8-sig")
    found=[]
    try:
        find_urls(json.loads(text),found)
    except json.JSONDecodeError:
        root=ET.fromstring(text)
        for node in root.iter():
            if node.tag.split("}")[-1]=="ProductURL" and node.text:
                found.append(node.text.strip())
    if not found:
        raise RuntimeError(f"{product_id}: official ProductURL not found")
    return found[0]

now=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
result={"source":"中央氣象署定量降水預報（官方QPF）","updatedAt":now,"products":{}}
for key,pid,label in PRODUCTS:
    try:
        result["products"][key]={"dataId":pid,"label":label,"url":fetch(pid),"status":"available"}
    except Exception as exc:
        print(f"WARNING: {pid}: {exc}",file=sys.stderr)
        result["products"][key]={"dataId":pid,"label":label,"url":None,"status":"unavailable","error":str(exc)}
if not any(x.get("url") for x in result["products"].values()):
    raise SystemExit("No official QPF products were retrieved; refusing to publish empty snapshot")
Path("data/cwa-qpf.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print("Updated official CWA QPF metadata:", ", ".join(k for k,v in result["products"].items() if v.get("url")))
