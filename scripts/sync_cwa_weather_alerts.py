#!/usr/bin/env python3
"""Atomically sync every current CWA CAP warning product from the official S3 bucket."""
import json
import os
import re
import time
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = "https://cwaopendata.s3.ap-northeast-1.amazonaws.com/"
LIST_URL = BASE + "?list-type=2&prefix=Warning/"
TARGET = Path("data/cwa-weather-alert-caps.json")
NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
CAP_NS = "{urn:oasis:names:tc:emergency:cap:1.2}"
import hashlib
import io
import zipfile
FIXED_KEYS = {
    "W-C0033-006": "strongWind",
    "W-C0033-003": "heavyRain",
    "W-C0033-010": "denseFog",
    "W-C0033-007": "thunderstorm",
}

def get(url, attempts=4):
    last = None
    for n in range(attempts):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "XuanWeather-CWA-CAP-Sync/2.0",
                "Accept": "application/xml,text/xml,*/*",
                "Cache-Control": "no-cache, no-store, max-age=0",
                "Pragma": "no-cache",
            })
            with urllib.request.urlopen(req, timeout=40) as response:
                return response.read()
        except Exception as exc:
            last = exc
            if n + 1 < attempts:
                time.sleep(2 * (n + 1))
    raise RuntimeError(f"下載失敗：{url}；{last}")

def parse_cap(body, object_key):
    root = ET.fromstring(body)
    sent = (root.findtext(CAP_NS + "sent") or "").strip()
    identifier = (root.findtext(CAP_NS + "identifier") or "").strip()
    status = (root.findtext(CAP_NS + "status") or "").strip()
    msg_type = (root.findtext(CAP_NS + "msgType") or "").strip()
    if not sent or not identifier or status != "Actual":
        raise ValueError(f"CAP 欄位不完整或非 Actual：{object_key}")
    datetime.fromisoformat(sent.replace("Z", "+00:00"))
    return sent, identifier, msg_type


ATOM_URL = "https://alerts.ncdr.nat.gov.tw/RssAtomFeed.ashx"
ATOM_NS = "{http://www.w3.org/2005/Atom}"

def sync_thunderstorm_caps():
    """Read the public NCDR ATOM CAP directory and keep all active CWA thunderstorm incidents."""
    feed_root = ET.fromstring(get(ATOM_URL))
    entries = feed_root.findall(".//" + ATOM_NS + "entry")
    candidates = []
    seen_urls = set()
    for entry in entries:
        entry_id = (entry.findtext(ATOM_NS + "id") or "").strip()
        title = (entry.findtext(ATOM_NS + "title") or "").strip()
        if "thunderstorm" not in entry_id.lower() and "雷雨" not in title:
            continue
        links = []
        for link in entry.findall(ATOM_NS + "link"):
            href = (link.attrib.get("href") or "").strip()
            if href and href not in seen_urls:
                seen_urls.add(href)
                links.append((link.attrib.get("rel", ""), href))
        links.sort(key=lambda item: 0 if item[0] == "enclosure" else 1)
        for _, href in links:
            try:
                body = get(urllib.parse.urljoin(ATOM_URL, href))
                root = ET.fromstring(body)
                identifier = (root.findtext(CAP_NS + "identifier") or "").strip()
                sender = (root.findtext(CAP_NS + "sender") or "").strip()
                status = (root.findtext(CAP_NS + "status") or "").strip()
                msg_type = (root.findtext(CAP_NS + "msgType") or "").strip()
                sent = (root.findtext(CAP_NS + "sent") or "").strip()
                if not identifier or "thunderstorm" not in identifier.lower() or sender != "weather@cwa.gov.tw" or status != "Actual" or not sent:
                    continue
                datetime.fromisoformat(sent.replace("Z", "+00:00"))
                incidents = (root.findtext(CAP_NS + "incidents") or "").strip()
                references = (root.findtext(CAP_NS + "references") or "").strip()
                info = root.find(CAP_NS + "info")
                expires = (info.findtext(CAP_NS + "expires") if info is not None else "") or ""
                candidates.append({
                    "identifier": identifier, "sent": sent, "msgType": msg_type,
                    "incidents": incidents, "references": references,
                    "expires": expires, "body": body.decode("utf-8-sig")
                })
                break
            except Exception:
                continue

    # Older messages are processed first so Update/Cancel references can be followed.
    by_identifier = {}
    active = {}
    for item in sorted({x["identifier"]: x for x in candidates}.values(), key=lambda x: x["sent"]):
        identifier = item["identifier"]
        ref_parts = [part.strip() for part in item["references"].split(",") if part.strip()]
        ref_ids = [ref_parts[i] for i in range(1, len(ref_parts), 3)]
        root_key = next((by_identifier[r] for r in ref_ids if r in by_identifier), "")
        if not root_key:
            root_key = "incident:" + item["incidents"] if item["incidents"] else "event:" + identifier.rsplit("_", 1)[-1]
        by_identifier[identifier] = root_key
        if item["msgType"] == "Cancel":
            active.pop(root_key, None)
            continue
        if item["msgType"] not in ("Alert", "Update"):
            continue
        expiry = item["expires"]
        if expiry:
            try:
                if datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                    active.pop(root_key, None)
                    continue
            except ValueError:
                pass
        active[root_key] = item

    feeds = {}
    diagnostics = []
    for root_key, item in active.items():
        feed_key = "thunderstorm_" + hashlib.sha256(root_key.encode("utf-8")).hexdigest()[:16]
        feeds[feed_key] = item["body"]
        diagnostics.append((feed_key, item["sent"], item["msgType"], len(item["body"].encode("utf-8"))))
    return feeds, diagnostics

