"""選股邏輯（純計算、不連網，可離線測試）。每個條件都留下數值，方便用 explain 追查。"""
import math
from collections import Counter

CHECK_ORDER = ["歷史天數", "成交金額", "量能倍數", "5日平均振幅%", "非處置/注意", "可現股當沖", "昨日未跌停", "昨日收強", "昨日收在高檔",
               "三條價格可計算", "進場離漲停夠遠", "風報比"]
LIMIT_GAP = 0.02   # 進場價至少離隔天漲停（做空：跌停）2%，避免貼著漲跌停追價
LONG_DEFAULT = {"chg_min": 2.0, "close_pos_min": 0.67, "open_gap": [0.0, 3.0],
                "w_sector": 2.0, "w_inst": 1.5, "w_rev": 1.0}   # 排序加分權重   # 開盤相對昨收在這區間才做（回測較佳）
BASE_CHECKS = CHECK_ORDER[:4]


def tick(p):
    for lim, t in ((10, .01), (50, .05), (100, .1), (500, .5), (1000, 1.0)):
        if p < lim:
            return t
    return 5.0


def round_down(p):
    t = tick(p)
    return round(math.floor(p / t + 1e-9) * t, 2)


def dt_check(ext, short=False):
    """可現股當沖（做空另要「未暫停先賣後買」）；沒有附加資料時視為可以（值顯示「無資料」）。"""
    if not ext or ext.get("dt") is None:
        return "無資料", True
    if not ext["dt"]:
        return "不可當沖", False
    if short and ext.get("dts"):
        return "暫停先賣後買", False
    return "可", True


def pos_cap(q, hist):
    """建議單筆上限（萬元）：近 5 日平均成交值的 1%～2%。"""
    vals = [h["value"] for h in hist[-4:]] + [q["value"]]
    avg = sum(vals) / len(vals)
    return [round(avg * 0.01 / 1e4), round(avg * 0.02 / 1e4)]


