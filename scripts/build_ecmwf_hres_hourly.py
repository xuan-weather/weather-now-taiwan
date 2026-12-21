#!/usr/bin/env python3
"""Build the shared ECMWF IFS HRES hourly temperature dataset independently."""
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from build_model_temperature_forecast import (
    GEOJSON_URL, OUTPUT_HRES, TZ, build_hres_hourly, get_json,
    township_key, township_sample_coordinates,
)

def main():
    OUTPUT_HRES.parent.mkdir(parents=True, exist_ok=True)
    try:
        previous = json.loads(OUTPUT_HRES.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        previous = {}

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
            print(f"Skip {key}: {exc}", flush=True)
            continue
        coords = [(lat, lon) for lat, lon in coords if 5 <= lat <= 35 and 110 <= lon <= 130]
        if not coords:
            continue
        seen.add(key)
        records.append((key, coords))

    if len(records) < 300:
        raise RuntimeError(f"有效鄉鎮座標不足：{len(records)}")

    payload = build_hres_hourly(records, previous)
    temp_path = OUTPUT_HRES.with_suffix(".json.tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\\n", encoding="utf-8")
    temp_path.replace(OUTPUT_HRES)
    print(f"Published local HRES snapshot: {payload['townshipCount']} townships; generated {payload['generatedAt']}", flush=True)

if __name__ == "__main__":
    main()
