#!/usr/bin/env python3
"""Render CWA CAP warnings as standalone Taiwan township PNG maps."""
import json, os, re, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.collections import PatchCollection, LineCollection
from shapely.geometry import shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data/cwa-weather-alert-caps.json"
OUT = ROOT / "warning-images"
GEO_URL = "https://geo.maderaojen.me/datasets/tw-townships/releases/v1/2026-07-04.1/data.geojson"
NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
NOW = datetime.now(timezone.utc)

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "XuanWeather-WarningMap/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))

def norm(s):
    return re.sub(r"\s+", "", str(s or "")).replace("臺", "台").replace("臺", "台")

def parse_time(s):
    if not s: return None
    try: return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception: return None

def rgb_color(info):
    for p in info.findall("cap:parameter", NS):
        name = (p.findtext("cap:valueName", default="", namespaces=NS) or "").strip()
        value = (p.findtext("cap:value", default="", namespaces=NS) or "").strip()
        if name == "website_color":
            nums = re.findall(r"\d+", value)
            if len(nums) >= 3:
                return "#" + "".join(f"{max(0,min(255,int(v))):02x}" for v in nums[:3])
        if name == "alert_color":
            return {"黃色":"#ffff00","橙色":"#ff8000","紅色":"#ff0000","紫色":"#9900cc","綠色":"#00a650","藍色":"#2196f3"}.get(value, "#ff9800")
    return "#ff9800"

def category(root, feed_key):
    text = " ".join([
        feed_key,
        root.findtext("cap:info/cap:event", default="", namespaces=NS),
        root.findtext("cap:info/cap:headline", default="", namespaces=NS),
        root.findtext("cap:identifier", default="", namespaces=NS)
    ])
    for terms, slug, label in [
        (("低溫","cold-surge"),"low-temperature","低溫特報"),
        (("豪雨","大雨","rainfall","extremely-rain"),"heavy-rain","豪雨／大雨特報"),
        (("強風","strong-wind"),"strong-wind","陸上強風特報"),
        (("濃霧","dense-fog"),"dense-fog","濃霧特報"),
        (("高溫","heat"),"high-temperature","高溫資訊"),
        (("大雷雨","thunderstorm"),"thunderstorm","大雷雨即時訊息"),
        (("颱風","typhoon"),"typhoon","颱風警報"),
    ]:
        if any(t.lower() in text.lower() for t in terms): return slug, label
    return "other", "其他氣象特報"

def props_text(props):
    return [norm(v) for v in props.values() if isinstance(v, str) and v.strip()]

def match_feature(area_name, features):
    target = norm(area_name)
    if not target: return None
    for f in features:
        vals = props_text(f.get("properties", {}))
        if target in vals: return f
        # Most Taiwan township datasets expose a composed name plus county/town fields.
        joined = norm("".join(vals))
        if target == joined: return f
        if target and any(v and target.endswith(v) and len(v) >= 2 for v in vals):
            county_tokens = [x for x in ("台北市","新北市","桃園市","台中市","台南市","高雄市","基隆市","新竹市","嘉義市","新竹縣","苗栗縣","彰化縣","南投縣","雲林縣","嘉義縣","屏東縣","宜蘭縣","花蓮縣","台東縣","澎湖縣","金門縣","連江縣") if target.startswith(x)]
            if county_tokens and any(norm(x).startswith(county_tokens[0]) for x in vals): return f
    return None

def polygons(geom):
    if not geom: return
    typ, coords = geom.get("type"), geom.get("coordinates", [])
    if typ == "Polygon":
        if coords: yield coords[0]
    elif typ == "MultiPolygon":
        for poly in coords:
            if poly: yield poly[0]
    elif typ == "GeometryCollection":
        for g in geom.get("geometries", []):
            yield from polygons(g)

def parse_feed(feed_key, xml_text, features):
    root = ET.fromstring(xml_text)
    if root.findtext("cap:status", default="", namespaces=NS) != "Actual": return None
    if root.findtext("cap:msgType", default="", namespaces=NS) == "Cancel": return None
    slug, label = category(root, feed_key)
    infos = root.findall("cap:info", NS)
    active_infos = []
    for info in infos:
        expires = parse_time(info.findtext("cap:expires", default="", namespaces=NS))
        if expires and expires <= NOW: continue
        color = rgb_color(info)
        level = ""
        for p in info.findall("cap:parameter", NS):
            if p.findtext("cap:valueName", default="", namespaces=NS) == "severity_level":
                level = p.findtext("cap:value", default="", namespaces=NS) or ""
        headline = info.findtext("cap:headline", default=label, namespaces=NS) or label
        for area in info.findall("cap:area", NS):
            area_name = area.findtext("cap:areaDesc", default="", namespaces=NS) or ""
            feature = match_feature(area_name, features)
            if feature:
                active_infos.append({"feature":feature,"color":color,"level":level or headline,"area":area_name})
    return {
        "slug":slug, "label":label,
        "headline": next((i.findtext("cap:headline", default="", namespaces=NS) for i in infos if i.findtext("cap:headline", default="", namespaces=NS)), label),
        "sent":root.findtext("cap:sent", default="", namespaces=NS),
        "expires":max((i.findtext("cap:expires", default="", namespaces=NS) or "" for i in infos), default=""),
        "description":"；".join(dict.fromkeys(i.findtext("cap:description", default="", namespaces=NS) or "" for i in infos if i.findtext("cap:description", default="", namespaces=NS))),
        "items":active_infos
    }