def evaluate(cfg, q, hist, excl_by, ext=None):
    """q=昨日資料、hist=昨日之前的歷史（舊→新）、excl_by=命中的排除名單、ext=附加資料（可當沖等）。"""
    c, p = cfg["criteria"], cfg["price"]
    checks = []

    def chk(name, value, need, ok):
        checks.append({"name": name, "value": value, "need": need, "ok": bool(ok)})

    chk("歷史天數", len(hist), f">={c['avg_days']}", len(hist) >= c["avg_days"])
    vols = [h["volume"] for h in hist]
    ratio = q["volume"] / (sum(vols) / len(vols)) if vols and sum(vols) > 0 else None
    amps = [(h["high"] - h["low"]) / h["prev_close"] * 100 for h in hist if h.get("prev_close")]
    amp5 = sum(amps) / len(amps) if amps else None
    pc = q.get("prev_close")
    chg = (q["close"] - pc) / pc * 100 if pc else None
    chk("成交金額", q["value"], f">={c['turnover_min']:.0f}", q["value"] >= c["turnover_min"])
    chk("量能倍數", None if ratio is None else round(ratio, 2), f">={c['vol_ratio_min']}",
        ratio is not None and ratio >= c["vol_ratio_min"])
    chk("5日平均振幅%", None if amp5 is None else round(amp5, 2), f">={c['amp5_min']}",
        amp5 is not None and amp5 >= c["amp5_min"])
    chk("非處置/注意", ",".join(excl_by) or "不在名單", "不在名單", not excl_by)
    dv, dok = dt_check(ext)
    chk("可現股當沖", dv, "可", dok)
    chk("昨日未跌停", None if chg is None else round(chg, 2), f">{c['limit_down_pct']}",
        chg is None or chg > c["limit_down_pct"])
    lc = {**LONG_DEFAULT, **cfg.get("long", {})}
    rng = q["high"] - q["low"]
    pos = (q["close"] - q["low"]) / rng if rng > 0 else None
    chk("昨日收強", None if chg is None else round(chg, 2), f">={lc['chg_min']}", chg is not None and chg >= lc["chg_min"])
    chk("昨日收在高檔", None if pos is None else round(pos, 2), f">={lc['close_pos_min']}", pos is not None and pos >= lc["close_pos_min"])
    entry = round(q["high"] + tick(q["high"]), 2)                      # 昨高上方一檔
    low_stop = round_down(q["low"] - tick(q["low"]))                    # 昨低下方一檔
    if p.get("stop_amp") and amp5:   # 依波動度：停損／目標＝進場 ∓／± 係數 × 5日平均振幅（不會被正常震盪洗掉）
        stop = round_down(entry * (1 - p["stop_amp"] * amp5 / 100))
        target = round_down(min(entry * (1 + p["target_amp"] * amp5 / 100), q["close"] * 1.1))
    else:
        lo, hi = p["low_stop_band"]
        stop = low_stop if entry * lo <= low_stop <= entry * hi else round_down(entry * (1 - p["stop_pct"]))
        swing = max([h["high"] for h in hist] + [q["high"]])                # 前波高點
        target = round_down(min(max(swing, entry * (1 + p["target_min_pct"])), entry * (1 + p["target_max_pct"])))
    valid = 0 < stop < entry < target
    rr = (target - entry) / (entry - stop) if valid else None
    chk("三條價格可計算", f"{entry}/{stop}/{target}", "停損<進場<目標", valid)
    lim = q["close"] * 1.1   # 隔天漲停價（約）
    chk("進場離漲停夠遠", f"{(lim / entry - 1) * 100:.1f}%", f">={LIMIT_GAP * 100:.0f}%", entry <= lim * (1 - LIMIT_GAP))
    chk("風報比", None if rr is None else round(rr, 2), f">={p['rr_min']}", rr is not None and rr >= p["rr_min"])
    return {"code": q["code"], "name": q["name"], "market": q["market"], "checks": checks,
            "m": {"ratio": ratio, "amp5": amp5, "chg": chg, "entry": entry, "stop": stop, "target": target,
                  "rr": rr, "value": q["value"], "close": q["close"]}}


def open_range(close, cfg):
    """開盤濾網：開盤價要在昨收 ×(1+a%)～×(1+b%) 之間才進場（回測：平盤～+3% 表現最好）。"""
    g = {**LONG_DEFAULT, **cfg.get("long", {})}.get("open_gap")
    if not g:
        return {}
    return {"prevClose": close, "openMin": round_up(close * (1 + g[0] / 100)), "openMax": round_down(close * (1 + g[1] / 100))}


def round_up(p):
    t = tick(p)
    return round(math.ceil(p / t - 1e-9) * t, 2)


# ---------- 做空（先賣後買）：把做多規則鏡像過來 ----------
SHORT_DEFAULT = {"enabled": True, "chg_max": -1.0, "close_pos_max": 0.4, "stop_pct": 0.02,
                 "high_stop_band": [1.02, 1.03], "target_min_pct": 0.03, "target_max_pct": 0.05,
                 "rr_min": 1.0, "max_picks": 5,
                 "vol_ratio_min": 1.5, "amp5_min": 2.5, "turnover_min": 100000000,
                 "pat_big_up": 4.0, "pat_flat_max": 2.0, "pat_flat_pos": 0.55, "pat_fake_pos": 0.5}
SHORT_CHECKS = ["歷史天數", "成交金額", "量能倍數", "5日平均振幅%", "非處置/注意", "可先賣後買當沖", "轉弱型態",
                "昨日漲幅未逾8%", "昨日未跌停", "三條價格可計算", "進場離跌停夠遠", "風報比"]
SHORT_BASE = ["歷史天數", "成交金額", "量能倍數", "5日平均振幅%", "轉弱型態"]
SHORT_LOOK = 20      # 假突破看前 20 日高點
SHORT_PAT = {"big_up": 5.0, "flat_max": 1.5, "flat_pos": 0.5, "fake_pos": 0.4, "chase_max": 8.0}


