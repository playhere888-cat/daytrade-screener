"""收盤檢討：把某交易日的候選（data/picks/<日期>.json）和當天實際走勢逐檔對帳。

全部用固定規則計算，不做主觀判斷：
- 做多：開盤 ≤ 停損 → 作廢；最高 < 進場價 → 沒觸價；否則進場（開盤已高於進場價就以開盤價計）。
  進場後最高 ≥ 目標 → 達標；最低 ≤ 停損 → 停損；兩者都碰到 → 順序未知（只有日K看不出先後）；都沒有 → 收盤出場。
- 做空：方向相反。
"""
import json
import os

PICKS_DIR = os.path.join("data", "picks")
KEEP = 20  # 網頁保留幾天的檢討


def archive_picks(trade_date, picks, shorts, source="screen"):
    """screen 每次產生候選時存一份，之後才能對帳。"""
    if not (picks or shorts):
        return
    os.makedirs(PICKS_DIR, exist_ok=True)
    with open(os.path.join(PICKS_DIR, f"{trade_date}.json"), "w", encoding="utf-8") as f:
        json.dump({"tradeDate": trade_date, "source": source, "picks": picks, "shorts": shorts}, f, ensure_ascii=False, indent=1)


def _load_picks(d):
    try:
        with open(os.path.join(PICKS_DIR, f"{d}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def stock(c):
    return len(c) == 4 and c.isdigit() and not c.startswith("00")


def judge(q, e, s, t, side):
    """回傳 (結果代碼, 說明, 進場價, 報酬%)。"""
    o, hi, lo, c = q["open"], q["high"], q["low"], q["close"]
    if None in (o, hi, lo, c):
        return "na", "沒有成交資料", None, None
    long_ = side == "long"
    if (o <= s) if long_ else (o >= s):
        return "void", "開盤即" + ("破" if long_ else "過") + "停損，作廢", None, None
    if (hi < e) if long_ else (lo > e):
        return "miss", "沒觸價，沒進場", None, None
    p = max(o, e) if long_ else min(o, e)
    hit_t = hi >= t if long_ else lo <= t
    hit_s = lo <= s if long_ else hi >= s
    r = lambda x: round(((x - p) / p if long_ else (p - x) / p) * 100, 2)
    if hit_t and hit_s:
        return "both", "目標與停損都碰到（日K看不出先後）", p, None
    if hit_t:
        return "target", "有進場，最" + ("高" if long_ else "低") + "摸到目標", p, r(t)
    if hit_s:
        return "stop", "有進場，觸停損", p, r(s)
    ret = r(c)
    return "close", "有進場，收盤" + ("小賺" if ret > 0 else "小虧" if ret < 0 else "持平"), p, ret


def market_coord(last, sectors):
    up = dn = flat = lu = ld = 0
    sec = {}
    for code, q in last["quotes"].items():
        pc, c = q.get("prev_close"), q.get("close")
        if not (stock(code) and pc and c):
            continue
        chg = (c / pc - 1) * 100
        up += chg > 0; dn += chg < 0; flat += chg == 0
        lu += chg >= 9.5; ld += chg <= -9.5
        name = sectors.get(code)
        if name and not name.isdigit():
            g = sec.setdefault(name, [0.0, 0.0, 0])
            g[0] += q["value"]; g[1] += q["value"] * chg; g[2] += 1
    rank = sorted(((k, round(v[1] / v[0], 2)) for k, v in sec.items() if v[0] and v[2] >= 3), key=lambda x: -x[1])
    return {"up": up, "dn": dn, "flat": flat, "lu": lu, "ld": ld, "lead": rank[:5], "lag": rank[-5:][::-1], "rank": [k for k, _ in rank]}


def movers(snaps, i, avg_days=5, ratio=4.0):
    """第 i 天「量能 ≥ ratio 倍（對前 avg_days 日均量）且收盤創 20 日新高」的股票。"""
    if i < 20:
        return None
    day, prev = snaps[i], snaps[i - 20:i]
    out = []
    for code, q in day["quotes"].items():
        if not (stock(code) and q.get("volume") and q.get("close")):
            continue
        ps = [s["quotes"].get(code) for s in prev]
        if None in ps:
            continue
        av = sum(p["volume"] for p in ps[-avg_days:]) / avg_days
        if av > 0 and q["volume"] / av >= ratio and q["close"] > max(p["high"] for p in ps):
            out.append([code, q["name"], round(q["volume"] / av, 1), round((q["close"] / q["prev_close"] - 1) * 100, 2) if q.get("prev_close") else None])
    return sorted(out, key=lambda x: -x[2])


def review_day(snaps, i, sectors, ov_idx, avg_days):
    day = snaps[i]
    d = day["date"]
    pk = _load_picks(d)
    if not pk:
        return None
    coord = market_coord(day, sectors)
    ix = (ov_idx or {}).get(d)
    if ix:
        coord["idx"] = {"close": ix[0], "chg": ix[1], "pct": round(ix[1] / (ix[0] - ix[1]) * 100, 2), "value": ix[2]}
    lag5 = set(coord["rank"][-5:])
    rows = []
    for side, lst in (("long", pk.get("picks") or []), ("short", pk.get("shorts") or [])):
        for p in lst:
            q = day["quotes"].get(p["symbol"])
            if not q:
                continue
            code, note, entry, ret = judge(q, p["entryPrice"], p["stopPrice"], p["targetPrice"], side)
            if code == "void":
                note = f"開盤 {q['open']:.2f} " + ("低於" if side == "long" else "高於") + f"停損 {p['stopPrice']:.2f}，作廢"
            rows.append({"side": side, "code": p["symbol"], "name": p.get("name") or q["name"], "sec": p.get("sector") or sectors.get(p["symbol"], ""),
                         "e": p["entryPrice"], "s": p["stopPrice"], "t": p["targetPrice"], "rr": p.get("riskReward"),
                         "o": q["open"], "h": q["high"], "l": q["low"], "c": q["close"], "pc": q.get("prev_close"),
                         "v": round((q.get("volume") or 0) / 1000), "res": code, "note": note, "px": entry, "ret": ret,
                         "lagSec": (p.get("sector") or sectors.get(p["symbol"])) in lag5})
    entered = [r for r in rows if r["px"] is not None]
    rets = [r["ret"] for r in entered if r["ret"] is not None]
    rrs = [r["rr"] for r in rows if r.get("rr")]
    mv = movers(snaps, i, avg_days)
    hist = [len(m) for m in (movers(snaps, j, avg_days) for j in range(max(20, i - 19), i + 1)) if m is not None]
    stats = {"n": len(rows), "entered": len(entered), "target": sum(r["res"] == "target" for r in rows),
             "stop": sum(r["res"] == "stop" for r in rows), "void": sum(r["res"] == "void" for r in rows),
             "miss": sum(r["res"] == "miss" for r in rows),
             "hit": round(sum(r["res"] == "target" for r in entered) / len(entered) * 100) if entered else None,
             "avgRet": round(sum(rets) / len(rets), 2) if rets else None, "avgRR": round(sum(rrs) / len(rrs), 2) if rrs else None}
    pick_codes = {r["code"] for r in rows}
    notes = []
    if stats["void"]:
        notes.append(f"{stats['void']} 檔開盤就越過停損（作廢），前一天的強勢沒有延續。")
    if stats["miss"]:
        notes.append(f"{stats['miss']} 檔沒碰到進場價，沒有進場。")
    hit_no_hold = [r for r in rows if r["res"] == "target" and ((r["c"] < r["t"]) if r["side"] == "long" else (r["c"] > r["t"]))]
    if hit_no_hold:
        notes.append("、".join(r["name"] for r in hit_no_hold) + " 盤中到目標、收盤回落：到目標就出場的紀律比選股更重要。")
    lagged = [r for r in rows if r["lagSec"]]
    if lagged:
        notes.append(f"{len(lagged)} 檔候選落在今天最弱的 5 個族群（" + "、".join(sorted({r['sec'] for r in lagged})) + "）。")
    if mv is not None:
        inter = [m[1] for m in mv if m[0] in pick_codes]
        notes.append(f"今天量能 4 倍以上且收盤創 20 日新高的有 {len(mv)} 檔，候選" + ("有 " + "、".join(inter) + " 在其中。" if inter else "一檔都不在其中。"))
    return {"date": d, "source": pk.get("source", "screen"), "coord": coord, "rows": rows, "stats": stats,
            "movers": mv, "moversAvg": round(sum(hist) / len(hist), 1) if hist else None, "moversDays": len(hist), "notes": notes}


def build_reviews(snaps, sectors, ov_idx, avg_days=5):
    out = []
    for i in range(len(snaps) - 1, -1, -1):
        r = review_day(snaps, i, sectors, ov_idx, avg_days)
        if r:
            out.append(r)
        if len(out) >= KEEP:
            break
    return out
