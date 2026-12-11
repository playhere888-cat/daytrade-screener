"""盤後檢討：拿當天候選（data/picks/D.json）對照當天收盤快照的開高低收，模擬照計畫操作的盈虧。

假設（網頁上也會寫）：
- 做多：開盤不在候選的開盤區間（openMin～openMax）→ 不做；開盤已 ≥ 進場價 → 跳空開高不追（不算交易）；否則盤中最高 ≥ 進場價才算進場。
  盤中先後用日 K 推估：開盤靠近低點 → 開→低→高→收，否則 開→高→低→收；沿路徑先碰進場價才進場，
  進場後先碰停損就停損、先碰目標就停利，都沒碰到 → 收盤價出場（當沖不留倉）。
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
    """把今天的候選另存一份（docs/picks.json 每天會被覆蓋）。
    盤中（候選日 09:00 後）重跑選股不覆蓋已存的盤前名單：檢討要對照開盤前真正能照做的那一份；盤中版另存 D-HHMM.json 備查。"""
    d = (doc or {}).get("tradeDate")
    if not d or not (doc.get("picks") or doc.get("shorts") or doc.get("gap")):
        return None
    os.makedirs(PICK_DIR, exist_ok=True)
    path = os.path.join(PICK_DIR, f"{d}.json")
    gen = doc.get("generatedAt") or ""
    if os.path.exists(path) and gen[:10] == d and gen[11:16] >= "09:00":
        old = _load(path) or {}
        if old.get("generatedAt") != gen:
            path = os.path.join(PICK_DIR, f"{d}-{gen[11:13]}{gen[14:16]}.json.late")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    return path


def premarket_picks(doc):
    """檢討用的候選：有盤前存檔就用存檔（盤中重跑的不算）。"""
    d = (doc or {}).get("tradeDate")
    return (_load(os.path.join(PICK_DIR, f"{d}.json")) if d else None) or doc


def _cost(buy, sell, rc):
    """買進、賣出金額 → 手續費＋稅（元）。"""
    fee = lambda amt: max(rc["min_fee"], round(amt * rc["fee_rate"] * rc["fee_discount"])) if amt else 0
    return fee(buy) + fee(sell) + round(sell * rc["tax_rate"])


def _path(o, hi, lo, c):
    """日 K 推估盤中路徑：開盤靠近低點 → 開→低→高→收；否則 開→高→低→收。"""
    return [o, lo, hi, c] if (o - lo) <= (hi - o) else [o, hi, lo, c]


def _walk(pts, en, sp, tp):
    """做多方向沿路徑走：先碰進場價才進場，進場後看先碰停損還是目標。回傳 (結果, 出場價)。"""
    entered = False
    for a, b in zip(pts, pts[1:]):
        if not entered:
            if a < en <= b:
                entered = True
                a = en
            else:
                continue
        if b <= sp < a or (a <= sp):
            return "stop", sp
        if b >= tp > a or (a >= tp):
            return "target", tp
    return ("close", pts[-1]) if entered else ("miss", None)


def _walk_from_open(pts, sp, tp):
    """開盤就進場：從開盤沿路徑看先碰停損還是目標。"""
    for a, b in zip(pts, pts[1:]):
        if b <= sp:
            return "stop", sp
        if b >= tp:
            return "target", tp
    return "close", pts[-1]


def simulate(p, q, rc, short=False):
    """單檔模擬。q = 快照的當日行情（open/high/low/close）。"""
    en, sp, tp = p["entryPrice"], p["stopPrice"], p["targetPrice"]
    o, hi, lo, c = (q or {}).get("open"), (q or {}).get("high"), (q or {}).get("low"), (q or {}).get("close")
    base = {"symbol": p["symbol"], "name": p["name"], "entry": en, "stop": sp, "target": tp,
            "open": o, "high": hi, "low": lo, "close": c}
    if not q or not all(isinstance(x, (int, float)) and x > 0 for x in (o, hi, lo, c)):
        return {**base, "result": "nodata"}
    if p.get("openMin") is not None and not (p["openMin"] <= o <= p["openMax"]):
        return {**base, "result": "openskip"}     # 開盤不在濾網區間（例如開低、或開太高）：今天不做
    gapped = (o <= en) if short else (o >= en)
    if gapped and not (rc.get("gap_entry") == "open" and not short and p.get("openMin") is not None):
        return {**base, "result": "gap"}          # 跳空越過進場價：不追
    if gapped:   # 開盤已越過進場價、但仍在開盤區間內：開盤直接進場，停損／目標照同樣距離平移
        d = o - en
        cap = p["prevClose"] * 1.1 if p.get("prevClose") else float("inf")   # 漲停價（約）
        en, sp, tp = o, round(sp + d, 2), round(min(tp + d, cap), 2)
        base.update(entry=en, stop=sp, target=tp, gapEntry=True)
    pts = _path(o, hi, lo, c)
    if short:   # 價格取負號，做空就變成做多同一套走法
        res, ex = _walk([-x for x in pts], -en, -sp, -tp)
        ex = None if ex is None else -ex
    else:
        res, ex = _walk_from_open(pts, sp, tp) if gapped else _walk(pts, en, sp, tp)
    if res == "miss":
        return {**base, "result": "miss"}
    amb = (hi >= sp and lo <= tp) if short else (lo <= sp and hi >= tp)   # 停損、目標當天都碰到：先後是推估的
    n = rc["shares"]
    buy, sell = (ex * n, en * n) if short else (en * n, ex * n)
    gross = round(sell - buy)
    net = gross - _cost(buy, sell, rc)
    return {**base, "result": res, "amb": amb, "exit": ex, "gross": gross, "net": net,
            "pct": round((ex / en - 1) * 100 * (-1 if short else 1), 2), "netPct": round(net / (en * n) * 100, 2)}


def _sum(rows):
    tr = [r for r in rows if "net" in r]
    win = [r for r in tr if r["net"] > 0]
    return {"n": len(rows), "trades": len(tr), "win": len(win),
            "target": sum(r["result"] == "target" for r in tr), "stop": sum(r["result"] == "stop" for r in tr),
            "close": sum(r["result"] == "close" for r in tr), "skip": len(rows) - len(tr),
            "net": sum(r["net"] for r in tr), "gross": sum(r["gross"] for r in tr),
            "winRate": round(len(win) / len(tr) * 100) if tr else None}


def simulate_gap(p, q, rc):
    """開盤跳空單：開盤價進場、收盤價出場（做多買→賣；做空賣→買）。跟其他候選一樣每檔 1 張（rc["shares"] 股）。"""
    o, c = (q or {}).get("open"), (q or {}).get("close")
    base = {"symbol": p["symbol"], "name": p["name"], "gap": p.get("gap"), "prevClose": p.get("prevClose"),
            "open": o, "high": (q or {}).get("high"), "low": (q or {}).get("low"), "close": c}
    if not (isinstance(o, (int, float)) and isinstance(c, (int, float)) and o > 0 and c > 0):
        return {**base, "result": "nodata"}
    n = rc["shares"]
    buy, sell = (o * n, c * n) if p["side"] == "long" else (c * n, o * n)
    gross = round(sell - buy)
    net = gross - _cost(buy, sell, rc)
    return {**base, "result": "close", "entry": o, "exit": c, "gross": gross, "net": net,
            "pct": round(((c / o) if p["side"] == "long" else (o / c)) * 100 - 100, 2), "netPct": round(net / (o * n) * 100, 2)}


def review_day(doc, snap, rc, gap_rules=None):
    """主要＝做多候選（舊名單）＋開盤跳空做空；參考＝開盤跳空跌深買進＋舊做空候選。全部每檔 1 張。
    gap_rules：現行開盤跳空規則（策略調整後，過去的日子也用新規則重算）。"""
    from .screen import gap_picks
    qs = (snap or {}).get("quotes", {})
    longs = [{**simulate(p, qs.get(p["symbol"]), rc), "rank": p.get("rank")} for p in doc.get("picks", [])]
    shorts = [{**simulate(p, qs.get(p["symbol"]), rc, short=True), "rank": p.get("rank")} for p in doc.get("shorts", [])]
    out = {"date": doc["tradeDate"], "mode": 2, "longs": longs, "shorts": shorts,
           **({"shortsRefilled": True} if doc.get("shortsRefilled") else {}),
           "sumLong": _sum(longs), "sumShort": _sum(shorts)}
    gL, gS = [], []
    if doc.get("gap"):
        g = {**doc["gap"], "rules": {**doc["gap"].get("rules", {}), **(gap_rules or {})}}
        gl, gs = gap_picks(g, qs)
        gL = [simulate_gap(p, qs.get(p["symbol"]), rc) for p in gl]
        gS = [simulate_gap(p, qs.get(p["symbol"]), rc) for p in gs]
        out.update(gapLongs=gL, gapShorts=gS, sumGapLong=_sum(gL), sumGapShort=_sum(gS),
                   **({"gapRefilled": True} if doc.get("gapRefilled") else {}))
    out["sum"] = _sum(longs + gS)          # 主要：做多候選＋跳空做空
    out["sumRef"] = _sum(gL + shorts)      # 參考：跳空跌深買進＋舊做空候選
    return out


def build(cfg, out_dir="docs"):
    """最近 keep_days 個有候選、也有正式收盤快照的日子，每次都用現行規則重算（策略調整後檢討跟著更新），
    輸出 docs/data/review.json（新到舊）。"""
    from .screen import gap_cfg
    rc = review_cfg(cfg)
    grules = {k: v for k, v in gap_cfg(cfg).items() if k not in ("enabled", "price_min", "value20_min")}
    archive_picks(_load(os.path.join(out_dir, "picks.json")))
    os.makedirs(REVIEW_DIR, exist_ok=True)
    have = set(store.dates())
    files = sorted(f for f in (os.listdir(PICK_DIR) if os.path.isdir(PICK_DIR) else []) if f.endswith(".json"))
    for f in files[-rc["keep_days"]:]:
        d = f[:-5]
        rp = os.path.join(REVIEW_DIR, f)
        if d not in have:
            continue
        doc, snap = _load(os.path.join(PICK_DIR, f)), store.load(d)
        if (snap.get("meta") or {}).get("provisional") if snap else True:
            continue   # 盤後暫定快照（MIS 最終價）不寫正式檢討，等 18:30 官方收盤資料
        if doc:
            with open(rp, "w", encoding="utf-8") as fh:
                json.dump(review_day(doc, snap, rc, grules), fh, ensure_ascii=False, separators=(",", ":"))
    days = sorted((f for f in os.listdir(REVIEW_DIR) if f.endswith(".json")), reverse=True)[:rc["keep_days"]]
    final = [x for x in (_load(os.path.join(REVIEW_DIR, f)) for f in days) if x]
    have_final = {x["date"] for x in final}
    # 盤中監控收盤時算的暫定檢討：還沒有正式（收盤快照）版本的日子先保留
    old = _load(os.path.join(out_dir, "data", "review.json")) or {}
    prov = [x for x in old.get("days", []) if x.get("provisional") and x["date"] not in have_final]
    out = {"cost": {k: rc[k] for k in ("fee_rate", "fee_discount", "tax_rate", "shares")},
           "days": sorted(final + prov, key=lambda x: x["date"], reverse=True)[:rc["keep_days"]]}
    os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
    with open(os.path.join(out_dir, "data", "review.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return out


def provisional(cfg, doc, quotes, out_dir="docs"):
    """盤中監控收盤時：用即時行情的開高低收先算一份暫定檢討（晚上收盤快照進來後由 build() 換成正式版）。"""
    doc = premarket_picks(doc)
    if not doc or not doc.get("tradeDate") or not (doc.get("picks") or doc.get("shorts") or doc.get("gap")):
        return None
    from .screen import gap_cfg
    grules = {k: v for k, v in gap_cfg(cfg).items() if k not in ("enabled", "price_min", "value20_min")}
    day = {**review_day(doc, {"quotes": quotes}, review_cfg(cfg), grules), "provisional": True}
    path = os.path.join(out_dir, "data", "review.json")
    cur = _load(path) or {"cost": {k: review_cfg(cfg)[k] for k in ("fee_rate", "fee_discount", "tax_rate", "shares")}, "days": []}
    if any(x["date"] == day["date"] and not x.get("provisional") for x in cur["days"]):
        return None   # 已經有正式版
    cur["days"] = sorted([x for x in cur["days"] if x["date"] != day["date"]] + [day], key=lambda x: x["date"], reverse=True)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, separators=(",", ":"))
    return day


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
