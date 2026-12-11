"""資料來源：抓取 → 解析 → 正規化。每一步都寫進 debug.Run，失敗時說明「哪個網址、哪個欄位」。"""
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from .debug import StepError, TZ, die

UA = {"User-Agent": "Mozilla/5.0 (compatible; dt-screener/1.0)", "Accept": "application/json,text/plain,*/*"}
BLOCK_HINT = ("HTTP 403/429 或逾時：可能被擋雲端 IP 或請求太快 → 調高 config.request_delay；"
              "仍失敗就改用自架 runner 或本機排程。")
HTML_HINT = "回傳 HTML 而不是 JSON：多半是網址改版或被擋。執行 `python run.py diagnose` 重新探測端點。"
FIELD_HINT = ("欄位名稱對不上：執行 `python run.py diagnose` 看實際欄位，"
              "把對應名稱加進 config.json 的 field_aliases 即可，不用改程式。")
# 請求間隔以「主機」為單位：同一主機兩次請求至少隔 request_delay 秒，
# 不同主機（證交所／櫃買／集保）互不影響，切換主機不用白等。
_last_req = {}
_req_lock = threading.Lock()

INDUSTRY = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械",
    "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業",
    "12": "汽車工業", "14": "建材營造", "15": "航運業", "16": "觀光餐旅", "17": "金融保險",
    "18": "貿易百貨", "20": "其他", "21": "化學工業", "22": "生技醫療", "23": "油電燃氣",
    "24": "半導體", "25": "電腦及週邊", "26": "光電", "27": "通信網路", "28": "電子零組件",
    "29": "電子通路", "30": "資訊服務", "31": "其他電子", "32": "文化創意", "33": "農業科技",
    "35": "綠能環保", "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
}


# ---------- 基礎工具 ----------
def num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).replace(",", "").replace("+", "").strip()
    if s in ("", "--", "---", "-", "X", "N/A", "除權息", "除息", "除權"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def roc_date(s):
    """'115/12/07'、'115.12.07'、'1151207'、'20261207'、'2026/12/07' → '2026-12-07'；看不懂回 None。"""
    s = str(s).strip().replace("-", "/").replace(".", "/")
    for pat, roc in ((r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", True), (r"^(\d{4})/(\d{1,2})/(\d{1,2})$", False),
                     (r"^(\d{3})(\d{2})(\d{2})$", True), (r"^(\d{4})(\d{2})(\d{2})$", False)):
        m = re.match(pat, s)
        if m:
            y, mo, d = (int(g) for g in m.groups())
            if roc or y < 1911:
                y += 1911
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def resolve(st, keys, aliases, label=""):
    """依 aliases 順序找實際欄位名：完全相符 > token 規則 'A+B+!C' > 子字串。多個候選會記錄下來。"""
    low = {k.lower().strip(): k for k in keys}
    cands = []
    for a in aliases:
        if "+" in a or a.startswith("!"):
            toks = [t for t in a.split("+") if t]
            pos = [t.lower() for t in toks if not t.startswith("!")]
            neg = [t[1:].lower() for t in toks if t.startswith("!")]
            cands += [k for lk, k in low.items() if all(p in lk for p in pos) and not any(n in lk for n in neg)]
        elif a.lower() in low:
            cands.append(low[a.lower()])
    if not cands:
        for a in aliases:
            if "+" not in a and not a.startswith("!"):
                cands += [k for lk, k in low.items() if a.lower() in lk]
    cands = list(dict.fromkeys(cands))
    if st is not None and len(cands) > 1:
        st.info(f"欄位候選.{label}", cands)
    return cands[0] if cands else None


def extract_rows(obj, must=None):
    """各種回應格式 → list[dict]。支援：陣列、{fields,data}、{tables:[...]}、{fields9,data9}、{aaData}。"""
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if not isinstance(obj, dict):
        return []
    if isinstance(obj.get("fields"), list) and isinstance(obj.get("data"), list):
        f = [re.sub(r"\s+", "", str(x)) for x in obj["fields"]]
        return [dict(zip(f, r)) for r in obj["data"] if isinstance(r, list)]
    if isinstance(obj.get("tables"), list):
        best = []
        for t in obj["tables"]:
            rows = extract_rows(t)
            if must and rows and not any(must in k for k in rows[0]):
                continue
            if len(rows) > len(best):
                best = rows
        return best
    for fk, dk in (("fields9", "data9"), ("fields8", "data8")):  # 舊版 MI_INDEX
        if isinstance(obj.get(fk), list) and isinstance(obj.get(dk), list):
            return extract_rows({"fields": obj[fk], "data": obj[dk]})
    if isinstance(obj.get("aaData"), list):  # 舊版櫃買：沒有欄位名，用固定順序
        names = ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "均價", "成交股數", "成交金額", "成交筆數"]
        return [dict(zip(names, r)) for r in obj["aaData"] if isinstance(r, list)]
    return []


# ---------- HTTP ----------
def http_get(st, url, cfg):
    gap, last = cfg.get("request_delay", 2.0), None
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(cfg.get("retries", 2) + 1):
        with _req_lock:
            wait = gap - (time.time() - _last_req.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            _last_req[host] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=cfg.get("timeout", 30)) as r:
                body, ctype = r.read(), r.headers.get("Content-Type", "")
            st.run.save_raw(f"{st.name}", body)
            st.info("http", f"{len(body)}B {ctype}")
            return body
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.read()[:200]!r}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        st.warn(f"第{attempt + 1}次失敗 {url} → {last}", BLOCK_HINT)
        time.sleep(gap * (attempt + 1))
    raise StepError(f"請求失敗: {url} → {last}")


