#!/usr/bin/env python3
"""Build the branded Taiwan Weather Alert PowerPoint with the latest official GIS map."""
import json
from datetime import datetime
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / "warning-images" / "low-temperature.png"
STATUS = ROOT / "warning-images" / "latest.json"
OUT = ROOT / "warning-pptx"
OUT.mkdir(exist_ok=True)
PPTX = OUT / "taiwan-low-temperature-warning.pptx"

if not MAP.exists():
    if PPTX.exists():
        PPTX.unlink()
    print("No active low-temperature warning map; removed stale PowerPoint if present.")
    raise SystemExit(0)

meta = json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.exists() else {}
info = next((x for x in meta.get("activeWarnings", []) if x.get("type") == "low-temperature"), {})
title = info.get("title", "低溫特報")
sent = info.get("sent", "") or "依氣象署最新資料"
expires = info.get("expires", "") or "依氣象署最新資料"
count = int(info.get("townCount", 0) or 0)

def fmt_time(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return value

prs = Presentation()
prs.slide_width = Inches(8)
prs.slide_height = Inches(10)
slide = prs.slides.add_slide(prs.slide_layouts[6])

NAVY = RGBColor(255, 255, 255)
NAVY2 = RGBColor(255, 255, 255)
CYAN = RGBColor(190, 211, 228)
ICE = RGBColor(20, 48, 75)
WHITE = RGBColor(20, 48, 75)
MUTED = RGBColor(105, 122, 137)
ORANGE = RGBColor(245, 132, 27)
YELLOW = RGBColor(255, 224, 0)
RED = RGBColor(224, 54, 50)
PURPLE = RGBColor(151, 66, 184)
DARK = RGBColor(242, 246, 250)

slide.background.fill.solid()
slide.background.fill.fore_color.rgb = WHITE

def shape(x, y, w, h, fill, line=None, rounded=False, radius=0.12):
    sh = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
        Inches(x), Inches(y), Inches(w), Inches(h)
    )
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill
    sh.line.color.rgb = line or fill
    if rounded:
        sh.adjustments[0] = radius
    return sh

def text(x, y, w, h, value, size, color=WHITE, bold=False, align=PP_ALIGN.LEFT):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.margin_left = Inches(.035)
    tf.margin_right = Inches(.035)
    tf.margin_top = Inches(.01)
    tf.margin_bottom = Inches(.01)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = str(value)
    run.font.name = "Noto Sans CJK TC"
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return tb

# Header / brand strip
shape(0, 0, 8, .64, WHITE, CYAN)
text(.30, .10, 4.4, .30, "◉  台灣天氣特報", 16, ICE, True)
text(.32, .39, 4.3, .16, "TAIWAN WEATHER ALERT", 7.5, MUTED, True)
text(5.0, .17, 2.7, .24, "中央氣象署｜特報資訊", 10, ICE, True, PP_ALIGN.RIGHT)
shape(.22, .68, 7.56, .018, CYAN)

# Main title block
text(.34, .80, 4.4, .78, "❄ 低溫特報", 31, ICE, True)
text(4.45, .91, 3.2, .55, "大陸冷氣團影響\n各地氣溫偏低，請注意保暖", 11, WHITE, True)
shape(.35, 1.62, 3.18, .38, DARK, CYAN, True)
text(.48, 1.66, 2.95, .27, "發布時間  " + fmt_time(sent), 9, ICE, True)
shape(3.68, 1.62, 4.0, .38, DARK, CYAN, True)
text(3.82, 1.66, 3.72, .27, "有效時間  " + fmt_time(sent) + " ～ " + fmt_time(expires), 8.5, ICE, True)

# Large map, no redundant outer card/frame. The map PNG carries the official township fills.
text(.35, 2.12, 4.75, .30, "台灣本島及離島｜鄉鎮警戒分布", 12, ICE, True)
with Image.open(MAP) as im:
    iw, ih = im.size
ratio = min(4.72 / iw, 6.92 / ih)
pw, ph = iw * ratio, ih * ratio
slide.shapes.add_picture(
    str(MAP),
    Inches(.25 + (4.72 - pw) / 2),
    Inches(2.45 + (6.92 - ph) / 2),
    width=Inches(pw), height=Inches(ph)
)

# Right-hand information cards
shape(5.10, 2.12, 2.55, 2.15, WHITE, CYAN, True)
text(5.30, 2.27, 2.15, .30, "特報燈號說明", 13, WHITE, True)
shape(5.30, 2.72, .32, .30, ORANGE, WHITE, True)
text(5.76, 2.68, 1.60, .40, "低溫警戒\n依官方公告", 9.5, WHITE, True)
shape(5.30, 3.32, .32, .30, YELLOW, WHITE, True)
text(5.76, 3.28, 1.60, .40, "低溫提醒\n依官方公告", 9.5, WHITE, True)
text(5.30, 3.84, 2.05, .22, "實際等級以氣象署公告為準", 7, MUTED)

shape(5.10, 4.48, 2.55, 1.42, WHITE, CYAN, True)
text(5.30, 4.62, 2.15, .28, "警戒範圍統計", 12, WHITE, True)
text(5.30, 4.98, 1.15, .60, str(count), 29, ICE, True)
text(6.34, 5.08, 1.12, .38, "個鄉鎮\n市區", 9, WHITE, True)

shape(5.10, 6.10, 2.55, 1.82, WHITE, CYAN, True)
text(5.30, 6.25, 2.12, .30, "低溫注意事項", 12, WHITE, True)
text(5.30, 6.65, 2.12, 1.08,
     "• 外出請加強保暖\n• 留意長者及幼童\n• 使用燃氣熱水器請保持通風",
     9, ICE)

# Footer and data provenance
shape(.30, 9.45, 7.40, .018, CYAN)
text(.35, 9.55, 7.25, .20,
     "資料來源：中央氣象署 CWA｜行政區底圖：內政部國土測繪中心",
     7.5, MUTED, False, PP_ALIGN.CENTER)
text(.35, 9.78, 7.25, .16,
     "自動更新製圖｜警戒範圍以最新官方公告為準",
     7, CYAN, False, PP_ALIGN.CENTER)

prs.save(PPTX)
print(f"Created branded PowerPoint: {PPTX}; township count={count}; sent={sent}; expires={expires}")