def weak_pattern(q, hist, chg, pos, sc, look=None):
    """做空的三種轉弱型態，回傳名稱（沒有就 None）：
    收弱＝收跌達 chg_max 且收在低檔；放量不漲＝前一天大漲、昨天量更大卻漲不多且收在下半段；
    假突破＝盤中過前 20 日高點、收盤又跌回高點下方且收在下段（上影線長）。門檻在 short 設定可調。"""
    if chg is not None and chg <= sc["chg_max"] and pos is not None and pos <= sc["close_pos_max"]:
        return "收弱"
    if hist and chg is not None and pos is not None:
        p = hist[-1]
        pchg = (p["close"] - p["prev_close"]) / p["prev_close"] * 100 if p.get("prev_close") else None
        if pchg is not None and pchg >= sc.get("pat_big_up", SHORT_PAT["big_up"]) and q["volume"] >= p["volume"] \
                and chg <= sc.get("pat_flat_max", SHORT_PAT["flat_max"]) and pos <= sc.get("pat_flat_pos", SHORT_PAT["flat_pos"]):
            return "放量不漲"
    look = look if look is not None else hist
    if len(look) >= SHORT_LOOK and pos is not None:
        h20 = max(h["high"] for h in look[-SHORT_LOOK:])
        if q["high"] > h20 and q["close"] < h20 and pos <= sc.get("pat_fake_pos", SHORT_PAT["fake_pos"]):
            return "假突破"
    return None


def short_cfg(cfg):
    return {**SHORT_DEFAULT, **cfg.get("short", {})}


def short_plan(q, hist, sc):
    """進場＝昨低下方一檔；停損＝昨高上方一檔（落在進場價 +2%～+3% 內才用）否則 +2%；目標＝前波低點限制在 -3%～-5%。"""
    entry = round(q["low"] - tick(q["low"]), 2)
    high_stop = round_up(q["high"] + tick(q["high"]))
    lo, hi = sc["high_stop_band"]
    stop = high_stop if entry * lo <= high_stop <= entry * hi else round_up(entry * (1 + sc["stop_pct"]))
    swing = min([h["low"] for h in hist] + [q["low"]])
    target = round_up(max(min(swing, entry * (1 - sc["target_min_pct"])), entry * (1 - sc["target_max_pct"])))
    valid = 0 < target < entry < stop
    rr = (entry - target) / (stop - entry) if valid else None
    return entry, stop, target, valid, rr


