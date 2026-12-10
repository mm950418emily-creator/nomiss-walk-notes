# 不踩空散步筆記（任意地區行前熱門探索助手）

行前 1–7 天使用的輕量探索工具：於對話框輸入任意地區，一次整理該區網友常去、具知名度的真實景點、在地小吃與逛街拍照去處；原區資料較少時自動擴大周邊搜尋並誠實標示，搭配來源連結與一鍵 Google Maps 即時確認營業狀態。

## 執行環境需求
- Python 3.10+（已於本機 Python 3.13.3 實測通過）
- 無需安裝第三方套件（純 Python 標準函式庫 + 原生 HTML/CSS/JS，`requirements.txt` 亦標明零外部依賴）
- 查詢即時公開資料需可連線至 `photon.komoot.io`、`geocoding-api.open-meteo.com`、`zh.wikipedia.org` 與 `nominatim.openstreetmap.org`（若離線將自動降級為內建示範資料）

## 本機啟動方式
於本資料夾執行：
```powershell
py server.py
```
接著於瀏覽器開啟：`http://127.0.0.1:8000`

## 免費雲端永久部署（Render）
已內建 `render.yaml`、`Procfile`、`requirements.txt`，且 `server.py` 支援自動讀取環境變數 `PORT` 與綁定 `0.0.0.0`：
1. 將本資料夾所有檔案上傳至 GitHub 新 Repository。
2. 至 [Render](https://render.com) 以 GitHub 登入後選擇 **New → Web Service**（或 **Blueprint**）並選取該 Repository，即可取得永久公開 `https://...onrender.com` 網址（免費方案閒置 15 分鐘會休眠，首次喚醒約需 30–50 秒）。

## 執行自動化測試
```powershell
py -m unittest discover -s tests -v
```