def get_json(st, url, cfg):
    text = http_get(st, url, cfg).decode("utf-8-sig", errors="replace")
    if text.lstrip().startswith("<"):
        st.hint(HTML_HINT)
        raise StepError(f"拿到 HTML 不是 JSON: {url} 開頭={text[:120]!r}")
    try:
        return json.loads(text)
    except ValueError as e:
        raise StepError(f"JSON 解析失敗: {url}: {e}; 開頭={text[:120]!r}")


def fetch_first(st, cfg, key, must=None, allow_empty=False, **fmt):
    """依序試 config.endpoints[key] 的網址（備援），回傳 (rows, url, obj)。"""
    urls = cfg["endpoints"].get(key) or []
    if not urls:
        die(st, f"config.endpoints.{key} 沒有設定網址", "到 config.json 補上網址（可用 `python run.py discover` 找）")
    errs = []
    for tmpl in urls:
        url = tmpl.format(**fmt)
        try:
            obj = get_json(st, url, cfg)
        except StepError as e:
            errs.append(str(e))
            st.warn(str(e))
            continue
        rows = extract_rows(obj, must)
        if rows:
            st.info("url", url)
            return rows, url, obj
        stat = obj.get("stat") if isinstance(obj, dict) else ("空陣列" if obj == [] else type(obj).__name__)
        if allow_empty and (obj == [] or (isinstance(obj, dict) and obj.get("stat") == "OK")):
            st.info("url", url)
            st.info("備註", f"回傳 0 筆（stat={stat}），視為名單為空")
            return [], url, obj
        errs.append(f"{url} → 0 筆 (stat={stat})")
        st.warn(errs[-1], "0 筆：可能資料尚未公布（法人約 16:00 後）、非交易日，或格式改版")
    die(st, "所有端點都失敗:\n" + "\n".join(errs))


# ---------- 正規化 ----------
def normalize_quotes(st, cfg, rows, market, td):
    al = cfg["field_aliases"]["quotes"]
    keys = list(rows[0].keys())
    m = {c: resolve(st, keys, a, c) for c, a in al.items()}
    st.info("欄位對應", m)
    miss = [c for c in ("code", "high", "low", "close", "volume", "value") if not m.get(c)]
    if miss:
        die(st, f"找不到必要欄位 {miss}；實際欄位: {keys}", FIELD_HINT)
    rx = re.compile(cfg.get("code_regex", r"^[1-9]\d{3}$"))
    out, skipped = {}, 0
    for r in rows:
        code = str(r.get(m["code"], "")).strip()
        close, high, low = num(r.get(m["close"])), num(r.get(m["high"])), num(r.get(m["low"]))
        vol, val = num(r.get(m["volume"])), num(r.get(m["value"]))
        if not rx.match(code) or None in (close, high, low, vol, val) or close <= 0 or vol <= 0:
            skipped += 1
            continue
        chg = num(r.get(m["change"])) if m.get("change") else None
        out[code] = {"code": code, "name": str(r.get(m["name"], "")).strip() if m.get("name") else "",
                     "market": market, "open": num(r.get(m["open"])) if m.get("open") else None,
                     "high": high, "low": low, "close": close, "volume": vol, "value": val, "change": chg,
                     "prev_close": round(close - chg, 2) if chg is not None else None}
    st.info("筆數", f"{len(out)} 檔（略過 {skipped}）")
    if m.get("date") and td:
        ds = {roc_date(r.get(m["date"])) for r in rows[:50]} - {None}
        st.info("資料日期", sorted(ds))
        if ds and td not in ds:
            die(st, f"資料日期 {sorted(ds)} ≠ 最近交易日 {td}，來源可能還沒更新",
                "晚一點再跑，或確認排程時間是否早於資料發布時間")
    elif td:
        st.info("資料日期", "來源沒有日期欄位，改用快照指紋比對")
    need = cfg.get("min_rows", {}).get(market.lower(), 100)
    if len(out) < need:
        st.warn(f"只有 {len(out)} 檔，低於預期 {need}", "筆數偏少：來源可能只回傳部分資料，或欄位對應抓錯")
    return out