COUNTY_NAMES = ["臺北市","新北市","桃園市","臺中市","臺南市","高雄市","基隆市","新竹市","嘉義市","新竹縣","苗栗縣","彰化縣","南投縣","雲林縣","嘉義縣","屏東縣","宜蘭縣","花蓮縣","臺東縣","澎湖縣","金門縣","連江縣"]

def county_of(feature):
    # Identify county/city from the authoritative township feature attributes.
    for value in feature.get("properties", {}).values():
        if not isinstance(value, str):
            continue
        candidate = norm(value)
        for county in COUNTY_NAMES:
            key = norm(county)
            if candidate == key or candidate.startswith(key):
                return county
    return None

def draw_county_boundaries(ax, features):
    groups = {}
    assigned = 0
    for feature in features:
        county = county_of(feature)
        geom = feature.get("geometry")
        if county and geom:
            groups.setdefault(county, []).append(shape(geom))
            assigned += 1
    if len(groups) < 20 or assigned < int(len(features) * 0.90):
        raise RuntimeError(f"無法可靠辨識縣市屬性：{len(groups)} 個縣市、{assigned}/{len(features)} 個鄉鎮；停止輸出以避免錯畫縣界")
    segments = []
    for geometries in groups.values():
        boundary = unary_union(geometries).boundary
        lines = list(boundary.geoms) if hasattr(boundary, "geoms") else [boundary]
        for line in lines:
            if hasattr(line, "coords"):
                segments.append(list(line.coords))
    if segments:
        ax.add_collection(LineCollection(segments, colors="#172b43", linewidths=1.55, zorder=5, capstyle="round", joinstyle="round"))