def evaluate_short(cfg, q, hist, excl_by, ext=None, look=None):
    c, sc = cfg["criteria"], short_cfg(cfg)
    checks = []

    def chk(name, value, need, ok):
        checks.append({"name": name, "value": value, "need": need, "ok": bool(ok)})

    chk("歷史天數", len(hist), f">={c['avg_days']}", len(hist) >= c["avg_days"])
    vols = [h["volume"] for h in hist]
    ratio = q["volume"] / (sum(vols) / len(vols)) if vols and sum(vols) > 0 else None
    amps = [(h["high"] - h["low"]) / h["prev_close"] * 100 for h in hist if h.get("prev_close")]
    amp5 = sum(amps) / len(amps) if amps else None
    pc = q.get("prev_close")
    chg = (q["close"] - pc) / pc * 100 if pc else None
    rng = q["high"] - q["low"]
    pos = (q["close"] - q["low"]) / rng if rng > 0 else None
    tmin = sc.get("turnover_min", c["turnover_min"])
    vmin = sc.get("vol_ratio_min", c["vol_ratio_min"])
    amin = sc.get("amp5_min", c["amp5_min"])
    chk("成交金額", q["value"], f">={tmin:.0f}", q["value"] >= tmin)
    chk("量能倍數", None if ratio is None else round(ratio, 2), f">={vmin}",
        ratio is not None and ratio >= vmin)
    chk("5日平均振幅%", None if amp5 is None else round(amp5, 2), f">={amin}",
        amp5 is not None and amp5 >= amin)
    chk("非處置/注意", ",".join(excl_by) or "不在名單", "不在名單", not excl_by)
    dv, dok = dt_check(ext, short=True)
    chk("可先賣後買當沖", dv, "可", dok)
    pat = weak_pattern(q, hist, chg, pos, sc, look)
    chk("轉弱型態", pat or f"漲跌{chg if chg is None else round(chg, 2)}%／收盤位置{pos if pos is None else round(pos, 2)}",
        "收弱／放量不漲／假突破", pat)
    chk("昨日漲幅未逾8%", None if chg is None else round(chg, 2), f"<{SHORT_PAT['chase_max']}", chg is None or chg < SHORT_PAT["chase_max"])
    chk("昨日未跌停", None if chg is None else round(chg, 2), f">{c['limit_down_pct']}",
        chg is None or chg > c["limit_down_pct"])
    entry, stop, target, valid, rr = short_plan(q, hist, sc)
    chk("三條價格可計算", f"{entry}/{stop}/{target}", "目標<進場<停損", valid)
    lim = q["close"] * 0.9   # 隔天跌停價（約）
    chk("進場離跌停夠遠", f"{(1 - lim / entry) * 100:.1f}%", f">={LIMIT_GAP * 100:.0f}%", entry >= lim / (1 - LIMIT_GAP))
    chk("風報比", None if rr is None else round(rr, 2), f">={sc['rr_min']}", rr is not None and rr >= sc["rr_min"])
    return {"code": q["code"], "name": q["name"], "market": q["market"], "checks": checks,
            "m": {"ratio": ratio, "amp5": amp5, "chg": chg, "entry": entry, "stop": stop, "target": target,
                  "rr": rr, "value": q["value"], "close": q["close"], "pat": pat}}


