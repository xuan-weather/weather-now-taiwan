#!/usr/bin/env python3
"""Build terrain-aware, multi-point ECMWF/GFS township temperature forecasts."""
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from shapely.geometry import Point, shape

GEOJSON_URL = "https://geo.maderaojen.me/datasets/tw-townships/releases/v1/2026-07-04.1/data.geojson"
OUTPUT = Path("data/model-temperature-forecast.json")
OUTPUT_HRES = Path("data/ecmwf-hres-hourly.json")
TZ = ZoneInfo("Asia/Taipei")
BATCH_SIZE = 60
MAX_WORKERS = 1
SAMPLES_PER_TOWNSHIP = 9
MODELS = {
    "ecmwf-temp-forecast": ("ECMWF IFS", "https://api.open-meteo.com/v1/ecmwf"),
    "gfs-temp-forecast": ("NOAA GFS", "https://api.open-meteo.com/v1/gfs"),
}

def get_json(url, timeout=90, attempts=6):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; XuanWeather/1.0; +https://github.com/xuan-weather/weather-now-taiwan)",
        "Accept": "application/json", "Connection": "close",
    })
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = exc
            code = getattr(exc, "code", None)
            transient = code is None or code in (408, 425, 429) or (isinstance(code, int) and code >= 500)
            if not transient or attempt == attempts:
                raise
            retry_after = getattr(getattr(exc, 'headers', None), 'get', lambda *_: None)('Retry-After')
            if code == 429:
                try:
                    delay = max(int(retry_after), min(15 * attempt, 90)) if retry_after else min(15 * attempt, 90)
                except (TypeError, ValueError):
                    delay = min(15 * attempt, 90)
            else:
                delay = min(5 * (2 ** (attempt - 1)), 45)
            print(f"Transient API error ({attempt}/{attempts}): {exc}; retrying in {delay}s", flush=True)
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

def township_sample_coordinates(feature):
    geom = shape(feature.get("geometry"))
    if geom.is_empty:
        raise ValueError("empty township geometry")
    representative = geom.representative_point()
    minx, miny, maxx, maxy = geom.bounds
    # Dense interior lattice: narrow mountain townships often reject most
    # points from a 3x3 grid, leaving only 3-5 samples and a visibly smoothed map.
    candidates = [representative]
    grid_size = 11
    for iy in range(grid_size):
        fy = (iy + 0.5) / grid_size
        for ix in range(grid_size):
            fx = (ix + 0.5) / grid_size
            point = Point(minx + (maxx-minx)*fx, miny + (maxy-miny)*fy)
            if geom.covers(point) and point.distance(representative) > 1e-7:
                candidates.append(point)
    # Farthest-point sampling distributes the 9 API locations across each
    # township's actual polygon, including elongated mountain valleys/slopes.
    selected = [representative]
    remaining = candidates[1:]
    while remaining and len(selected) < SAMPLES_PER_TOWNSHIP:
        point = max(remaining, key=lambda p: min(p.distance(s) for s in selected))
        selected.append(point)
        remaining.remove(point)
    return [(round(p.y, 5), round(p.x, 5)) for p in selected]

def forecast_batch(endpoint, locations):
    params = {
        "latitude": ",".join(f"{lat:.5f}" for lat, _ in locations),
        "longitude": ",".join(f"{lon:.5f}" for _, lon in locations),
        "hourly": "temperature_2m", "forecast_days": "7",
        "timezone": "Asia/Taipei", "temperature_unit": "celsius",
    }
    payload = get_json(endpoint + "?" + urllib.parse.urlencode(params))
    rows = payload if isinstance(payload, list) else [payload]
    if len(rows) != len(locations):
        raise RuntimeError(f"API 回傳 {len(rows)} 筆，預期 {len(locations)} 筆")
    return rows

def daily_extremes(row):
    hourly = row.get("hourly") or {}
    times, temps = hourly.get("time") or [], hourly.get("temperature_2m") or []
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

