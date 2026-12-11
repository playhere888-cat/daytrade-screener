"""策略優化：盤後檢討後，用全部歷史快照（約 3 年）逐日重跑選股，比較現行參數與「一次只改一個參數」的變體。
只有「整體平均每筆淨損益至少好 min_gain 個百分點、每一年都不比現行差、交易筆數不少於現行一半」才列為建議；
建議只寫進 docs/data/optimize.json，不會自動改設定（要開 PR、確認後才合併）。
日 K 無法知道盤中先後：每筆用「日 K 推估」與「同日碰到停損就算停損（悲觀）」兩種算法的平均。"""
import copy
from collections import defaultdict
from datetime import datetime

from . import review, screen, store
from .debug import TZ

MIN_GAIN = 0.10        # 百分點
MIN_YEAR_TRADES = 20   # 該年交易數太少就不拿來比
RECENT_DAYS = 60


def _variants(cfg):
    """以現行值為中心，每個參數往兩邊各試一步。回傳 [(side, key, value), ...]。"""
    L = {**screen.LONG_DEFAULT, **cfg.get("long", {})}
    C = cfg["criteria"]
    Sh = screen.short_cfg(cfg)
    r2 = lambda x: round(x, 2)  # noqa: E731
    out = [("long", "long.chg_min", r2(L["chg_min"] - 1)), ("long", "long.chg_min", r2(L["chg_min"] + 1)),
           ("long", "long.close_pos_min", r2(L["close_pos_min"] - 0.08)), ("long", "long.close_pos_min", r2(L["close_pos_min"] + 0.08)),
           ("long", "criteria.vol_ratio_min", r2(C["vol_ratio_min"] - 0.5)), ("long", "criteria.vol_ratio_min", r2(C["vol_ratio_min"] + 0.5)),
           ("long", "criteria.amp5_min", r2(C["amp5_min"] - 0.5)), ("long", "criteria.amp5_min", r2(C["amp5_min"] + 0.5)),
           ("long", "criteria.max_picks", max(1, C["max_picks"] - 3)), ("long", "criteria.max_picks", C["max_picks"] + 3),
           ("long", "long.open_gap", [L["open_gap"][0], r2(L["open_gap"][1] - 1)]),
           ("long", "long.open_gap", [r2(L["open_gap"][0] - 1), L["open_gap"][1]]),
           ("short", "short.chg_max", r2(Sh["chg_max"] - 1)), ("short", "short.chg_max", r2(Sh["chg_max"] + 0.5)),
           ("short", "short.close_pos_max", r2(Sh["close_pos_max"] - 0.1)), ("short", "short.close_pos_max", r2(Sh["close_pos_max"] + 0.1)),
           ("short", "short.vol_ratio_min", r2(Sh["vol_ratio_min"] - 0.3)), ("short", "short.vol_ratio_min", r2(Sh["vol_ratio_min"] + 0.5)),
           ("short", "short.rr_min", r2(Sh["rr_min"] - 0.2)), ("short", "short.rr_min", r2(Sh["rr_min"] + 0.5)),
           ("short", "short.max_picks", max(1, Sh["max_picks"] - 2)), ("short", "short.max_picks", Sh["max_picks"] + 3)]
    return out


def _apply(cfg, key, value):
    c = copy.deepcopy(cfg)
    sec, k = key.split(".", 1)
    c.setdefault(sec, {})[k] = value
    return c


def _trade_pct(r, rc, short):
    """一筆的淨報酬%：日 K 推估與悲觀（同日碰停損＝停損）的平均。沒進場回 None。"""
    if "net" not in r:
        return None
    path = r["net"]
    pess = path
    if r["result"] != "stop":
        hit = (r.get("low") is not None and r["low"] <= r["stop"]) if not short else (r.get("high") is not None and r["high"] >= r["stop"])
        if hit:
            en, sp, n = r["entry"], r["stop"], rc["shares"]
            buy, sell = (en * n, sp * n) if not short else (sp * n, en * n)
            pess = round(sell - buy) - review._cost(buy, sell, rc)
    return (path + pess) / 2 / (r["entry"] * rc["shares"]) * 100