def run_screen_short(cfg, snaps, excl, sectors, trade_date, ext=None):
    c, sc = cfg["criteria"], short_cfg(cfg)
    latest, hist_snaps = snaps[-1], snaps[-(c["avg_days"] + 1):-1]
    evals = {}
    for code, q in latest["quotes"].items():
        hist = [s["quotes"][code] for s in hist_snaps if code in s["quotes"]]
        look = [s["quotes"][code] for s in snaps[-(SHORT_LOOK + 1):-1] if code in s["quotes"]]
        evals[code] = evaluate_short(cfg, q, hist, excluded_by(excl, code), (ext or {}).get(code), look)
    cluster = Counter(sectors.get(code) for code, e in evals.items()
                      if all(ch["ok"] for ch in e["checks"] if ch["name"] in SHORT_BASE) and sectors.get(code))
    funnel = [("全市場（普通股）", len(evals))]
    alive = set(evals)
    for name in SHORT_CHECKS:
        alive = {k for k in alive if all(ch["ok"] for ch in evals[k]["checks"] if ch["name"] == name)}
        funnel.append((f"通過：{name}", len(alive)))
    inst = latest.get("inst") or {}
    picks = []
    for code in alive:
        m = evals[code]["m"]
        q, sec = latest["quotes"][code], sectors.get(code, "")
        i = inst.get(code, {})
        tags = []
        if sec and cluster[sec] >= c["cluster_min"]:
            tags.append("族群同弱")
        if i.get("foreign", 0) < 0:
            tags.append("外資賣超")
        if i.get("trust", 0) < 0:
            tags.append("投信賣超")
        if m["ratio"] >= 5:
            tags.append("爆量")
        tags.insert(0, m["pat"])
        cl = [s["quotes"][code]["close"] for s in snaps[-10:] if code in s["quotes"]]
        if len(cl) >= 10 and cl[-1] < sum(cl[-5:]) / 5 < sum(cl) / 10:
            tags.append("均線轉弱")                                   # 收盤 < 5 日線 < 10 日線
        score = (2.0 if "族群同弱" in tags else 0) + (1.5 if ("外資賣超" in tags or "投信賣超" in tags) else 0) \
            + (1.0 if m["pat"] in ("放量不漲", "假突破") else 0) + (0.5 if "均線轉弱" in tags else 0) \
            + min(m["ratio"], 10) / 10 + min(m["amp5"], 8) / 16
        _chg = m["chg"] or 0.0   # 假突破型態不要求 chg，快照缺 prev_close 時可能是 None
        word = {"收弱": f"收跌{abs(_chg):.1f}%", "放量不漲": f"前日大漲後放量不漲（{_chg:+.1f}%）",
                "假突破": f"假突破 20 日高後收回（{_chg:+.1f}%）"}[m["pat"]]
        reason = f"{word}、量{m['ratio']:.1f}倍、成交{m['value'] / 1e8:.1f}億" + \
                 (f"、{sec}同族群{cluster[sec]}檔轉弱" if "族群同弱" in tags else "") + \
                 ("、外資賣超" if "外資賣超" in tags else "") + ("、投信賣超" if "投信賣超" in tags else "")
        picks.append({"score": score, "side": "short", "market": q["market"], "symbol": code, "name": q["name"],
                      "tradeDate": trade_date, "entryPrice": m["entry"], "stopPrice": m["stop"],
                      "targetPrice": m["target"], "riskReward": round(m["rr"], 2),
                      "volumeRatio": round(m["ratio"], 2), "changePct": None if m["chg"] is None else round(m["chg"], 2),
                      "turnoverYi": round(m["value"] / 1e8, 2), "amp5": round(m["amp5"], 2),
                      "sector": sec, "tags": tags, "reason": reason,
                      "posMax": pos_cap(q, [s["quotes"][code] for s in snaps[-(c["avg_days"] + 1):-1] if code in s["quotes"]])})
    picks.sort(key=lambda x: -x["score"])
    picks = picks[:sc["max_picks"]]
    for n, pk in enumerate(picks, 1):
        pk["rank"] = n
        del pk["score"]
    return {"picks": picks, "funnel": funnel, "cluster": dict(cluster)}


def excluded_by(excl, code):
    return [name for name, codes in excl.items() if codes and code in codes]


REV_HOT = 20  # 月營收年增 ≥ 20% 視為有基本面題材


