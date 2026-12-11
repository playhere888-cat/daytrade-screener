# 台股當沖候選（上市＋上櫃）

收盤後存快照 → 早上用快照篩選 → 候選網頁（GitHub Pages）＋ Discord 推播。只用證交所／櫃買中心公開資料，Python 標準函式庫，免安裝套件。

## 流程
| 排程 | 指令 | 做什麼 |
|---|---|---|
| 平日 18:30 | `snapshot` ＋ `extra` ＋ `screen --next --no-notify` | 存當天全市場收盤＋三大法人到 `data/snapshots/`，接著更新附加資料、處置／注意、總覽與網站。上市收盤先用 OpenAPI，日期還是前一天就改用 MI_INDEX。最後**先選好下一個交易日的候選**（網站可看，不推播） |
| 平日 21:40 | `snapshot` ＋ `extra` ＋ `screen --next --no-notify` | 18:30 快照沒成功就重試（已存在會略過），並補抓晚間才公布的資料（融資餘額、個股法人排行等）；明天候選再選一次 |
| 週二～六 06:05 | `snapshot` ＋ `extra` ＋ `screen --next --skip-if-done` | 台指期夜盤 05:00 收盤後，全部再更新一次（夜盤走勢、總覽、網站；快照已存在會略過），並重選今天的候選、推播（候選日不是今天就只更新網站） |
| 平日 07:35 | `python run.py screen --skip-if-done` | 備援：今天的候選還沒推播成功才跑（`data/notified.json` 記錄已推播日期）。讀最近快照 → 抓處置／注意名單 → 篩選 → 寫 `docs/picks.json` → 推播 |
| 平日 08:05 | `python run.py live` | 先等 07:35 的今日候選推上來（最多 80 分鐘；GitHub 排程常延遲，所以提早排程、程式自己等到 08:55），若手動已跑過當天選股，延遲的排程不會重複推播，再盤中即時監控候選（09:00 開盤後才判斷，試撮價不觸發）：接近進場／進場／停損／目標、漲跌幅跨階、大額成交、委買賣大單，以及做多候選的盤中策略（開盤量能、ORB 開盤區間突破、均價線回測不破、N字突破；09:05 前不發、接近漲停註明不追）→ Discord；設定在 `config.json → live` |
| 手動 | Actions → `extra` / `evening` | 只重抓附加資料並更新網站／收盤快照＋更新網站 |
| 手動 | Actions → Tools → `diagnose` | 逐一探測每個資料來源、列出實際欄位、搜尋 swagger |
| 手動 | Actions → Tools → `backfill` | 回補歷史快照（第一次上線必做），並補最近 20 個交易日缺的三大法人 |

## 上線步驟
1. 建 repo，放入全部檔案（含 `.github/`）。
2. Discord 建一個收通知的頻道：頻道設定 → 整合 → Webhook → 新增 Webhook，複製網址；再到 repo Settings → Secrets → Actions 新增 `DISCORD_WEBHOOK_URL`（值就是該網址）。
3. Settings → Pages：`main` 分支、`/docs`。
4. Actions → **Tools → diagnose**：看 `docs/debug-diagnose.html`，把紅燈／黃燈一個個處理掉（見下表）。
5. Actions → **Tools → backfill**（days=10）。
6. Actions → **Morning screen** 手動跑一次。

## 除錯（找問題點）
每次執行都會產生 `docs/debug-<指令>.html`（Pages 上直接開）與 Actions 的 Artifact（`debug/raw` 內是每個網址的**原始回應**）。報告每一步有 ✅／⚠️／❌、耗時、網址、實際欄位、欄位對應、錯誤與修法提示，最後是「篩選漏斗」。

| 症狀 | 看哪裡 | 怎麼修 |
|---|---|---|
| 找不到欄位 | 該步驟的「實際欄位」「欄位對應」 | 把實際欄位名加進 `config.json → field_aliases`，不用改程式 |
| 拿到 HTML／404 | 步驟的 url 與 `debug/raw` | 端點改版：跑 diagnose 的 swagger 搜尋，改 `config.json → endpoints`（每項可放多個備援網址） |
| HTTP 403／429／逾時 | 步驟警告 | 調高 `request_delay`；仍失敗代表雲端 IP 被擋，改自架 runner／本機排程 |
| 沒有候選 | 報告「篩選漏斗」看卡在哪一關 | `python run.py explain 2330` 逐條列出數值與門檻 |
| 處置名單取不到 | `twse_punish`／`tpex_disposal` | 這兩份是必要名單，缺了會拒絕出候選（`required_exclusions`） |
| Discord 沒收到 | `discord` 步驟 | 404=webhook 已被刪除或網址錯；401/403=webhook 無效；429=送太頻繁。先確認 Secrets 有 `DISCORD_WEBHOOK_URL` |
| 資料日期 ≠ 最近交易日 | `*_quotes` 步驟 | 來源還沒更新；調整排程時間 |
| 歷史快照不足 | `check_history` | 跑 backfill |

本機：`DEBUG=1 python run.py diagnose`（詳細 log）、`python -m unittest discover -s tests`（離線測試，不連網）。

## 條件查詢的資料
網站（`index.html`）的「＋ 新增條件（依分類）」分成：價格、成交量、漲跌幅、技術指標（均線／MACD／KD／RSI／布林／乖離）、基本資料（股本／當沖）、千張大戶（集保股權分散）、籌碼面（法人／資券）、基本面（本益比／淨值比／殖利率／月營收／EPS）、當沖試算。
K 線類由快照在瀏覽器計算；其餘由 `screen` 每天早上抓進 `data/extra.json`（來源在 `config.json → endpoints`：`*_valuation`、`*_margin`、`*_daytrade`、`*_revenue`、`*_eps`、`tdcc`）。某個來源失敗只會讓那類條件沒資料（沒資料的股票不會被條件選中），不影響候選與推播。
- 千張大戶＝集保分級 15（1,000 張以上）占集保庫存比例；週增減需要累積兩週（`data/tdcc.json` 保留 8 週）。
- 外資／投信近 5 日與連買天數需要連續幾天含法人資料的快照（回補的快照沒有法人），會逐日補齊。
- 沒有主力（券商分點）資料：官方沒有提供全市場公開下載。

