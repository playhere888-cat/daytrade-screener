"""複盤日記：用富邦 Neo API 抓期貨實際成交＋1 分 K，配對成一筆筆交易，加密後放網站（docs/diary.html 輸入密碼解開）。

需要的 GitHub Secrets（沒設就略過、不失敗）：
  FUBON_ID          身分證字號
  FUBON_API_KEY     API Key（有就用 apikey_login；沒有就用 FUBON_PASSWORD）
  FUBON_PASSWORD    電子交易登入密碼（沒有 API Key 時才用）
  FUBON_CERT_B64    憑證檔（.pfx）的 base64
  FUBON_CERT_PASS   憑證密碼
  DIARY_PASS        網站上解開日記的密碼（加密用，自己設）
網站只放加密檔：不放帳號、姓名、分公司。
"""
import base64
import json
import os
import tempfile
from datetime import datetime, timedelta

from .debug import TZ

DIARY_DIR = os.path.join("docs", "data", "diary")
# 每點價值（元）：微台 10、小台 50、大台 200
POINT_VALUE = {"TMF": 10, "MXF": 50, "TXF": 200}
DEFAULT_CFG = {"cost_pts": 4.6, "keep_days": 120, "kdf_iter": 200000}
MONTH_CODE = "ABCDEFGHIJKL"   # 期貨月份代碼 1～12 月


def diary_cfg(cfg):
    return {**DEFAULT_CFG, **(cfg or {}).get("diary", {})}


# ---------------- 純邏輯（可離線測試） ----------------

def _hms(t):
    """'09:18:05.123' / '091805123' → 'HH:MM:SS'"""
    t = str(t or "").strip()
    if ":" in t:
        return t[:8]
    t = t.zfill(6)
    return f"{t[0:2]}:{t[2:4]}:{t[4:6]}"


def _ymd(d):
    """'2026/12/10' / '20261210' / '2026-12-10' → '2026-12-10'"""
    s = str(d or "").replace("/", "").replace("-", "")
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}" if len(s) >= 8 else ""


def _side(v):
    s = str(v).lower()
    return "buy" if "buy" in s or s in ("b", "1") else "sell"


def normalize_fills(raw):
    """富邦 FutOptFilledData（物件或 dict）→ [{date, time, ts, symbol, expiry, side, price, lots, no}]，依時間排序。"""
    out = []
    for f in raw or []:
        g = (lambda k: f.get(k)) if isinstance(f, dict) else (lambda k: getattr(f, k, None))
        if g("symbol_leg2"):
            continue   # 價差單先不處理
        date, time = _ymd(g("date")), _hms(g("filled_time"))
        price = g("filled_price") or g("filled_avg_price")
        lots = int(g("filled_lots") or 0)
        if not date or not price or lots <= 0:
            continue
        out.append({"date": date, "time": time, "ts": f"{date} {time}", "symbol": str(g("symbol") or ""),
                    "expiry": str(g("expiry_date") or ""), "side": _side(g("buy_sell")), "price": float(price),
                    "lots": lots, "no": str(g("filled_no") or "")})
    out.sort(key=lambda x: (x["ts"], x["no"]))
    return out


def pair_trades(fills, cost_pts=4.6):
    """先進先出配對成一筆筆交易（每口一筆）。回傳 (trades, 未平倉口數)。
    trade: {n, side(long/short), symbol, inTs, inPrice, outTs, outPrice, pts, net}"""
    open_ = {}   # (symbol, expiry) → [[side, ts, price], ...] 每口一筆
    trades = []
    for f in fills:
        key = (f["symbol"], f["expiry"])
        q = open_.setdefault(key, [])
        for _ in range(f["lots"]):
            if q and q[0][0] != f["side"]:          # 反向 → 平掉最早的一口
                side0, ts0, p0 = q.pop(0)
                long_ = side0 == "buy"
                pts = (f["price"] - p0) if long_ else (p0 - f["price"])
                trades.append({"side": "long" if long_ else "short", "symbol": f["symbol"], "expiry": f["expiry"],
                               "inTs": ts0, "inPrice": p0, "outTs": f["ts"], "outPrice": f["price"],
                               "pts": round(pts, 2), "net": round(pts - cost_pts, 2)})
            else:
                q.append([f["side"], f["ts"], f["price"]])
    trades.sort(key=lambda t: (t["inTs"], t["outTs"]))
    for i, t in enumerate(trades, 1):
        t["n"] = i
    return trades, sum(len(v) for v in open_.values())


def summarize(trades, cost_pts=4.6):
    win = sum(t["pts"] > 0 for t in trades)
    gross = round(sum(t["pts"] for t in trades), 2)
    return {"trades": len(trades), "win": win, "loss": len(trades) - win, "gross": gross,
            "net": round(gross - cost_pts * len(trades), 2), "cost": cost_pts}