def run_screen(cfg, snaps, excl, sectors, trade_date, ext=None):
    c = cfg["criteria"]
    latest, hist_snaps = snaps[-1], snaps[-(c["avg_days"] + 1):-1]
    evals = {}
    for code, q in latest["quotes"].items():
        hist = [s["quotes"][code] for s in hist_snaps if code in s["quotes"]]
        evals[code] = evaluate(cfg, q, hist, excluded_by(excl, code), (ext or {}).get(code))
    ok_names = lambda e, names: all(ch["ok"] for ch in e["checks"] if ch["name"] in names)  # noqa: E731
    cluster = Counter(sectors.get(code) for code, e in evals.items()
                      if ok_names(e, BASE_CHECKS) and sectors.get(code))
    funnel = [("全市場（普通股）", len(evals))]
    alive = set(evals)
    for name in CHECK_ORDER:
        alive = {k for k in alive if all(ch["ok"] for ch in evals[k]["checks"] if ch["name"] == name)}
        funnel.append((f"通過：{name}", len(alive)))
    inst = latest.get("inst") or {}
    picks = []
    for code in alive:
        e, m = evals[code], evals[code]["m"]
        q, sec = latest["quotes"][code], sectors.get(code, "")
        i = inst.get(code, {})
        tags = []
        if sec and cluster[sec] >= c["cluster_min"]:
            tags.append("族群帶頭")
        if i.get("foreign", 0) > 0:
            tags.append("外資買超")
        if i.get("trust", 0) > 0:
            tags.append("投信買超")
        if m["ratio"] >= 5:
            tags.append("爆量")
        yoy = ((ext or {}).get(code) or {}).get("revYoY")
        if yoy is not None and yoy >= REV_HOT:
            tags.append("營收成長")
        if m["chg"] is not None and m["chg"] >= -c["limit_down_pct"]:
            tags.append("昨日漲停")
        w = {**LONG_DEFAULT, **cfg.get("long", {})}
        score = (w["w_sector"] if "族群帶頭" in tags else 0) + (w["w_inst"] if ("外資買超" in tags or "投信買超" in tags) else 0) \
            + (w["w_rev"] if "營收成長" in tags else 0) + min(m["ratio"], 10) / 10 + min(m["amp5"], 8) / 16
        reason = f"量{m['ratio']:.1f}倍、成交{m['value'] / 1e8:.1f}億、5日振幅{m['amp5']:.1f}%" + \
                 (f"、{sec}同族群{cluster[sec]}檔發動" if "族群帶頭" in tags else "") + \
                 ("、外資買超" if "外資買超" in tags else "") + ("、投信買超" if "投信買超" in tags else "") + \
                 (f"、月營收年增{yoy:.0f}%" if "營收成長" in tags else "") + \
                 ("、昨日漲停（隔天常跳空，開高不追）" if "昨日漲停" in tags else "")
        picks.append({"score": score, "market": q["market"], "symbol": code, "name": q["name"],
                      "tradeDate": trade_date, "entryPrice": m["entry"], "stopPrice": m["stop"],
                      "targetPrice": m["target"], "riskReward": round(m["rr"], 2),
                      "volumeRatio": round(m["ratio"], 2),
                      "changePct": None if m["chg"] is None else round(m["chg"], 2),
                      "turnoverYi": round(m["value"] / 1e8, 2), "amp5": round(m["amp5"], 2),
                      "sector": sec, "tags": tags, "reason": reason,
                      "posMax": pos_cap(q, [s["quotes"][code] for s in hist_snaps if code in s["quotes"]]),
                      **open_range(q["close"], cfg)})
        if "openMax" in picks[-1]:   # 開盤 ≥ 進場價屬跳空不追，所以實際能做的開盤上限是進場價下一檔
            picks[-1]["openHi"] = min(picks[-1]["openMax"], round(m["entry"] - tick(m["entry"] * 0.9999), 2))
    picks.sort(key=lambda x: -x["score"])
    picks = picks[:c["max_picks"]]
    for n, pk in enumerate(picks, 1):
        pk["rank"] = n
        del pk["score"]
    shorts = run_screen_short(cfg, snaps, excl, sectors, trade_date, ext) if short_cfg(cfg)["enabled"] else None
    return {"picks": picks, "funnel": funnel, "evals": evals, "latest_date": latest["date"],
            "universe": len(evals), "cluster": dict(cluster), "shorts": shorts,
            "gap": gap_universe(cfg, snaps, excl, ext)}


GAP_DEFAULT = {"enabled": True, "long_enabled": False, "long_gap": -7.0, "long_floor": -9.5, "short_enabled": True, "short_min": 7.0, "short_max": 9.5,
               "price_min": 10.0, "value20_min": 200000000, "max_per_side": 5}


def gap_cfg(cfg):
    return {**GAP_DEFAULT, **(cfg or {}).get("gap", {})}


