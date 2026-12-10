"""盤後檢討：拿當天候選（data/picks/D.json）對照當天收盤快照的開高低收，模擬照計畫操作的盈虧。

假設（網頁上也會寫）：
- 做多：開盤已 ≥ 進場價 → 跳空開高不追（不算交易）；否則盤中最高 ≥ 進場價才算進場。
  進場後最低 ≤ 停損 → 停損出場；最高 ≥ 目標 → 停利出場；兩者同一天都碰到、無法得知先後 → 保守以停損計；
  都沒碰到 → 收盤價出場（當沖不留倉）。
- 做空：鏡像（開盤 ≤ 空進價不追；最低 ≤ 空進價才進場；最高 ≥ 停損停損；最低 ≤ 目標停利）。
- 成本：手續費 0.1425% × 折扣（買賣各一次）＋ 當沖證交稅 0.15%（賣出時），每檔 1 張（1000 股）。
"""
import json
import os

from . import store

PICK_DIR = os.path.join("data", "picks")
REVIEW_DIR = os.path.join("data", "reviews")
REVIEW_DEFAULT = {"fee_rate": 0.001425, "fee_discount": 0.6, "tax_rate": 0.0015, "min_fee": 20, "shares": 1000, "keep_days": 60}


def review_cfg(cfg):
    return {**REVIEW_DEFAULT, **(cfg or {}).get("review", {})}


def archive_picks(doc):
    """把今天的候選另存一份（docs/picks.json 每天會被覆蓋）。"""
    d = (doc or {}).get("tradeDate")
    if not d or not (doc.get("picks") or doc.get("shorts")):
        return None
    os.makedirs(PICK_DIR, exist_ok=True)
    path = os.path.join(PICK_DIR, f"{d}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    return path


def _cost(buy, sell, rc):
    """買進、賣出金額 → 手續費＋稅（元）。"""
    fee = lambda amt: max(rc["min_fee"], round(amt * rc["fee_rate"] * rc["fee_discount"])) if amt else 0
    return fee(buy) + fee(sell) + round(sell * rc["tax_rate"])


def simulate(p, q, rc, short=False):
    """單檔模擬。q = 快照的當日行情（open/high/low/close）。"""
    en, sp, tp = p["entryPrice"], p["stopPrice"], p["targetPrice"]
    o, hi, lo, c = (q or {}).get("open"), (q or {}).get("high"), (q or {}).get("low"), (q or {}).get("close")
    base = {"symbol": p["symbol"], "name": p["name"], "entry": en, "stop": sp, "target": tp,
            "open": o, "high": hi, "low": lo, "close": c}
    if not q or not all(isinstance(x, (int, float)) and x > 0 for x in (o, hi, lo, c)):
        return {**base, "result": "nodata"}
    if (o <= en) if short else (o >= en):
        return {**base, "result": "gap"}          # 跳空越過進場價：不追
    if (lo > en) if short else (hi < en):
        return {**base, "result": "miss"}         # 沒碰到進場價
    hit_stop = hi >= sp if short else lo <= sp
    hit_tgt = lo <= tp if short else hi >= tp
    if hit_stop:
        res, ex = ("both" if hit_tgt else "stop"), sp
    elif hit_tgt:
        res, ex = "target", tp
    else:
        res, ex = "close", c
    n = rc["shares"]
    buy, sell = (ex * n, en * n) if short else (en * n, ex * n)
    gross = round(sell - buy)
    net = gross - _cost(buy, sell, rc)
    return {**base, "result": res, "exit": ex, "gross": gross, "net": net,
            "pct": round((ex / en - 1) * 100 * (-1 if short else 1), 2), "netPct": round(net / (en * n) * 100, 2)}


def _sum(rows):
    tr = [r for r in rows if "net" in r]
    win = [r for r in tr if r["net"] > 0]
    return {"n": len(rows), "trades": len(tr), "win": len(win),
            "target": sum(r["result"] == "target" for r in tr), "stop": sum(r["result"] in ("stop", "both") for r in tr),
            "close": sum(r["result"] == "close" for r in tr), "skip": len(rows) - len(tr),
            "net": sum(r["net"] for r in tr), "gross": sum(r["gross"] for r in tr),
            "winRate": round(len(win) / len(tr) * 100) if tr else None}


def review_day(doc, snap, rc):
    qs = (snap or {}).get("quotes", {})
    longs = [{**simulate(p, qs.get(p["symbol"]), rc), "rank": p.get("rank")} for p in doc.get("picks", [])]
    shorts = [{**simulate(p, qs.get(p["symbol"]), rc, short=True), "rank": p.get("rank")} for p in doc.get("shorts", [])]
    return {"date": doc["tradeDate"], "longs": longs, "shorts": shorts,
            "sumLong": _sum(longs), "sumShort": _sum(shorts), "sum": _sum(longs + shorts)}


def build(cfg, out_dir="docs"):
    """補算所有「有候選、也有當日快照、還沒檢討過」的日子，輸出 docs/data/review.json（新到舊）。"""
    rc = review_cfg(cfg)
    archive_picks(_load(os.path.join(out_dir, "picks.json")))
    os.makedirs(REVIEW_DIR, exist_ok=True)
    have = set(store.dates())
    for f in sorted(os.listdir(PICK_DIR)) if os.path.isdir(PICK_DIR) else []:
        d = f[:-5]
        rp = os.path.join(REVIEW_DIR, f)
        if not f.endswith(".json") or os.path.exists(rp) or d not in have:
            continue
        doc = _load(os.path.join(PICK_DIR, f))
        if doc:
            with open(rp, "w", encoding="utf-8") as fh:
                json.dump(review_day(doc, store.load(d), rc), fh, ensure_ascii=False, separators=(",", ":"))
    days = sorted((f for f in os.listdir(REVIEW_DIR) if f.endswith(".json")), reverse=True)[:rc["keep_days"]]
    out = {"cost": {k: rc[k] for k in ("fee_rate", "fee_discount", "tax_rate", "shares")},
           "days": [x for x in (_load(os.path.join(REVIEW_DIR, f)) for f in days) if x]}
    os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
    with open(os.path.join(out_dir, "data", "review.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return out


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