def normalize_inst(st, cfg, rows, td):
    al = cfg["field_aliases"]["inst"]
    keys = list(rows[0].keys())
    m = {c: resolve(st, keys, a, c) for c, a in al.items()}
    st.info("欄位對應", m)
    miss = [c for c in ("code", "foreign", "trust") if not m.get(c)]
    if miss:
        die(st, f"找不到必要欄位 {miss}；實際欄位: {keys}", FIELD_HINT)
    out = {}
    for r in rows:
        code = str(r.get(m["code"], "")).strip()
        f, t = num(r.get(m["foreign"])), num(r.get(m["trust"]))
        if code and (f is not None or t is not None):
            out[code] = {"foreign": f or 0.0, "trust": t or 0.0}
    st.info("筆數", len(out))
    if m.get("date") and td:
        ds = {roc_date(r.get(m["date"])) for r in rows[:50]} - {None}
        st.info("資料日期", sorted(ds))
        if ds and td not in ds:
            die(st, f"法人資料日期 {sorted(ds)} ≠ {td}（此來源只提供最新一日）", "只影響法人加分，不影響必要條件")
    return out


# ---------- 各來源 ----------
def get_trading_date(run, cfg, today=None):
    """最近一個已收盤的交易日（證交所每日市場成交資訊的最後一列）。"""
    res = None
    with run.step("trading_date", critical=True) as st:
        today = today or datetime.now(TZ).date()
        best = None
        for back in (0, 1):
            y, mo = today.year, today.month - back
            if mo < 1:
                y, mo = y - 1, 12
            try:
                rows, url, _ = fetch_first(st, cfg, "twse_calendar", yyyymm=f"{y}{mo:02d}")
            except StepError:
                st.error, st.status = None, "warn"  # 這個月沒資料，試上個月
                continue
            k = resolve(st, list(rows[0].keys()), ["日期", "Date"], "date")
            ds = [d for d in (roc_date(r.get(k)) for r in rows) if d] if k else []
            if ds:
                best = max(ds)
                break
        if not best:
            die(st, "取不到最近交易日", "確認 twse_calendar 端點；或手動帶 --date")
        st.info("最近交易日", best)
        res = best
    # 月統計（FMTQIK）常到傍晚才加上今天；平日 14:30 後若還停在前一天，直接試今天的收盤行情（MI_INDEX 約 14:30 就有）
    now = datetime.now(TZ)
    iso = today.isoformat()
    if res and res < iso and today.weekday() < 5 and iso not in cfg.get("skip_dates", []) \
            and (today < now.date() or (now.hour, now.minute) >= (14, 30)):
        if len(fetch_by_date(run, cfg, "twse", today)) >= cfg.get("min_rows", {}).get("twse", 500):
            run.note(f"月統計還停在 {res}，但今天（{iso}）收盤行情已公布，改用今天")
            res = iso
    return res


def fetch_quotes(run, cfg, market, td):
    """最新一日收盤。OpenAPI 常常晚上還停在前一天：日期不對或抓不到時，改用指定日期的 MI_INDEX／櫃買日報（約 14:30 後就有）。"""
    out = {}
    with run.step(f"{market}_quotes") as st0:
        rows, _, _ = fetch_first(st0, cfg, f"{market}_quotes")
        out = normalize_quotes(st0, cfg, rows, market.upper(), td)
    if out or not td or not cfg["endpoints"].get(f"{market}_quotes_by_date"):
        return out
    out = fetch_by_date(run, cfg, market, date.fromisoformat(td))
    if out:
        st0.error, st0.status, st0.fallback = None, "warn", True    # 備援成功：主來源只算警告、不推播
        st0.warn(f"主來源還沒更新，改用指定日期的資料（{len(out)} 檔）")
    return out