def session_window(day, session):
    """日盤 08:45～13:45（當天）；夜盤 15:00（當天）～05:00（隔天）。回傳 (起, 迄) 'YYYY-MM-DD HH:MM:SS'。"""
    d = datetime.fromisoformat(day)
    if session == "night":
        return f"{day} 15:00:00", (d + timedelta(days=1)).strftime("%Y-%m-%d") + " 05:00:59"
    return f"{day} 08:45:00", f"{day} 13:45:59"


def contract_code(product, expiry):
    """('TMF', '202612') → 'TMFL6'（期交所／行情用的近月代碼）。"""
    if not expiry or len(expiry) < 6:
        return None
    return f"{product}{MONTH_CODE[int(expiry[4:6]) - 1]}{expiry[3]}"


def normalize_candles(raw):
    """Fugle 行情 candles → [[HH:MM 或 MM-DD HH:MM 的 ISO 時間, o, h, l, c, v], ...]"""
    data = raw.get("data") if isinstance(raw, dict) else raw
    out = []
    for c in data or []:
        t = str(c.get("date") or c.get("time") or "")
        if not t:
            continue
        try:
            ts = datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(TZ).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
        out.append([ts, c.get("open"), c.get("high"), c.get("low"), c.get("close"), c.get("volume") or 0])
    out.sort(key=lambda x: x[0])
    return out


# ---------------- 加密（AES-256-GCM，金鑰由密碼 PBKDF2-SHA256 推導；網站用 WebCrypto 解） ----------------

