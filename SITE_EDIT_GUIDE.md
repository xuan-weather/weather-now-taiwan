# Xuan Weather 網站修改指南

本次重新設計將「畫面樣式」獨立到 CSS，讓日後調整外觀時不必在龐大的 HTML / JavaScript 中搜尋。

## 先記住這兩個檔案

| 要修改的內容 | 檔案 |
|---|---|
| 顏色、字體、卡片大小、間距、版面、手機版排版 | `assets/css/xuan-weather-redesign.css` |
| 頁面文字、卡片內容、導覽分類、各區塊 HTML | `index.html` |
| 天氣 API、資料同步、圖表資料更新、按鈕互動 | `index.html` 內的 JavaScript |
| 全台地圖、測站圓點、圖層、測站彈窗 | `index.html` 中地圖專屬區塊與地圖 JavaScript |

## 頁面位置

`index.html` 已加入 PAGE 註解，可直接搜尋：

1. `PAGE 01` — 首頁：所在地即時天氣、今日概況、逐時與七日預報
2. `PAGE 02` — 全台觀測總覽：測站統計、即時極值、區域平均
3. `PAGE 03` — 天氣預報：逐時、趨勢、一週、日出日落
4. `PAGE 04` — 全台觀測地圖：Leaflet、測站資料與互動
5. `PAGE 05` — 空氣品質：AQI、PM2.5、PM10 與趨勢
6. `PAGE 06` — 環境監測：紫外線、氣壓、能見度與露點

## CSS 修改位置

打開 `assets/css/xuan-weather-redesign.css`，依照檔案內的區塊標題修改：

- `品牌色與全站基礎`：最上方的 `:root`
- `SIDEBAR`：左側導覽列
- `TOPBAR`：頂部標題、定位、更新、深淺模式按鈕
- `HOME DASHBOARD`：首頁天氣主卡、今日概況、逐時與七日預報
- `COMMON MODULE PAGES`：總覽、預報、空品、環境頁面
- `MAP SHELL`：只調整地圖外框；不要在這裡改地圖資料邏輯
- `LIGHT MODE`：淺色模式
- `RESPONSIVE`：手機與平板版面

## 安全修改原則

- 只要改外觀，優先修改 `assets/css/xuan-weather-redesign.css`，不要動 API 或資料處理程式。
- 新增頁面內容時，保留既有 JavaScript 使用的元素 ID，例如 `current-temp`、`forecast-hourly`、`weather-map`。
- 不要任意更改地圖容器 `weather-map`、地圖初始化、測站載入、圖層與彈窗函式。
- 調整完先確認手機版、深淺模式與資料更新，再推送部署。

## 本次新版入口

- 首頁快速入口以 `data-page` 連接既有頁面。
- 全站新版樣式由 `index.html` 載入 `assets/css/xuan-weather-redesign.css`。
- 地圖資料流程與各頁資料更新仍由原本 JavaScript 控制。