def _stats(rows, recent_from):
    """rows: [(date, pct)] → 整體／各年／近期 平均與筆數。"""
    def agg(v):
        return {"n": len(v), "avg": round(sum(v) / len(v), 3) if v else None,
                "win": round(sum(x > 0 for x in v) / len(v) * 100) if v else None}
    years = defaultdict(list)
    for d, p in rows:
        years[d[:4]].append(p)
    return {**agg([p for _, p in rows]), "years": {y: agg(v) for y, v in sorted(years.items())},
            "recent": agg([p for d, p in rows if d >= recent_from])}


def _better(v, base):
    if v["avg"] is None or base["avg"] is None or v["n"] < max(10, base["n"] * 0.5):
        return False
    if v["avg"] < base["avg"] + MIN_GAIN:
        return False
    for y, b in base["years"].items():
        x = v["years"].get(y)
        if b["n"] >= MIN_YEAR_TRADES and (not x or x["avg"] is None or x["avg"] < b["avg"]):
            return False
    return True


def run(cfg, sectors, dates=None, load=store.load, progress=None):
    dates = dates or store.dates()
    rc = review.review_cfg(cfg)
    W = screen.SHORT_LOOK + 1
    base_long = _apply(cfg, "short.enabled", False)
    base_short = _apply(cfg, "short.enabled", True)
    sides = ("long", "short") if screen.short_cfg(cfg)["enabled"] else ("long",)   # 舊做空候選停用就不優化
    specs = [(sd, None, None) for sd in sides[:1]] + [v for v in _variants(cfg) if v[0] == "long"] + \
            ([("short", None, None)] + [v for v in _variants(cfg) if v[0] == "short"] if "short" in sides else [])
    cfgs = [_apply(base_long if side == "long" else base_short, k, v) if k else (base_long if side == "long" else base_short)
            for side, k, v in specs]
    rows = [[] for _ in specs]
    cache = {}
    for i in range(W, len(dates) - 1):
        for d in dates[max(0, i - W + 1):i + 2]:
            if d not in cache:
                cache[d] = load(d)
        for d in [k for k in cache if k < dates[max(0, i - W + 1)]]:
            del cache[d]
        win = [cache[d] for d in dates[i - W + 1:i + 1] if cache.get(d)]
        nxt = cache.get(dates[i + 1])
        if not nxt or len(win) < cfg["criteria"]["avg_days"] + 1:
            continue
        for j, ((side, _k, _v), c) in enumerate(zip(specs, cfgs)):
            try:
                if side == "long":
                    picks = screen.run_screen(c, win, {}, sectors, dates[i + 1], {})["picks"]
                else:
                    picks = (screen.run_screen_short(c, win, {}, sectors, dates[i + 1], {}) or {}).get("picks", [])
            except Exception:  # noqa: BLE001  單日失敗略過
                continue
            for p in picks:
                r = review.simulate(p, nxt["quotes"].get(p["symbol"]), rc, short=(side == "short"))
                pct = _trade_pct(r, rc, side == "short")
                if pct is not None:
                    rows[j].append((dates[i + 1], pct))
        if progress and i % 100 == 0:
            progress(i, len(dates))
    recent_from = dates[-RECENT_DAYS] if len(dates) > RECENT_DAYS else dates[0]
    out = {"generatedAt": datetime.now(TZ).isoformat(timespec="seconds"), "from": dates[W] if len(dates) > W else None,
           "to": dates[-1] if dates else None, "minGain": MIN_GAIN, "recentFrom": recent_from}
    for side in sides:
        idx = [j for j, s in enumerate(specs) if s[0] == side]
        base = _stats(rows[idx[0]], recent_from)
        vs = []
        for j in idx[1:]:
            st = _stats(rows[j], recent_from)
            vs.append({"key": specs[j][1], "value": specs[j][2], **st, "better": _better(st, base)})
        good = sorted([v for v in vs if v["better"]], key=lambda v: -v["avg"])
        best = good[0] if good else None
        if best:
            note = (f"建議 {best['key']} 改成 {best['value']}：平均每筆 {base['avg']:+.2f}% → {best['avg']:+.2f}%，每年都不比現行差"
                    + ("（但仍是負的，只能少虧，不建議當正式策略）" if best["avg"] < 0 else ""))
        else:
            note = f"沒有比現行好 {MIN_GAIN} 個百分點以上、而且每年都不差的單一參數調整；維持現行" + \
                   (f"（現行平均每筆 {base['avg']:+.2f}%）" if base["avg"] is not None else "")
        out[side] = {"base": base, "variants": vs, "best": best, "note": note}
    return out