def average_daily_records(records):
    result = {}
    dates = set().union(*(record.keys() for record in records)) if records else set()
    for day in dates:
        highs = [r[day]["high"] for r in records if day in r]
        lows = [r[day]["low"] for r in records if day in r]
        if highs and lows:
            result[day] = {
                "high": round(sum(highs) / len(highs), 2),
                "low": round(sum(lows) / len(lows), 2),
                "count": min(r[day]["count"] for r in records if day in r),
                "sampleCount": min(len(highs), len(lows)),
            }
    return result


def build_hres_hourly(records, previous):
    """Fetch one representative HRES hourly series per Taiwan township in low-volume batches."""
    endpoint = "https://api.open-meteo.com/v1/ecmwf"
    point_records = [(key, coords[0][0], coords[0][1]) for key, coords in records if coords]
    batches = [point_records[i:i+BATCH_SIZE] for i in range(0, len(point_records), BATCH_SIZE)]
    townships = {}
    for batch_no, batch in enumerate(batches, 1):
        print(f"ECMWF HRES hourly: batch {batch_no}/{len(batches)} ({len(batch)} townships)", flush=True)
        params = {
            "latitude": ",".join(f"{lat:.5f}" for _, lat, _ in batch),
            "longitude": ",".join(f"{lon:.5f}" for _, _, lon in batch),
            "hourly": "temperature_2m", "forecast_days": "10",
            "timezone": "Asia/Taipei", "temperature_unit": "celsius",
        }
        payload = get_json(endpoint + "?" + urllib.parse.urlencode(params))
        rows = payload if isinstance(payload, list) else [payload]
        if len(rows) != len(batch):
            raise RuntimeError(f"HRES batch {batch_no}: API 回傳 {len(rows)} 筆，預期 {len(batch)} 筆")
        for (key, lat, lon), row in zip(batch, rows):
            hourly = row.get("hourly") or {}
            times = hourly.get("time") or []
            values = hourly.get("temperature_2m") or []
            if not times or len(times) != len(values):
                continue
            townships[key] = {
                "lat": lat, "lon": lon,
                "time": times,
                "temperature_2m": values,
            }
        print(f"ECMWF HRES hourly: collected {len(townships)}/{len(point_records)} townships", flush=True)
    if len(townships) < 300:
        raise RuntimeError(f"HRES 有效鄉鎮僅 {len(townships)} 筆，拒絕覆蓋舊資料")
    return {
        "schemaVersion": 1,
        "success": True,
        "source": "Open-Meteo ECMWF IFS HRES",
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "forecastDays": 10,
        "townshipCount": len(townships),
        "townships": townships,
    }

