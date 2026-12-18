#!/usr/bin/env python3
"""Probe the official CWA 5 km typhoon QPF XML products without publishing map data."""
import os, sys, urllib.request, urllib.error
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

KEY = os.environ.get("CWA_API_KEY", "").strip()
if not KEY:
    raise SystemExit("CWA_API_KEY secret is missing")
BASE = "https://opendata.cwa.gov.tw/fileapi/v1/opendataapi/{}"

def local(tag):
    return tag.split("}", 1)[-1]

def first(root, name):
    for node in root.iter():
        if local(node.tag) == name and node.text:
            return node.text.strip()
    return ""

def probe(dataid):
    url = BASE.format(dataid) + "?" + urlencode({"Authorization": KEY, "format": "XML"})
    req = urllib.request.Request(url, headers={"User-Agent": "XuanWeather-QPF-XML-Diagnostic/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            raw = response.read()
            ctype = response.headers.get("Content-Type", "")
            status = response.status
    except urllib.error.HTTPError as exc:
        print(f"{dataid}: HTTP {exc.code}")
        return False
    except Exception as exc:
        print(f"{dataid}: request failed ({type(exc).__name__})")
        return False

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        print(f"{dataid}: HTTP {status}, content-type={ctype}, non-XML response ({len(raw)} bytes)")
        return False

    dataset_id = first(root, "Dataid")
    issue = first(root, "IssueTime")
    update = first(root, "Update")
    start = first(root, "StartTime")
    end = first(root, "EndTime")
    text_nodes = [n for n in root.iter() if local(n.tag) == "ContentText" and n.text]
    matrix_ok = False
    shape = "missing"
    if text_nodes:
        lines = [line.strip() for line in text_nodes[0].text.strip().splitlines() if line.strip()]
        widths = [len(line.split(",")) for line in lines]
        shape = f"{len(lines)} rows x {widths[0] if widths else 0} columns"
        matrix_ok = bool(lines and widths and all(w == widths[0] for w in widths))
    stamp = update or issue
    fresh = False
    age_hours = None
    if stamp:
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_hours = (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds() / 3600
            fresh = -1 <= age_hours <= 24
        except ValueError:
            pass
    age_label = f"{age_hours:.1f}h" if age_hours is not None else "unknown"
    print(f"{dataid}: HTTP {status}, content-type={ctype}, Dataid={dataset_id or 'unknown'}, IssueTime={issue or 'unknown'}, Update={update or 'unknown'}, age={age_label}, fresh24h={fresh}, interval={start or '?'} to {end or '?'}, matrix={shape}, rectangular={matrix_ok}")
    return bool(text_nodes and matrix_ok and dataset_id and fresh)

ok = 0
for i in range(1, 9):
    if probe(f"F-C0041-{i:03d}"):
        ok += 1
print(f"Fresh XML matrix products (updated within 24h): {ok}/8")
print("Diagnostic only: no files, map data, or forecast layers were changed.")
if ok == 0:
    raise SystemExit("No fresh official XML product returned; integration remains disabled.")