def gap_universe(cfg, snaps, excl=None, ext=None):
    """開盤跳空選股的候選池（主要策略）：開盤價要到 09:00 才知道，盤前只列出流動性夠、可當沖的股票與門檻。
    開盤比昨收跌 7%～9.5%（開在跌停的不做：常整天鎖死、收盤賣不掉）→ 開盤買、收盤賣。
    做空（主要）：開盤漲 7%～9.5% → 開盤賣、收盤買回（3 年回測悲觀每筆約 −0.6%：收盤常鎖漲停買不回）。
    開盤跌 7%～9.5% 買進預設停用（long_enabled；做多用舊候選名單）。"""
    gc = gap_cfg(cfg)
    if not gc["enabled"] or not snaps:
        return None
    latest, hist = snaps[-1], snaps[-21:-1]
    uni = []
    for code, q in latest["quotes"].items():
        c = q.get("close")
        if not c or c < gc["price_min"] or excluded_by(excl or {}, code):
            continue
        vals = [s["quotes"][code].get("value") or 0 for s in hist if code in s["quotes"]] + [q.get("value") or 0]
        if len(vals) < 10 or sum(vals) / len(vals) < gc["value20_min"]:
            continue
        e = (ext or {}).get(code)
        if not dt_check(e)[1]:
            continue
        uni.append({"symbol": code, "name": q["name"], "market": q["market"], "prevClose": c,
                    "canShort": dt_check(e, short=True)[1]})
    uni.sort(key=lambda x: x["symbol"])
    return {"rules": {k: gc[k] for k in ("long_enabled", "long_gap", "long_floor", "short_enabled", "short_min", "short_max", "max_per_side")},
            "universe": uni}


def gap_picks(gap, quotes):
    """依開盤價從候選池挑出當天的跳空單：quotes={代號: {open: ...}}。做多＝跌最深的先，做空＝漲最多的先，各取 max_per_side。"""
    if not gap:
        return [], []
    r = gap["rules"]
    longs, shorts = [], []
    for u in gap["universe"]:
        o = (quotes.get(u["symbol"]) or {}).get("open")
        if not isinstance(o, (int, float)) or o <= 0:
            continue
        g = (o / u["prevClose"] - 1) * 100
        row = {**u, "open": o, "gap": round(g, 2)}
        if r.get("long_enabled", True) and r.get("long_floor", -100) < g <= r["long_gap"]:
            longs.append({**row, "side": "long"})
        elif r.get("short_enabled", True) and r["short_min"] <= g < r["short_max"] and u.get("canShort", True):
            shorts.append({**row, "side": "short"})
    longs.sort(key=lambda x: x["gap"])
    shorts.sort(key=lambda x: -x["gap"])
    n = r["max_per_side"]
    return longs[:n], shorts[:n]


def explain(cfg, code, snaps, excl, sectors, ext=None):
    """為什麼某檔沒入選？逐條列出數值與門檻。"""
    latest = snaps[-1]
    q = latest["quotes"].get(code)
    if not q:
        return f"{code} 不在 {latest['date']} 的快照裡（可能不是 4 碼普通股、當日沒成交，或快照缺這檔）"
    hist = [s["quotes"][code] for s in snaps[-(cfg["criteria"]["avg_days"] + 1):-1] if code in s["quotes"]]
    x = (ext or {}).get(code)
    e = evaluate(cfg, q, hist, excluded_by(excl, code), x)
    lines = [f"{code} {q['name']}（{q['market']}，資料日 {latest['date']}，族群 {sectors.get(code, '未知')}）"]
    for ch in e["checks"]:
        lines.append(f"  {'✅' if ch['ok'] else '❌'} {ch['name']}: {ch['value']}  （門檻 {ch['need']}）")
    lines.append("  → 入選" if all(ch["ok"] for ch in e["checks"]) else "  → 未入選（看上面第一個 ❌）")
    look = [s["quotes"][code] for s in snaps[-(SHORT_LOOK + 1):-1] if code in s["quotes"]]
    es = evaluate_short(cfg, q, hist, excluded_by(excl, code), x, look)
    lines.append("  【做空】")
    for ch in es["checks"]:
        lines.append(f"  {'✅' if ch['ok'] else '❌'} {ch['name']}: {ch['value']}  （門檻 {ch['need']}）")
    lines.append("  → 做空入選" if all(ch["ok"] for ch in es["checks"]) else "  → 做空未入選")
    return "\n".join(lines)
