#!/usr/bin/env python3
"""Build shared ECMWF/GFS township temperature forecasts for the static map."""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from shapely.geometry import shape

GEOJSON_URL = "https://geo.maderaojen.me/datasets/tw-townships/releases/v1/2026-07-04.1/data.geojson"
OUTPUT = Path("data/model-temperature-forecast.json")
TZ = ZoneInfo("Asia/Taipei")
BATCH_SIZE = 60
MODELS = {
    "ecmwf-temp-forecast": ("ECMWF IFS", "https://api.open-meteo.com/v1/ecmwf"),
    "gfs-temp-forecast": ("NOAA GFS", "https://api.open-meteo.com/v1/gfs"),
}

def get_json(url, timeout=180, attempts=4):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; XuanWeather/1.0; +https://github.com/xuan-weather/weather-now-taiwan)",
        "Accept": "application/json",
        "Connection": "close",
    })
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = exc
            # Retry transient runner/network/TLS failures and 5xx responses.
            code = getattr(exc, "code", None)
            transient = code is None or code == 408 or code == 425 or code == 429 or (isinstance(code, int) and code >= 500)
            if not transient or attempt == attempts:
                raise
            delay = min(8 * attempt, 30)
            print(f"Transient forecast API error (attempt {attempt}/{attempts}): {exc}; retrying in {delay}s", flush=True)
            time.sleep(delay)
    raise last_error

def norm(value):
    return re.sub(r"\\s+", "", str(value or "").strip().replace("台", "臺"))

def find_prop(props, patterns):
    for pattern in patterns:
        for key, value in props.items():
            if re.fullmatch(pattern, str(key), re.I) and value not in (None, "") and not isinstance(value, (dict, list)):
                return str(value).strip()
    return ""

def township_key(feature):
    props = feature.get("properties") or {}
    county = find_prop(props, [r"COUNTYNAME", r"COUNTY_NAM", r"COUNTY", r"COUNTY_N", r"COUNTY_NAME", r"縣市"])
    town = find_prop(props, [r"TOWNNAME", r"TOWN_NAM", r"TOWN_N", r"TOWN", r"NAME"])
    if not town:
        for key, value in props.items():
            if re.search(r"town.*name|name.*town", str(key), re.I) and value not in (None, ""):
                town = str(value).strip()
                break
    return norm(county) + "|" + norm(town) if county and town else ""

def representative_coordinate(feature):
    geom = shape(feature.get("geometry"))
    if geom.is_empty:
        raise ValueError("empty township geometry")
    point = geom.representative_point()
    return round(point.y, 5), round(point.x, 5)

def forecast_batch(endpoint, locations):
    params = {
        "latitude": ",".join(f"{lat:.5f}" for lat, _ in locations),
        "longitude": ",".join(f"{lon:.5f}" for _, lon in locations),
        "hourly": "temperature_2m",
        "forecast_days": "7",
        "timezone": "Asia/Taipei",
        "temperature_unit": "celsius",
    }
    url = endpoint + "?" + urllib.parse.urlencode(params)
    payload = get_json(url)
    rows = payload if isinstance(payload, list) else [payload]
    if len(rows) != len(locations):
        raise RuntimeError(f"API 回傳 {len(rows)} 筆，預期 {len(locations)} 筆")
    return rows

def daily_extremes(row):
    hourly = row.get("hourly") or {}
    times = hourly.get("time") or []
    temps = hourly.get("temperature_2m") or []
    if len(times) != len(temps):
        raise RuntimeError("hourly.time 與 temperature_2m 長度不一致")
    result = {}
    for stamp, raw in zip(times, temps):
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        day = str(stamp)[:10]
        item = result.setdefault(day, {"high": value, "low": value, "count": 0})
        item["high"] = max(item["high"], value)
        item["low"] = min(item["low"], value)
        item["count"] += 1
    return result

def main():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = json.loads(OUTPUT.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        previous = {}
    old_models = previous.get("models", {}) if isinstance(previous, dict) else {}

    geo = get_json(GEOJSON_URL)
    features = geo.get("features") or []
    if len(features) < 300:
        raise RuntimeError(f"鄉鎮 GeoJSON 筆數異常：{len(features)}")
    records = []
    seen = set()
    for feature in features:
        key = township_key(feature)
        if not key or key in seen:
            continue
        try:
            lat, lon = representative_coordinate(feature)
        except Exception as exc:
            print(f"Skip {key}: {exc}")
            continue
        if not (5 <= lat <= 35 and 110 <= lon <= 130):
            continue
        seen.add(key)
        records.append((key, lat, lon))
    if len(records) < 300:
        raise RuntimeError(f"有效鄉鎮座標不足：{len(records)}")

    models = dict(old_models)
    errors = {}
    for model_id, (label, endpoint) in MODELS.items():
        try:
            towns = {}
            batches = [records[i:i+BATCH_SIZE] for i in range(0, len(records), BATCH_SIZE)]
            for batch_no, batch in enumerate(batches, 1):
                print(f"{label}: batch {batch_no}/{len(batches)} ({len(batch)} townships)")
                rows = forecast_batch(endpoint, [(lat, lon) for _, lat, lon in batch])
                for (key, _, _), row in zip(batch, rows):
                    daily = daily_extremes(row)
                    if daily:
                        towns[key] = daily
                if batch_no < len(batches):
                    time.sleep(2.5)
            if len(towns) < 300:
                raise RuntimeError(f"有效鄉鎮預報僅 {len(towns)} 筆，拒絕覆蓋舊資料")
            models[model_id] = {
                "success": True,
                "name": label,
                "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
                "townshipCount": len(towns),
                "townships": towns,
                "source": "Open-Meteo " + label,
            }
            print(f"{label}: published {len(towns)} township records")
        except Exception as exc:
            errors[model_id] = str(exc)
            print(f"ERROR {label}: {exc}", file=sys.stderr)
            if model_id not in models:
                models[model_id] = {
                    "success": False, "name": label, "townshipCount": 0,
                    "townships": {}, "error": str(exc),
                }

    payload = {
        "schemaVersion": 1,
        "timezone": "Asia/Taipei",
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "forecastDays": 7,
        "townshipGeoJSONCount": len(features),
        "validTownshipCount": len(records),
        "models": models,
        "lastErrors": errors,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\\n", encoding="utf-8")
    if len(errors) == len(MODELS):
        raise RuntimeError("兩種模式都更新失敗；保留舊資料（若有），本次 workflow 標記失敗")
    if errors:
        print("WARNING: one model failed; preserved its previous published dataset if available")

if __name__ == "__main__":
    main()
