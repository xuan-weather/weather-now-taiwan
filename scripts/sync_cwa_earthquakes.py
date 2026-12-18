import json
import re
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

KEY = os.environ.get("CWA_API_KEY", "").strip()
if not KEY:
    raise SystemExit("CWA_API_KEY is missing; refusing to publish an empty earthquake snapshot.")

BASE = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/"
DATASETS = ("E-A0015-001", "E-A0016-001")

def get_json(dataset):
    query = urllib.parse.urlencode({"Authorization": KEY, "format": "JSON", "limit": 100})
    url = BASE + dataset + "?" + query
    request = urllib.request.Request(url, headers={"User-Agent": "XuanWeather-Earthquake-Sync/1.0", "Cache-Control": "no-cache"})
    last = None
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                payload = json.loads(response.read().decode("utf-8-sig"))
            if str(payload.get("success", "true")).lower() == "false":
                raise RuntimeError(str(payload.get("result") or payload))
            return payload
        except Exception as error:
            last = error
            print(f"{dataset} attempt {attempt}/4 failed: {error}")
            if attempt < 4:
                time.sleep(attempt * 4)
    raise RuntimeError(f"{dataset} fetch failed: {last}")

def norm(key):
    return "".join(ch.lower() for ch in str(key) if ch.isalnum())

def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from walk(value)

def values_for(obj):
    out = {}
    for item in walk(obj):
        if isinstance(item, dict):
            for key, value in item.items():
                k = norm(key)
                if isinstance(value, (str, int, float)) and value not in (None, ""):
                    out.setdefault(k, value)
    return out

def pick(values, *keys):
    for key in keys:
        value = values.get(norm(key))
        if value not in (None, ""):
            return value
    return None

def intensity_rank(value):
    if value is None:
        return None
    text = str(value).strip().replace("級", "")
    ranks = {"0": 0, "1": 1, "2": 2, "3": 3, "4": 4,
             "5弱": 5.1, "5強": 5.2, "6弱": 6.1, "6強": 6.2, "7": 7}
    return ranks.get(text)

def collect_max_intensity(obj):
    candidates = []
    def visit(node):
        if isinstance(node, dict):
            normalized = {norm(key): value for key, value in node.items()}
            raw = normalized.get("areaintensity")
            rank = intensity_rank(raw)
            if rank is not None:
                county = normalized.get("countyname") or normalized.get("areadesc") or normalized.get("areaname") or ""
                candidates.append((rank, str(raw).strip().replace("級", ""), str(county).strip()))
            for value in node.values():
                if isinstance(value, (dict, list)):
                    visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(obj)
    if candidates:
        maximum = max(item[0] for item in candidates)
        top = [item for item in candidates if item[0] == maximum]
        intensity = top[0][1]
        counties = sorted({item[2] for item in top if item[2]})
        label = intensity + "級"
        if counties:
            label += "（" + "、".join(counties[:3]) + ("等" if len(counties) > 3 else "") + "）"
        return label
    values = values_for(obj)
    report_content = pick(values, "ReportContent")
    if report_content:
        match = re.search(r"(?:各地區最大震度|地區最大震度|最大震度)[：:\s]*([0-7](?:弱|強)?)\s*級", str(report_content))
        if match:
            return match.group(1) + "級"
    return ""

def parse_event(container, dataset):
    values = values_for(container)
    lat = pick(values, "EpicenterLatitude", "Latitude", "lat")
    lon = pick(values, "EpicenterLongitude", "Longitude", "lon", "lng")
    magnitude = pick(values, "MagnitudeValue", "LocalMagnitude", "Magnitude")
    origin = pick(values, "OriginTime", "OriginDateTime", "EarthquakeTime", "Time")
    depth = pick(values, "FocalDepth", "Depth")
    location = pick(values, "Location", "EpicenterLocation", "Epicenter")
    number = pick(values, "EarthquakeNo", "ReportNo", "EventNo")
    intensity = collect_max_intensity(container)
    try:
        lat, lon, magnitude = float(lat), float(lon), float(magnitude)
    except (TypeError, ValueError):
        return None
    if not (20 <= lat <= 27.5 and 117 <= lon <= 125 and 0 <= magnitude <= 10):
        return None
    try:
        depth = float(depth) if depth is not None else None
    except (TypeError, ValueError):
        depth = None
    origin = str(origin or "").replace("T", " ").replace("Z", "").strip()
    if not origin:
        return None
    return {
        "id": f"{number or 'EQ'}|{origin}|{lat:.4f}|{lon:.4f}",
        "time": origin,
        "latitude": round(lat, 5),
        "longitude": round(lon, 5),
        "magnitude": round(magnitude, 1),
        "depthKm": round(depth, 1) if depth is not None else None,
        "location": str(location or "震央附近"),
        "maxIntensity": str(intensity or ""),
        "sourceDataset": dataset,
        "sourceType": "顯著有感地震" if dataset == "E-A0015-001" else "小區域有感地震",
    }

def extract(payload, dataset):
    records = payload.get("records") or {}
    candidates = []
    for key, value in records.items():
        if isinstance(value, list):
            candidates.extend(value)
        elif isinstance(value, dict):
            candidates.append(value)
    if not candidates:
        candidates = [payload]
    events = []
    for candidate in candidates:
        event = parse_event(candidate, dataset)
        if event:
            events.append(event)
    return events

all_events = {}
for dataset in DATASETS:
    payload = get_json(dataset)
    events = extract(payload, dataset)
    print(dataset, "parsed:", len(events))
    for event in events:
        key = (event["time"], event["latitude"], event["longitude"], event["magnitude"])
        previous = all_events.get(key)
        if previous is None or event["sourceDataset"] == "E-A0015-001":
            all_events[key] = event

events = sorted(all_events.values(), key=lambda item: item["time"], reverse=True)
if not events:
    raise SystemExit("CWA response parsed successfully but no valid earthquake records were found; preserving previous snapshot.")
now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
target = Path("data/cwa-earthquakes.json")
target.parent.mkdir(parents=True, exist_ok=True)
payload = {
    "source": "中央氣象署開放資料平台",
    "datasets": list(DATASETS),
    "updatedAt": now,
    "eventCount": len(events),
    "events": events,
}
target.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
print("Published", len(events), "earthquake events.")
