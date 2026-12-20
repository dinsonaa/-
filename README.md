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

休市日：`scripts/tw_calendar.py` 讀 `docs/data/holidays.json`（證交所「市場開休市日期」），
排程接力、資料更新、盤中預測、Kronos 在休市日都不跑；「隔天」「5 個交易日後」也會跳過休市日。
某一年證交所還沒公布時，那一年只把週末當休市。

想加自己的重要事件：編輯 `docs/data/events_manual.csv`（欄位 date,event,why；日期寫 2027-01-15 這種格式），下次更新就會合併進去。

## 哪些會自動更新、哪些不會

| 檔案 | 內容 | 自動？ |
|---|---|---|
| `taiex.csv` | 加權指數近 6 個月收盤 | ✅ |
| `market.csv` | 今日大盤、法人、期貨、美股、匯率、夜盤 | ✅ |
| `fut_oi.csv` | 外資台指期淨部位走勢 | ✅ |
| `stocks.csv` | 18 檔重點個股／ETF（清單照檔案裡的代號） | ✅ |
| `daytrade.csv` | 當沖候選股：當日成交金額前 22 檔 | ✅ |
| `intraday_1m.csv` | 振幅最大 3 檔的 1 分 K（盤後才更新） | ✅ |
| `signals.csv` | 加碼／停損訊號（照固定規則判斷） | ✅（停損線、外資淨空單門檻在 `signals_config.json`，直接改數字就好） |
| `recs.csv` | 推薦清單 | ✋ 人工判斷，程式不改（`recs_meta.json` 會自動記下最後修改日期，看板顯示「幾月幾日整理」，超過 7 天標黃色提醒） |
| `events.csv` | 近期重要事件（早報、晚報會讀） | ✅ 自動整理：經濟行事曆＋台指期結算日＋休市日＋你手寫在 `events_manual.csv` 的；過去的自動拿掉 |
| `holidays.json` | 證交所公布的休市日（今年＋明年） | ✅ 每天抓一次，抓不到沿用舊的 |

想追蹤別的股票：直接編輯 `docs/data/stocks.csv`，新增一列（代號、名稱、族群，其他欄位留空），下次更新就會補上數字。

## 排程接力（讓更新準時）

GitHub 的 cron 對這個 repo 很不準：12/17、12/18 盤前資料 10 點多才更新、盤後拖到晚上 8～10 點，早報 08:47、晚報 19:47 前都沒更新到。
所以加了 `.github/workflows/keeper.yml`（「排程接力」）：一直有一班在 GitHub 上待命，到時間就叫醒下面的工作，快到 6 小時上限前叫醒下一班自己。

| 台北時間（平日） | 叫醒 |
|---|---|
| 07:40、08:10 | 更新資料（自己等到 08:23 盤前更新、08:40 試撮檢查表） |
| 08:14 | 固定五檔預測（加進前一晚美股） |
| 08:44、08:45 | 盤中預測、Kronos |
| 15:20 | 更新資料（自己等到 15:37；證交所還沒出收盤或三大法人就每 10 分鐘重試到 17:30） |
| 15:52、17:35 | 固定五檔對答案 |
| 18:50 | 更新資料（晚報前最後檢查，做過就直接結束） |

- 被叫醒的工作本來就會判斷「今天做過沒」，重複叫醒不會重複更新。原本的 cron 都保留當備援。
- 公開 repo 的 Actions 不收費；待命時只是在等，不抓資料。
- 要停掉：Actions → 「排程接力」→ 右上角 … → **Disable workflow**。時間表在 `scripts/keeper.py`。
- 看板最上方會在「資料停在舊交易日」時顯示黃色提醒。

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

## 自動測試

`tests/` 裡的測試在每次推分支、開 PR 時由「自動測試」workflow 執行（`.github/workflows/tests.yml`）：
升降單位（Python 各處和即時 K 線頁一致）、漲跌停價、證交所資料解析、早晚報要讀的檔案欄位，再加上每個網頁 JavaScript 的語法檢查。
自己跑：`python -m unittest discover -s tests -v`。升降單位和漲跌停價共用 `scripts/tw_rules.py`。