def main():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = json.loads(OUTPUT.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        previous = {}
    old_models = previous.get("models", {}) if isinstance(previous, dict) else {}
    try:
        previous_hres = json.loads(OUTPUT_HRES.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        previous_hres = {}
    geo = get_json(GEOJSON_URL)
    features = geo.get("features") or []
    if len(features) < 300:
        raise RuntimeError(f"鄉鎮 GeoJSON 筆數異常：{len(features)}")

    records, seen = [], set()
    for feature in features:
        key = township_key(feature)
        if not key or key in seen:
            continue
        try:
            coords = township_sample_coordinates(feature)
        except Exception as exc:
            print(f"Skip {key}: {exc}")
            continue
        coords = [(lat, lon) for lat, lon in coords if 5 <= lat <= 35 and 110 <= lon <= 130]
        if not coords:
            continue
        seen.add(key)
        records.append((key, coords))
    if len(records) < 300:
        raise RuntimeError(f"有效鄉鎮座標不足：{len(records)}")

    models, errors = dict(old_models), {}
    for model_id, (label, endpoint) in MODELS.items():
        try:
            point_records = [(key, idx, lat, lon) for key, coords in records for idx, (lat, lon) in enumerate(coords)]
            point_daily = {}
            batches = [point_records[i:i+BATCH_SIZE] for i in range(0, len(point_records), BATCH_SIZE)]
            def fetch_one(batch_no, batch):
                print(f"{label}: batch {batch_no}/{len(batches)} ({len(batch)} terrain samples)", flush=True)
                rows = forecast_batch(endpoint, [(lat, lon) for _, _, lat, lon in batch])
                return batch_no, batch, rows

            # Keep each multi-location request below the provider's common
            # location limit, while overlapping a few independent requests.
            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                futures = [pool.submit(fetch_one, batch_no, batch)
                           for batch_no, batch in enumerate(batches, 1)]
                completed = 0
                for future in as_completed(futures):
                    batch_no, batch, rows = future.result()
                    for (key, idx, lat, lon), row in zip(batch, rows):
                        daily = daily_extremes(row)
                        if daily:
                            point_daily[(key, idx)] = {"lat": lat, "lon": lon, "daily": daily}
                    completed += 1
                    print(f"{label}: completed {completed}/{len(batches)} batches", flush=True)

            towns, representative_towns, spatial_samples = {}, {}, []
            for key, coords in records:
                samples = [point_daily[(key, idx)] for idx in range(len(coords)) if (key, idx) in point_daily]
                if not samples:
                    continue
                daily_records = [sample["daily"] for sample in samples]
                representative_towns[key] = daily_records[0]
                towns[key] = average_daily_records(daily_records)
                for sample in samples:
                    spatial_samples.append({"key": key, "lat": sample["lat"], "lon": sample["lon"], "elevation": sample.get("elevation"), "daily": sample["daily"]})
            if len(towns) < 300:
                raise RuntimeError(f"有效鄉鎮預報僅 {len(towns)} 筆，拒絕覆蓋舊資料")
            models[model_id] = {
                "success": True, "name": label,
                "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
                "townshipCount": len(towns), "sampleCount": len(spatial_samples),
                "townships": towns,
                "representativeTownships": representative_towns,
                "spatialSamples": spatial_samples,
                "terrainMethod": "Open-Meteo DEM-downscaled temperature_2m; up to 9 township-interior samples; 16-neighbor local kriging (38 km range) for continuous model maps; township area mean",
                "source": "Open-Meteo " + label,
            }
            print(f"{label}: published {len(towns)} townships from {len(spatial_samples)} terrain samples")
        except Exception as exc:
            errors[model_id] = str(exc)
            print(f"ERROR {label}: {exc}", file=sys.stderr)
            if model_id not in models:
                models[model_id] = {"success": False, "name": label, "townshipCount": 0, "townships": {}, "error": str(exc)}

    try:
        hres_payload = build_hres_hourly(records, previous_hres)
        print(f"ECMWF HRES hourly: ready with {hres_payload['townshipCount']} townships")
    except Exception as exc:
        print(f"WARNING ECMWF HRES hourly refresh failed: {exc}", file=sys.stderr)
        hres_payload = previous_hres or {
            "schemaVersion": 1, "success": False,
            "source": "Open-Meteo ECMWF IFS HRES",
            "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
            "forecastDays": 10, "townshipCount": 0, "townships": {},
            "error": str(exc),
        }
    OUTPUT_HRES.write_text(json.dumps(hres_payload, ensure_ascii=False, separators=(",", ":")) + "\\n", encoding="utf-8")

    payload = {
        "schemaVersion": 2, "timezone": "Asia/Taipei",
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "forecastDays": 7, "townshipGeoJSONCount": len(features),
        "validTownshipCount": len(records), "samplesPerTownship": SAMPLES_PER_TOWNSHIP,
        "models": models, "lastErrors": errors,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    if len(errors) == len(MODELS):
        raise RuntimeError("兩種模式都更新失敗；保留舊資料（若有），本次 workflow 標記失敗")
    if errors:
        print("WARNING: one model failed; preserved its previous published dataset if available")

if __name__ == "__main__":
    main()
