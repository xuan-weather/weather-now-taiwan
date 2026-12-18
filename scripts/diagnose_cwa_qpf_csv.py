#!/usr/bin/env python3
"""Safely probe whether documented CWA QPF product IDs expose CSV ZIP files."""
import os, sys, urllib.request, urllib.error, zipfile, io
from urllib.parse import urlencode

KEY=os.environ.get("CWA_API_KEY","").strip()
if not KEY:
    raise SystemExit("CWA_API_KEY secret is missing")
IDS=["F-C0035-015","F-C0035-017","F-C0035-023","F-C0035-024"]
BASE="https://opendata.cwa.gov.tw/fileapi/v1/opendataapi/{}"
found=False
for dataid in IDS:
    url=BASE.format(dataid)+"?"+urlencode({"Authorization":KEY,"format":"ZIP"})
    req=urllib.request.Request(url,headers={"User-Agent":"XuanWeather-QPF-Diagnostic/1.0"})
    try:
        with urllib.request.urlopen(req,timeout=60) as r:
            body=r.read()
            status=r.status
            ctype=r.headers.get("Content-Type","")
            final_host=urllib.request.urlparse(r.geturl()).netloc
        is_zip=body[:4] in (b"PK\x03\x04",b"PK\x05\x06",b"PK\x07\x08")
        print(f"{dataid}: HTTP {status}; type={ctype}; bytes={len(body)}; zip={is_zip}; final_host={final_host}")
        if is_zip:
            try:
                with zipfile.ZipFile(io.BytesIO(body)) as z:
                    names=z.namelist()
                    csvs=[n for n in names if n.lower().endswith(".csv")]
                    print(f"  ZIP entries={len(names)}; csv_entries={len(csvs)}")
                    for name in csvs[:8]:
                        print(f"  CSV: {name}")
                    if csvs:
                        found=True
            except zipfile.BadZipFile:
                print("  ZIP signature present but archive could not be read")
    except urllib.error.HTTPError as e:
        print(f"{dataid}: HTTP {e.code}; file download unavailable for this ID/format")
    except Exception as e:
        print(f"{dataid}: request failed ({type(e).__name__}); details withheld")
if found:
    print("RESULT: at least one tested product ID returned CSV inside ZIP.")
    sys.exit(0)
print("RESULT: none of the tested F-C0035 IDs returned a CSV ZIP.")
print("No map data was changed. A separate official CSV file identifier or download route is still required.")
sys.exit(2)
