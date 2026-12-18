# 台股儀表板：自動更新程式

這個專案每個交易日會**自己**去抓台股資料、算好數字、存成 CSV，並顯示在一個網頁看板上。
不需要開電腦，也不會用到 Claude 的 token。

## 它怎麼運作（白話版）

1. **鬧鐘**：GitHub 有一個免費的「自動執行」功能叫 GitHub Actions。
   我們設定了兩個鬧鐘：週一到週五 **08:23（盤前）** 和 **15:37（盤後）**（台北時間）。
   GitHub 的排程偶爾會晚 5～20 分鐘才開始，這是正常的。
2. **抓資料**：鬧鐘響了，GitHub 的電腦會執行 `scripts/fetch_data.py`，直接向下面這些網站的資料介面要數字：

   | 來源 | 拿什麼 |
   |---|---|
   | 證交所 | 加權指數開高低收、成交金額、三大法人買賣超、上市個股當日行情 |
   | 櫃買中心 | 上櫃個股當日行情 |
   | FinMind（轉載期交所／證交所） | 外資台指期未平倉、台指期夜盤、個股歷史日線、匯率備援、美股備援 |
   | 鉅亨網 | 台指期即時價（含夜盤）、美股與費半、美元兌台幣、當沖模擬用 1 分 K |

   Yahoo 的資料介面會擋 GitHub 的電腦，所以沒有使用。
3. **存檔**：算好的資料存到 `docs/data/` 資料夾（跟原本儀表板同樣格式的 CSV）。
4. **看板**：`docs/index.html` 是看板網頁，打開就會讀最新的 CSV。

假日不用特別處理：休市那天證交所沒有新資料，數字就維持上一個交易日。

## 哪些會自動更新、哪些不會

| 檔案 | 內容 | 自動？ |
|---|---|---|
| `taiex.csv` | 加權指數近 6 個月收盤 | ✅ |
| `market.csv` | 今日大盤、法人、期貨、美股、匯率、夜盤 | ✅ |
| `fut_oi.csv` | 外資台指期淨部位走勢 | ✅ |
| `stocks.csv` | 18 檔重點個股／ETF（清單照檔案裡的代號） | ✅ |
| `daytrade.csv` | 當沖候選股：當日成交金額前 22 檔 | ✅ |
| `intraday_1m.csv` | 振幅最大 3 檔的 1 分 K（盤後才更新） | ✅ |
| `signals.csv` | 加碼／停損訊號（照固定規則判斷） | ✅ |
| `recs.csv` | 推薦清單 | ✋ 人工判斷，程式不改 |
| `events.csv` | 近期重要事件 | ✋ 人工整理，程式不改 |

想追蹤別的股票：直接編輯 `docs/data/stocks.csv`，新增一列（代號、名稱、族群，其他欄位留空），下次更新就會補上數字。

## 常見操作

- **想立刻更新一次**：到 GitHub 的 **Actions** 分頁 → 左邊點「更新台股儀表板資料」→ 右邊按 **Run workflow**。
- **看這次有沒有抓失敗**：看板最上方會顯示黃色提示；或打開 `docs/data/status.json`。某個來源失敗時，那部分會沿用上一次的數字，其他照常更新。
- **（選用）FinMind 金鑰**：免費註冊 FinMind 後，可把金鑰存到 GitHub 的 Settings → Secrets → Actions，名稱 `FINMIND_TOKEN`，額度會比較寬鬆。沒有也能跑。

## 免責

本專案資料僅供學習參考，不構成投資建議。

## 盤中預測（每天自動）

`.github/workflows/predict-live.yml` 每個交易日 08:40 啟動，09:00 開盤後對「今日 5 檔」（`docs/data/picks.json`）預測 60 秒後的價格，跑到 13:30 收盤。

- **資料**：富果行情 API，每 6 秒輪一次 5 檔報價（約每分鐘 50 次，低於 60 次上限）。不占即時推送連線，盤中照樣能開即時 K 線頁。
- **怎麼改良**：7 個訊號（動能、回歸 VWAP、均線趨勢、盤口、微價格、成交流、五檔深度）用回歸學權重，懲罰強度和「訊號折扣」都依樣本外誤差自動挑；訊號失靈時退回「價格不變」。價格換算成跳動單位，所以 5 檔和每天共用同一個模型，學習結果存在 `docs/data/predict/state.json`，隔天接著學。
- **結果**：盤中每 5 分鐘更新 `docs/data/predict/latest.json`（收盤後才存回 GitHub）；收盤總結在 `docs/data/predict/<日期>.json`。
- **需要的設定**：GitHub 的 Settings → Secrets and variables → Actions 新增 `FUGLE_API_KEY`（富果金鑰）。
- **手動測試**：Actions → 「盤中預測今日 5 檔」→ Run workflow，`force_minutes` 填 3，就會立刻跑 3 分鐘。

## Kronos AI K 線預測

- `scripts/kronos_forecast.py`＋`.github/workflows/kronos.yml`：每個交易日開盤前用開源模型 [Kronos](https://github.com/shiyu-coder/Kronos)（MIT）預測今日 5 檔與 0050 未來 5 個交易日；盤中 09:30～12:30 每 30 分鐘預測接下來 6 根 5 分 K，並自動對答案（`docs/data/kronos/score.json`）。
- 結果顯示在研究報告 ⑨ 與預測成績單。
- 台股微調：用 Colab 免費 GPU 執行 `notebooks/kronos_finetune_tw.ipynb`，練好的模型上傳到 Hugging Face 後，在 `docs/data/kronos/config.json` 加一個模型即可並列比較。

## 固定五檔預測與準確率（每天自動）

`.github/workflows/track.yml` 對 `docs/data/track/baskets.json` 裡固定的股票組（第一組：12/18 推薦的短期五檔）每天預測「隔天」與「5 個交易日後」的漲跌幅，收盤後自動對答案。網頁：`docs/track.html`。

- **時間**：台北 15:50 對答案＋預測下一個交易日；08:15 加入前一晚費城半導體再更新一次；09:00 開盤後鎖定不改。
- **方法**：技術面脊迴歸（8 個數字、5 檔共用、每天重新訓練）＋ Yahoo 新聞標題偏多偏空的小幅調整＋月營收的小幅調整（只用在 5 日）。成績單分開記「只用技術」和「加上新聞財報」，看得出新聞財報有沒有幫助。
- **紀錄**：`docs/data/track/log.json`／`log.csv`，每筆都留預測當時的數字，永久保留。
- **加一組新的**：在 `baskets.json` 的 `baskets` 加一筆（id 不要重複）。
