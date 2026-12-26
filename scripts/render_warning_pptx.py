#!/usr/bin/env python3
"""Build an editable PowerPoint cold-weather warning poster and embed the latest generated GIS map."""
import json
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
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
warnings = meta.get("activeWarnings", [])
info = next((x for x in warnings if x.get("type") == "low-temperature"), {})
title = info.get("title", "低溫特報")
sent = info.get("sent", "") or "依氣象署最新資料"
expires = info.get("expires", "") or "依氣象署最新資料"
count = info.get("townCount", 0)

prs = Presentation()
prs.slide_width = Inches(8)
prs.slide_height = Inches(10)
slide = prs.slides.add_slide(prs.slide_layouts[6])
NAVY=RGBColor(20,48,75); PALE=RGBColor(239,245,249); MID=RGBColor(205,218,229)
TEXT=RGBColor(48,66,83); MUTED=RGBColor(105,122,137); WHITE=RGBColor(255,255,255)
YELLOW=RGBColor(255,224,56); ORANGE=RGBColor(245,133,35); RED=RGBColor(220,54,49); PURPLE=RGBColor(143,55,166)

slide.background.fill.solid(); slide.background.fill.fore_color.rgb=PALE

def rect(x,y,w,h,fill,line=None,rounded=False):
    sh=slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
                              Inches(x), Inches(y), Inches(w), Inches(h))
    sh.fill.solid(); sh.fill.fore_color.rgb=fill
    sh.line.color.rgb=line or fill
    if rounded:
        sh.adjustments[0]=0.08
    return sh

def txt(x,y,w,h,value,size,color=NAVY,bold=False,align=PP_ALIGN.LEFT):
    tb=slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf=tb.text_frame; tf.clear(); tf.word_wrap=True
    tf.margin_left=Inches(.03); tf.margin_right=Inches(.03)
    tf.margin_top=Inches(.01); tf.margin_bottom=Inches(.01)
    p=tf.paragraphs[0]; p.alignment=align
    run=p.add_run(); run.text=str(value)
    run.font.name="Noto Sans CJK TC"; run.font.size=Pt(size)
    run.font.bold=bold; run.font.color.rgb=color
    return tb

rect(0,0,8,1.55,NAVY)
txt(.42,.20,7.1,.62,title,31,WHITE,True)
txt(.45,.86,7,.25,"TAIWAN COLD WEATHER ADVISORY",9,RGBColor(190,210,226),True)
txt(.45,1.20,7,.25,f"發布時間｜{sent}",9,RGBColor(222,232,240))

rect(.35,1.82,5.05,7.35,WHITE,MID,True)
txt(.58,2.02,4.55,.35,"台灣本島及離島｜鄉鎮警戒分布",14,NAVY,True)
rect(.62,2.48,4.5,5.85,PALE,RGBColor(194,208,220),True)
with Image.open(MAP) as im:
    iw,ih=im.size
ratio=min(4.40/iw,5.72/ih)
pw,ph=iw*ratio,ih*ratio
slide.shapes.add_picture(str(MAP), Inches(.67+(4.40-pw)/2), Inches(2.53+(5.72-ph)/2), width=Inches(pw), height=Inches(ph))
txt(.68,8.48,4.4,.35,"底圖：內政部國土測繪中心｜特報：中央氣象署",7.5,MUTED)

rect(5.58,1.82,2.07,7.35,WHITE,MID,True)
txt(5.80,2.05,1.65,.35,"警戒燈號",13,NAVY,True)
for label,color,y in [("寒流",PURPLE,2.62),("強烈大陸冷氣團",RED,3.24),("大陸冷氣團",ORANGE,3.86),("低溫提醒",YELLOW,4.48)]:
    rect(5.82,y,.38,.30,color,color,True)
    txt(6.27,y-.01,1.12,.42,label,8.4,TEXT,True)
rect(5.80,5.25,1.65,.02,MID)
txt(5.80,5.48,1.65,.3,"受影響鄉鎮",11,NAVY,True)
txt(5.80,5.88,1.65,.42,f"{count} 個",13,TEXT,True)
txt(5.80,6.32,1.65,.22,"依 CAP 範圍統計",8,MUTED)
rect(5.80,6.78,1.65,.02,MID)
txt(5.80,7.02,1.65,.30,"有效時間",10,NAVY,True)
txt(5.80,7.43,1.65,.7,expires,8.5,TEXT)
rect(5.80,8.30,1.65,.02,MID)
txt(5.80,8.53,1.65,.30,"資料來源",9,NAVY,True)
txt(5.80,8.89,1.65,.36,"中央氣象署\n內政部國土測繪中心",7.5,MUTED)
txt(.42,9.42,7.2,.28,"自動更新製圖｜正式警戒範圍以中央氣象署最新公告為準",8,MUTED)
prs.save(PPTX)
print(f"Created {PPTX}")