def main():
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    previous = {}
    if TARGET.exists():
        try:
            previous = json.loads(TARGET.read_text(encoding="utf-8")).get("feeds", {})
        except Exception:
            previous = {}

    objects = []
    token = ""
    listing_error = None
    try:
        while True:
            page_url = LIST_URL + "&_xuan_refresh=" + str(int(time.time()))
            if token:
                page_url += "&continuation-token=" + urllib.parse.quote(token, safe="")
            page = ET.fromstring(get(page_url))
            for item in page.findall("s3:Contents", NS):
                key = (item.findtext("s3:Key", default="", namespaces=NS) or "").strip()
                if re.fullmatch(r"Warning/W-C003[34]-\\d{3}\\.(?:cap|zip)", key):
                    objects.append(key)
            truncated = (page.findtext("s3:IsTruncated", default="false", namespaces=NS) or "false").lower() == "true"
            if not truncated:
                break
            token = (page.findtext("s3:NextContinuationToken", default="", namespaces=NS) or "").strip()
            if not token:
                raise RuntimeError("S3 清單標示仍有下一頁，但缺少 continuation token")
    except Exception as exc:
        listing_error = exc
        print(f"警告：S3 清單 API 無法使用，改以官方固定產品路徑逐項探測：{exc}")

    # S3 ListObjectsV2 若暫時回 404，仍可直接讀取 CWA 公開的固定 CAP 產品物件。
    if not objects:
        for product_id in (
            "W-C0033-003", "W-C0033-004", "W-C0033-005", "W-C0033-006",
            "W-C0033-007", "W-C0033-008", "W-C0033-009", "W-C0033-010",
            "W-C0034-001",
        ):
            ext = "zip" if product_id == "W-C0033-007" else "cap"
            objects.append(f"Warning/{product_id}.{ext}")

    objects = sorted(set(objects))

    feeds = {}
    diagnostics = []
    for object_key in objects:
        filename = object_key.rsplit("/", 1)[-1]
        data_id = filename.rsplit(".", 1)[0]
        url = BASE + urllib.parse.quote(object_key, safe="/") + "?_xuan_refresh=" + str(int(time.time()))
        try:
            downloaded = get(url)
        except RuntimeError as exc:
            if "HTTP Error 404" in str(exc) or "Not Found" in str(exc):
                print(f"略過未發布的 CAP 產品：{object_key}")
                continue
            raise
        cap_files = []
        if filename.lower().endswith(".zip"):
            if data_id != "W-C0033-007":
                raise RuntimeError(f"非預期 ZIP CAP 產品：{object_key}")
            try:
                with zipfile.ZipFile(io.BytesIO(downloaded)) as archive:
                    cap_files = [(name, archive.read(name)) for name in archive.namelist() if name.lower().endswith(".cap") and not name.endswith("/")]
            except Exception as exc:
                raise RuntimeError(f"大雷雨 ZIP 無法解壓：{exc}") from exc
            if not cap_files:
                raise RuntimeError("W-C0033-007 ZIP 未包含任何 CAP 檔，拒絕發布空大雷雨資料")
        else:
            cap_files = [(filename, downloaded)]

        for inner_name, body in cap_files:
            sent, identifier, msg_type = parse_cap(body, object_key + "!" + inner_name)
            if data_id == "W-C0033-007":
                if "thunderstorm" not in identifier.lower():
                    raise RuntimeError(f"大雷雨 ZIP 內含非大雷雨 CAP：{identifier}")
                key = "thunderstorm_" + hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:16]
            else:
                key = FIXED_KEYS.get(data_id, "other_" + data_id)
            old = previous.get(key, "")
            if old:
                try:
                    old_root = ET.fromstring(old)
                    old_sent = (old_root.findtext(CAP_NS + "sent") or "").strip()
                except Exception:
                    old_sent = ""
                if old_sent and sent < old_sent:
                    raise RuntimeError(f"{data_id}/{identifier} 官方來源版本 {sent} 比現有快取 {old_sent} 舊，拒絕降版")
            feeds[key] = body.decode("utf-8-sig")
            diagnostics.append((data_id + ":" + identifier, sent, msg_type, len(body)))

    if not feeds:
        raise RuntimeError("S3 清單不可用且所有固定 CAP 產品皆未取得，拒絕發布空快取；保留上一版資料")

    now_tw = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    payload = {
        "updatedAt": now_tw,
        "source": "中央氣象署官方 Warning CAP S3（全產品清單）",
        "productCount": len(feeds),
        "products": list(feeds),
        "feeds": feeds,
    }
    temp = TARGET.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    json.loads(temp.read_text(encoding="utf-8"))
    temp.replace(TARGET)

    summary = [
        "## 中央氣象署 CAP 全產品同步",
        f"- 台灣時間：{now_tw}",
        f"- 成功取得並驗證：{len(feeds)} 項",
        "- 同步方式：先完整下載與驗證，再一次性發布；任何一項失敗都不覆蓋舊快取",
        "- 解除處理：保留官方 Cancel 訊息，由前端依 CAP references/Cancel 判斷解除",
    ]
    for data_id, sent, msg_type, size in diagnostics:
        summary.append(f"- {data_id}: sent={sent}; msgType={msg_type}; {size} bytes")
    with open(os.environ.get("GITHUB_STEP_SUMMARY", "/dev/null"), "a", encoding="utf-8") as fp:
        fp.write("\n".join(summary) + "\n")
    print(f"同步完成：{len(feeds)} 項 CAP 產品")

if __name__ == "__main__":
    main()