def encrypt(obj, passphrase, iterations=200000):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from hashlib import pbkdf2_hmac
    salt, iv = os.urandom(16), os.urandom(12)
    key = pbkdf2_hmac("sha256", passphrase.encode(), salt, iterations, 32)
    ct = AESGCM(key).encrypt(iv, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "kdf": "PBKDF2-SHA256", "iter": iterations, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def decrypt(env, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from hashlib import pbkdf2_hmac
    d = lambda x: base64.b64decode(x)
    key = pbkdf2_hmac("sha256", passphrase.encode(), d(env["salt"]), env["iter"], 32)
    return json.loads(AESGCM(key).decrypt(d(env["iv"]), d(env["ct"]), None))


def build_day(day, session, fills, candles, cfg):
    """一個時段的日記內容（加密前）。"""
    dc = diary_cfg(cfg)
    lo, hi = session_window(day, session)
    fs = [f for f in fills if lo <= f["ts"] <= hi]
    trades, left = pair_trades(fs, dc["cost_pts"])
    prods = sorted({f["symbol"] for f in fs})
    return {"date": day, "session": session, "fills": len(fs), "openLots": left, "products": prods,
            "pointValue": {p: POINT_VALUE.get(p[:3]) for p in prods}, "summary": summarize(trades, dc["cost_pts"]),
            "trades": trades, "candles": candles, "generatedAt": datetime.now(TZ).isoformat(timespec="seconds")}


def save(entry, passphrase, cfg, out_dir=DIARY_DIR):
    """寫加密日記檔＋更新加密索引（索引也加密：連交易日都不公開）。"""
    dc = diary_cfg(cfg)
    os.makedirs(out_dir, exist_ok=True)
    key = f"{entry['date']}-{entry['session']}"
    with open(os.path.join(out_dir, key + ".json"), "w", encoding="utf-8") as f:
        json.dump(encrypt(entry, passphrase, dc["kdf_iter"]), f)
    idx_path = os.path.join(out_dir, "index.json")
    idx = []
    if os.path.exists(idx_path):
        try:
            with open(idx_path, encoding="utf-8") as f:
                idx = decrypt(json.load(f), passphrase)
        except Exception:  # noqa: BLE001  密碼換了或壞檔：重建
            idx = []
    idx = [x for x in idx if x["key"] != key] + [{"key": key, "date": entry["date"], "session": entry["session"],
                                                  "summary": entry["summary"], "products": entry["products"]}]
    idx.sort(key=lambda x: x["key"], reverse=True)
    drop, idx = idx[dc["keep_days"] * 2:], idx[:dc["keep_days"] * 2]
    for x in drop:
        try:
            os.remove(os.path.join(out_dir, x["key"] + ".json"))
        except OSError:
            pass
    with open(idx_path, "w", encoding="utf-8") as f:
        json.dump(encrypt(idx, passphrase, dc["kdf_iter"]), f)
    return key


# ---------------- 富邦 API（只在 GitHub Actions 跑） ----------------

def secrets_ok(env=os.environ):
    need = ["FUBON_ID", "FUBON_CERT_B64", "FUBON_CERT_PASS", "DIARY_PASS"]
    miss = [k for k in need if not env.get(k)]
    if not (env.get("FUBON_API_KEY") or env.get("FUBON_PASSWORD")):
        miss.append("FUBON_API_KEY 或 FUBON_PASSWORD")
    return miss


def login(env=os.environ):
    """登入，回傳 (sdk, 期貨帳戶)。憑證寫到暫存檔，用完即刪。"""
    from fubon_neo.sdk import FubonSDK
    fd, cert = tempfile.mkstemp(suffix=".pfx")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(base64.b64decode(env["FUBON_CERT_B64"]))
        sdk = FubonSDK()
        if env.get("FUBON_API_KEY"):
            res = sdk.apikey_login(env["FUBON_ID"], env["FUBON_API_KEY"], cert, env["FUBON_CERT_PASS"])
        else:
            res = sdk.login(env["FUBON_ID"], env["FUBON_PASSWORD"], cert, env["FUBON_CERT_PASS"])
    finally:
        try:
            os.remove(cert)
        except OSError:
            pass
    if not getattr(res, "is_success", False):
        raise RuntimeError(f"富邦登入失敗：{getattr(res, 'message', res)}")
    accts = list(getattr(res, "data", None) or [])
    fut = [a for a in accts if "fut" in str(getattr(a, "account_type", "")).lower()]
    if not fut:
        raise RuntimeError(f"找不到期貨帳戶（帳戶類型：{[str(getattr(a, 'account_type', '')) for a in accts]}）")
    return sdk, fut[0]


def fetch_fills(sdk, acct, day, session):
    from fubon_neo.constant import FutOptMarketType as MT
    mt = MT.FutureNight if session == "night" else MT.Future
    end = (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y%m%d") if session == "night" else day.replace("-", "")
    last = None
    for s, e in ((day.replace("-", ""), end), (day.replace("-", "/"), end[:4] + "/" + end[4:6] + "/" + end[6:])):
        res = sdk.futopt.filled_history(acct, mt, s, e)
        if getattr(res, "is_success", False):
            return normalize_fills(getattr(res, "data", None) or [])
        last = getattr(res, "message", res)
    raise RuntimeError(f"成交查詢失敗：{last}")


def fetch_candles(sdk, symbol_code, session):
    from fubon_neo.sdk import Mode
    if not getattr(sdk, "marketdata", None):
        sdk.init_realtime(Mode.Normal)
    rest = sdk.marketdata.rest_client.futopt
    params = {"symbol": symbol_code, "timeframe": "1"}
    if session == "night":
        params["session"] = "afterhours"
    return normalize_candles(rest.intraday.candles(**params))


def run(cfg, day=None, session="day", env=os.environ, log=print):
    miss = secrets_ok(env)
    if miss:
        log(f"複盤日記略過：缺 GitHub Secrets {miss}")
        return None
    now = datetime.now(TZ)
    if not day:   # 夜盤 05:10 跑的是「昨天」15:00 開始的那一段
        day = (now - timedelta(days=1)).strftime("%Y-%m-%d") if session == "night" and now.hour < 12 else now.strftime("%Y-%m-%d")
    sdk, acct = login(env)
    try:
        fills = fetch_fills(sdk, acct, day, session)
        lo, hi = session_window(day, session)
        mine = [f for f in fills if lo <= f["ts"] <= hi]
        candles, note = [], None
        if mine:
            f0 = mine[0]
            code = None
            try:
                conv = getattr(sdk.futopt, "convert_symbol", None)
                code = conv(f0["symbol"], f0["expiry"]) if conv else None
                code = getattr(code, "data", code) if code and not isinstance(code, str) else code
            except Exception:  # noqa: BLE001
                code = None
            code = code or contract_code(f0["symbol"][-3:] if f0["symbol"].startswith("FI") else f0["symbol"], f0["expiry"])
            try:
                candles = fetch_candles(sdk, code, session)
            except Exception as ex:  # noqa: BLE001
                note = f"1 分 K 抓取失敗（{code}）：{ex!r}"[:200]
            if candles:
                candles = [c for c in candles if lo[:16] <= c[0] <= hi[:16]]
        entry = build_day(day, session, fills, candles, cfg)
        if note:
            entry["note"] = note
        log(f"複盤日記 {day} {session}：成交 {entry['fills']} 筆、配對 {entry['summary']['trades']} 筆、K 線 {len(candles)} 根"
            + (f"；{note}" if note else ""))
        if not entry["fills"]:
            log("這個時段沒有成交，不寫日記")
            return entry
        save(entry, env["DIARY_PASS"], cfg)
        return entry
    finally:
        try:
            sdk.logout()
        except Exception:  # noqa: BLE001
            pass