def fetch_inst(run, cfg, market, td):
    out = {}
    with run.step(f"{market}_inst") as st:
        rows, _, _ = fetch_first(st, cfg, f"{market}_inst", yyyymmdd=(td or "").replace("-", ""))
        out = normalize_inst(st, cfg, rows, td)
    return out


def fetch_inst_twse_by_date(run, cfg, td):
    """回補用：指定日期的上市個股法人（證交所 T86 rwd 版，依欄位名找外資(不含自營)、投信）。"""
    out = {}
    with run.step(f"twse_inst_{td}") as st:
        obj = get_json(st, f"https://www.twse.com.tw/rwd/zh/fund/T86?date={td.replace('-', '')}&selectType=ALL&response=json", cfg)
        fields = obj.get("fields") or [] if isinstance(obj, dict) else []
        fi = next((i for i, f in enumerate(fields) if "外陸資買賣超股數" in f and "不含" in f), None)
        ti = next((i for i, f in enumerate(fields) if "投信買賣超股數" in f), None)
        if fi is None or ti is None:
            die(st, f"{td} T86 欄位不符：{fields[:6]}")
        for r in obj.get("data") or []:
            out[str(r[0]).strip()] = {"foreign": num(r[fi]) or 0.0, "trust": num(r[ti]) or 0.0}
        st.info("筆數", len(out))
        if not out:
            die(st, f"{td} 上市法人沒有資料")
    return out