def draw_map(label, records, features, path, sent, expires, description):
    fig = plt.figure(figsize=(10.8, 13.5), dpi=100, facecolor="#eaf3fa")
    fig.text(.5,.965,label,ha="center",va="top",fontsize=28,fontweight="bold",color="#17324f")
    fig.text(.5,.925,"鄉鎮市區燈號圖",ha="center",fontsize=17,fontweight="bold",color="#36536d")
    fig.text(.5,.895,f"發布：{sent or '依官方資料'}   |   有效至：{expires or '依官方資料'}",ha="center",fontsize=11,color="#36536d")
    ax=fig.add_axes([.035,.13,.62,.72]); ax.set_facecolor("#eaf3fa")
    color_by_id={}
    level_by_color={}
    for r in records:
        for item in r["items"]:
            fid=id(item["feature"])
            color_by_id[fid]=item["color"]
            level_by_color.setdefault(item["color"],set()).add(item["level"] or "警戒區")
    patches=[]; facecolors=[]
    for f in features:
        col=color_by_id.get(id(f),"#dfe8ee")
        for ring in polygons(f.get("geometry")):
            pts=[(p[0],p[1]) for p in ring]
            if len(pts)>2:
                patches.append(MplPolygon(pts,closed=True))
                facecolors.append(col)
    pc=PatchCollection(patches,facecolors=facecolors,edgecolors="#ffffff",linewidths=.35,antialiased=True)
    ax.add_collection(pc)
    # Draw county/city outlines as heavier dark lines over the fine township mesh.
    draw_county_boundaries(ax, features)
    ax.set_xlim(119.25,122.15); ax.set_ylim(21.75,25.55); ax.set_aspect("auto"); ax.axis("off")
    # Small locator insets preserve visibility of offshore island groups.
    for rect, xlim, ylim, title in [
        ([.05,.04,.18,.09],(118.0,118.55),(24.25,24.65),"金門縣"),
        ([.27,.04,.18,.09],(119.7,120.2),(25.75,26.35),"連江縣"),
        ([.49,.04,.18,.09],(119.25,119.8),(23.1,23.8),"澎湖縣"),
    ]:
        ia=fig.add_axes(rect); ia.set_facecolor("#d8eaf5")
        ip=[]; ic=[]
        for f in features:
            for ring in polygons(f.get("geometry")):
                pts=[(p[0],p[1]) for p in ring]
                if len(pts)>2:
                    cx=sum(p[0] for p in pts)/len(pts); cy=sum(p[1] for p in pts)/len(pts)
                    if xlim[0]<=cx<=xlim[1] and ylim[0]<=cy<=ylim[1]:
                        ip.append(MplPolygon(pts,closed=True)); ic.append(color_by_id.get(id(f),"#dfe8ee"))
        if ip: ia.add_collection(PatchCollection(ip,facecolors=ic,edgecolors="#fff",linewidths=.45))
        ia.set_xlim(*xlim); ia.set_ylim(*ylim); ia.set_title(title,fontsize=8); ia.set_xticks([]);ia.set_yticks([])
        for sp in ia.spines.values(): sp.set_color("#9bb0c1")
    # Legend on right.
    lx=.69; ly=.79
    fig.text(lx,ly,"燈號圖例",fontsize=15,fontweight="bold",color="#17324f")
    y=ly-.045
    for color, levels in level_by_color.items():
        fig.patches.append(plt.Rectangle((lx,y-.012),.026,.022,transform=fig.transFigure,facecolor=color,edgecolor="#8294a3"))
        fig.text(lx+.038,y,", ".join(sorted(levels))[:44],fontsize=9,color="#263d52",va="center")
        y-=.043
    fig.text(lx,.47,"影響鄉鎮",fontsize=13,fontweight="bold",color="#17324f")
    town_names=list(dict.fromkeys(x["area"] for r in records for x in r["items"]))
    for i in range(0,min(len(town_names),38),2):
        fig.text(lx,.44-(i//2)*.019,"、".join(town_names[i:i+2]),fontsize=7.5,color="#344b60")
    fig.text(.69,.17,"資料來源：中央氣象署 CWA",fontsize=9,fontweight="bold",color="#17324f")
    fig.text(.69,.145,"行政區界線：內政部國土測繪中心",fontsize=7.5,color="#536b7f")
    fig.text(.5,.075,(description or "請依氣象署最新公告採取防範措施。")[:110],ha="center",va="center",fontsize=9,color="#344b60",wrap=True)
    fig.text(.5,.035,"自動製圖｜發布前請核對官方原始公告",ha="center",fontsize=8,color="#6b7f90")
    fig.savefig(path,dpi=100,facecolor=fig.get_facecolor())
    plt.close(fig)

def main():
    if not CACHE.exists(): raise SystemExit("找不到 CAP 快取檔")
    cache=json.loads(CACHE.read_text(encoding="utf-8"))
    req=urllib.request.Request(GEO_URL,headers={"User-Agent":"XuanWeather-WarningMap/1.0"})
    with urllib.request.urlopen(req,timeout=90) as r: geo=json.loads(r.read().decode("utf-8"))
    features=geo.get("features",[])
    if len(features)<350: raise SystemExit(f"鄉鎮圖資筆數異常：{len(features)}")
    grouped={}
    for key,xml_text in cache.get("feeds",{}).items():
        try:
            item=parse_feed(key,xml_text,features)
            if item and item["items"]:
                grouped.setdefault(item["slug"],[]).append(item)
        except Exception as exc:
            print(f"略過無法解析的 CAP {key}: {exc}")
    OUT.mkdir(parents=True,exist_ok=True)
    generated=[]
    for slug,items in grouped.items():
        label=items[0]["label"]
        all_items=[x for r in items for x in r["items"]]
        # One image per warning family; combine all current products of that family.
        path=OUT/f"{slug}.png"
        sent=max((r["sent"] for r in items),default="")
        expires=max((r["expires"] for r in items),default="")
        desc="；".join(dict.fromkeys(r["description"] for r in items if r["description"]))
        draw_map(label,items,features,path,sent,expires,desc)
        generated.append({"type":slug,"title":label,"file":path.name,"townCount":len({x["area"] for x in all_items}),"sent":sent,"expires":expires})
    # Remove stale images so an expired warning is not accidentally shared as current.
    for p in OUT.glob("*.png"):
        if p.name not in {x["file"] for x in generated}: p.unlink()
    status={"updatedAt":datetime.now().astimezone().isoformat(timespec="seconds"),"source":"CWA official CAP cache","boundarySource":"NLSC township boundaries via geo.maderaojen.me","townshipFeatureCount":len(features),"activeWarnings":generated,"note":"Only CAP areaDesc values that exactly match township names are filled. Unmatched county-level descriptions are not expanded to all townships."}
    (OUT/"latest.json").write_text(json.dumps(status,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"完成：{len(generated)} 張特報地圖；鄉鎮界線 {len(features)} 筆")

if __name__=="__main__": main()