## 處置／注意
網站（`index.html`）的「處置／注意」分頁：處置中（幾分盤、處置期、剩幾天、第幾次）、再注意就處置（證交所／櫃買公布的「注意累計次數可能達處置標準」名單）、最新注意（連續／近 10／近 30 日注意次數）、近期出關。由 `screen` 每天早上產生 `data/disposal.json`（`dt/disposal.py`）。
- 排除名單：處置名單只排除「處置期間涵蓋今天」的股票，已出關的不再排除；注意股用「最近交易日」的公告（早上還沒有今天的公告）。
- 候選若在「再注意就處置」名單，會加上「可能進處置」標籤：今天仍可交易，但明天起可能分盤撮合，不宜留倉。
- 注意次數只算最近一次處置結束後的公告；不是每一款注意都納入處置計算，所以「會不會進處置」只採用官方名單。

## 候選規則（做多）

成交金額 ≥ 2 億、量 ≥ 前 5 日均量 2 倍、5 日平均振幅 ≥ 3%、收漲 ≥ 2% 且收在高檔、非處置／注意、**可現股當沖**（`data/extra.json` 的 `dt`）、昨日未跌停、**進場價離隔天漲停 ≥ 2%**。
價位：進場＝昨高上方一檔；停損＝進場 − 0.7 × 前 5 日平均振幅；目標＝進場 + 0.7 × 前 5 日平均振幅（不超過漲停）（`config.json` 的 `price.stop_amp`／`target_amp`）。
**開盤濾網**：開盤價在昨收的平盤～+3% 之間才做（`long.open_gap`），候選附 `openMin`／`openMax`；盤中監控開盤不符會通知「今天不做」、不再發進場提醒。
以上依約 125 個交易日回測調整（舊規則：停損＝昨低、目標＝前波高，回測折衷約 −0.65%／筆；新規則約 −0.03%／筆）。
排序加分：族群帶頭、**月營收年增 ≥ 20%**（權重在 `long.w_sector`／`w_rev`）。外資／投信買超只標示、不加分（`long.w_inst` = 0：補齊 130 天法人後回測，加分反而較差）。每檔附「單筆上限」＝近 5 日均成交值的 1%～2%。screen 會先更新附加資料再選股。

## 做空

做空候選已停用（`dt/screen.py` 的 `SHORT_DEFAULT["enabled"] = False`；要恢復可在 config 加 `"short": {"enabled": true}`），網頁與 Discord 不再顯示做空候選，盤中做空訊號也不會發出（沒有做空標的）。

## 法人回補
`python run.py backfill-inst --days 130`（workflow 手動選 backfill-inst）：上市 T86、上櫃櫃買 www 版依日期補快照缺的外資／投信。

## 盤後檢討
- 每天的候選另存到 `data/picks/日期.json`；當天收盤快照（18:30）產生後，網頁建置會拿候選對照當日開高低收模擬盈虧，存 `data/reviews/日期.json`，網頁讀 `docs/data/review.json`（候選頁下方「盤後檢討」）。
- 模擬：開盤不在候選的開盤區間＝不做；開盤已 ≥ 進場價＝跳空不追；盤中碰到進場價才進場。盤中先後用日 K 推估（開盤靠近低點視為先低後高，反之先高後低），先碰停損停損、先碰目標停利，否則收盤出場。
- `python run.py backtest [--days N]`：用歷史快照逐日選股、隔天模擬，比較參數用（結果偏樂觀）。
- 成本：手續費 0.1425%×0.6 折（買賣各一次，最低 20 元）＋當沖證交稅 0.15%，每檔 1 張；可在 config.json 加 `"review": {"fee_discount": 0.28}` 等調整。

## 總覽

網站下方「總覽」分頁（`#ov`），每次 screen / extra 會更新 `data/overview.json`（`dt/overview.py`）：
- 加權／櫃買指數與成交值（近 4 個月，算月線、近期高點、成交值是平常幾倍）
- 上市／上櫃三大法人買賣金額（近 5 日）、融資融券（上市近 20 日走勢 `mgHist`）
- 台指期近月 1 分 K（期交所行情 API）、台指期三大法人未平倉近 30 日（期交所 CSV）、選擇權 Put/Call 比（期交所 OpenAPI）
- 除權息預告（證交所／櫃買 OpenAPI，排除 ETF）

漲跌家數、盤後排行、族群資金流向由快照計算；個股頁上方的一句話與圖示標籤由網頁用指標組成；法人連續買賣超、大戶週變化用條件查詢的同一份資料。千張大戶要累積兩週集保資料後才會顯示增減。

## 已知限制
- **全額交割名單**：上市走證交所 TWT85U（`rwd/zh/fullDelivery/TWT85U`）、上櫃走櫃買 `tpex_cmode`（變更交易＝Ｙ），兩邊聯集後排除；只有一邊抓不到時候選會標示該市場「請人工確認」。
- 進場價 = 昨高上方一檔，**沒有用今日試撮價**。
- 平日國定假日無法自動辨識，請把日期加進 `config.json → skip_dates`。
- 欄位與端點是依公開資料寫的，**尚未在實際網路上驗證**；第一次請先跑 diagnose。
- 僅依固定規則計算，不是投資建議。