def fetch_inst_tpex_by_date(run, cfg, td):
    """回補用：指定日期的上櫃個股法人（櫃買 www 版，欄位名重複所以用位置：外資(不含自營) 第4欄、投信 第13欄）。"""
    out = {}
    with run.step(f"tpex_inst_{td}") as st:
        obj = get_json(st, f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={td.replace('-', '/')}&response=json", cfg)
        for t in (obj.get("tables") or []) if isinstance(obj, dict) else []:
            for r in t.get("data") or []:
                if len(r) >= 14:
                    out[str(r[0]).strip()] = {"foreign": num(r[4]) or 0.0, "trust": num(r[13]) or 0.0}
        st.info("筆數", len(out))
        if not out:
            die(st, f"{td} 上櫃法人沒有資料")
    return out


PERIOD_KEYS = ["處置起迄時間", "處置起訖時間", "DispositionPeriod"]


def fetch_list(run, cfg, key, required=False, on_date=None, **fmt):
    """處置／注意／全額交割名單 → set(代號)；失敗回 None（呼叫端據此標示未檢查）。
    on_date：名單有處置期間欄位時，只留期間涵蓋這天的（已出關的不排除）。"""
    res = None
    with run.step(key, critical=False) as st:
        if not cfg["endpoints"].get(key):
            st.warn("尚未設定端點，這份名單不會被排除", "到 swagger 搜尋後填進 config.endpoints." + key)
            return None
        rows, _, _ = fetch_first(st, cfg, key, allow_empty=True, **fmt)
        if rows:
            c = resolve(st, list(rows[0].keys()), cfg["field_aliases"]["list"]["code"], "code")
            if not c:
                die(st, f"找不到代號欄位；實際欄位: {list(rows[0].keys())}", FIELD_HINT)
            pk = next((k for k in PERIOD_KEYS if k in rows[0]), None)
            if on_date and pk:
                from .disposal import parse_period
                keep, gone = [], []
                for r in rows:
                    s0, e0 = parse_period(r.get(pk))
                    (gone if s0 and e0 and not (s0 <= on_date <= e0) else keep).append(r)
                if gone:
                    st.info("期間不含今天（已出關或尚未開始）", sorted({str(r.get(c, "")).strip() for r in gone}))
                rows = keep
            res = {str(r.get(c, "")).strip() for r in rows} - {""}
            st.info("樣本", sorted(res)[:8])
        else:
            res = set()
        st.info("筆數", len(res))
    return res


ALTERED_KEYS = ["AlteredTrading", "變更交易"]
_FLAG_YES = {"Y", "Ｙ", "YES", "TRUE", "1"}


def _altered_codes(st, cfg, rows):
    """櫃買 cmode 列 → 變更交易（全額交割）代號集合。旗標欄位找不到就 die（格式改版要大聲失敗，不能默默全放行）。"""
    if not rows:
        return set()
    keys = list(rows[0].keys())
    c = resolve(st, keys, cfg["field_aliases"]["list"]["code"], "code")
    if not c:
        die(st, f"找不到代號欄位；實際欄位: {keys}", FIELD_HINT)
    ak = next((k for k in ALTERED_KEYS if k in rows[0]), None)
    if not ak:
        die(st, f"找不到變更交易旗標欄位；實際欄位: {keys}", FIELD_HINT)
    st.info("旗標欄位", ak)
    return {str(r.get(c, "")).strip() for r in rows
            if str(r.get(ak, "")).strip().upper() in _FLAG_YES} - {""}


def fetch_full_delivery(run, cfg):
    """全額交割（變更交易方法）名單：證交所 TWT85U ∪ 櫃買 cmode（變更交易＝Ｙ）。
    回傳 (set|None, 失敗市場清單)：兩邊都失敗回 None（呼叫端標示未取得）；
    只有一邊失敗回另一邊的集合＋失敗清單（呼叫端加部分警告），不要因一邊掛掉就整份放棄。"""
    codes, failed = set(), []
    with run.step("full_delivery:twse") as st:
        rows, _, _ = fetch_first(st, cfg, "twse_full_delivery", allow_empty=True)
        if rows:
            c = resolve(st, list(rows[0].keys()), cfg["field_aliases"]["list"]["code"], "code")
            if not c:
                die(st, f"找不到代號欄位；實際欄位: {list(rows[0].keys())}", FIELD_HINT)
            got = {str(r.get(c, "")).strip() for r in rows} - {""}
        else:
            got = set()
        st.info("筆數", len(got))
        codes |= got
    if not st.ok:
        failed.append("上市")
    with run.step("full_delivery:tpex") as st:
        rows, _, _ = fetch_first(st, cfg, "tpex_full_delivery", allow_empty=True)
        got = _altered_codes(st, cfg, rows)
        st.info("變更交易筆數", len(got))
        codes |= got
    if not st.ok:
        failed.append("上櫃")
    return (None, failed) if len(failed) == 2 else (codes, failed)


def load_sectors(run, cfg, path="data/sectors.json"):
    import os
    out = {}
    with run.step("sectors") as st:
        cached = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("map") and (datetime.now(TZ).date() - datetime.fromisoformat(cached["date"]).date()).days < 7:
                st.info("來源", "快取（7 天內）")
                out = cached["map"]
                return out
        m = {}
        for key in ("twse_sector", "tpex_sector"):
            try:
                rows, _, _ = fetch_first(st, cfg, key)
                keys = list(rows[0].keys())
                c = resolve(st, keys, cfg["field_aliases"]["sector"]["code"], "code")
                i = resolve(st, keys, cfg["field_aliases"]["sector"]["industry"], "industry")
                if not (c and i):
                    st.warn(f"{key} 找不到代號/產業欄位；實際欄位: {keys}", FIELD_HINT)
                    continue
                for r in rows:
                    ind = str(r.get(i, "")).strip()
                    m[str(r.get(c, "")).strip()] = INDUSTRY.get(ind, ind)
            except StepError as e:
                st.warn(f"{key}: {e}")
        if m:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"date": datetime.now(TZ).isoformat(), "map": m}, f, ensure_ascii=False)
            st.info("產業別筆數", len(m))
            out = m
        elif cached and cached.get("map"):
            st.warn("更新失敗，沿用舊快取")
            out = cached["map"]
        else:
            st.warn("沒有產業別資料：族群加分停用（不影響必要條件）")
    return out


def fetch_by_date(run, cfg, market, d):
    """回補用：指定日期的全市場收盤。回 {} 代表該日休市或來源沒資料。"""
    out = {}
    iso = d.isoformat()
    with run.step(f"backfill_{market}_{iso}") as st:
        fmt = {"yyyymmdd": d.strftime("%Y%m%d"), "yyyy": d.strftime("%Y"), "mm": d.strftime("%m"),
               "dd": d.strftime("%d"), "roc_slash": f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"}
        try:
            rows, _, _ = fetch_first(st, cfg, f"{market}_quotes_by_date", must="收盤", **fmt)
        except StepError:
            st.error, st.status = None, "warn"
            st.info("結果", "沒有資料（可能休市）")
            return {}
        for r in rows:  # MI_INDEX 的漲跌符號在另一欄（HTML）
            sg = next((k for k in r if "漲跌(+/-)" in k), None)
            if sg:
                m = re.search(r">([+\-X])<", str(r[sg]))
                v = num(r.get("漲跌價差"))
                if m and v is not None:
                    r["漲跌價差"] = f"{'-' if m.group(1) == '-' else ''}{v}"
        out = normalize_quotes(st, cfg, rows, market.upper(), None)
    return out
