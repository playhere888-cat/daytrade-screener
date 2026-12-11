"""大盤預估：美股隔夜訊號＋台指夜盤＋費波納契＋波浪理論（自動判讀）。

- 美股：stooq 日 CSV（^SPX/^NDQ/^SOX/^VIX/TSM ADR），取最近兩個收盤算隔夜漲跌。
- 加權指數歷史：證交所 FMTQIK 月資料（收盤），快取在 data/taiex_hist.json，增量補當月。
- 費波：對最近一個完整推動波（或最大波段）算回檔 23.6/38.2/50/61.8/78.6 與延伸 127.2/161.8。
- 波浪：5% zigzag 轉折點找五波推動（規則檢查＋費波比率評分），之後接 ABC 修正與 C 波目標。
  自動數浪是啟發式判讀，不是預言：輸出會標示失效價位，網頁上也註明僅供參考。
- 綜合偏向：美股隔夜合成（費半權重高，台股電子權重重）＋台指夜盤漲跌＋波浪位置 → 偏多/中性/偏空。
"""
import csv
import io
import json
import os
from datetime import date, datetime

from . import sources as S
from .debug import TZ, die

US_SYMBOLS = [("^GSPC", "^SPX", "S&P 500"), ("^IXIC", "^NDQ", "Nasdaq"), ("^SOX", "^SOX", "費半"),
              ("^VIX", "^VIX", "VIX"), ("TSM", "TSM.US", "台積電ADR")]
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=10d&interval=1d"
STOOQ = "https://stooq.com/q/d/l/?s={sym}&i=d"
FMTQIK = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={yyyymm}01&response=json"
RETR = [0.236, 0.382, 0.5, 0.618, 0.786]
EXT = [1.272, 1.618, 2.618]


# ---------- 資料抓取 ----------

def _get_text(st, url, cfg):
    raw = S.http_get(st, url, cfg)
    return raw.decode("utf-8", "replace")


def _us_closes(st, cfg, ysym, ssym):
    """一檔美股的 [(date, close)]：Yahoo chart 優先，stooq CSV 備援（stooq 有時回 JS 驗證頁）。"""
    import urllib.parse
    obj = S.get_json(st, YAHOO.format(sym=urllib.parse.quote(ysym, safe="")), cfg)
    res = (obj.get("chart", {}).get("result") or [None])[0] if isinstance(obj, dict) else None
    if res:
        ts = res.get("timestamp") or []
        cl = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        rows = [(datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d"), c) for t, c in zip(ts, cl) if c]
        if len(rows) >= 2:
            return rows
    txt = _get_text(st, STOOQ.format(sym=ssym.lower()), cfg)
    rows = [(r["Date"], float(r["Close"])) for r in csv.DictReader(io.StringIO(txt)) if r.get("Close")]
    return rows


def fetch_us(run, cfg):
    """美股隔夜：每檔取最近兩個收盤。回傳 {sym: {name, date, close, chg, chg5}}，失敗的檔跳過。"""
    out = {}
    with run.step("outlook:us") as st:
        for ysym, ssym, name in US_SYMBOLS:
            try:
                rows = _us_closes(st, cfg, ysym, ssym)
                if len(rows) < 2:
                    st.warn(f"{name} 資料不足（{len(rows)} 筆）")
                    continue
                (d, c), (_, p) = rows[-1], rows[-2]
                c5 = rows[-6][1] if len(rows) >= 6 else None
                out[ssym] = {"name": name, "date": d, "close": c,
                             "chg": round((c / p - 1) * 100, 2),
                             "chg5": round((c / c5 - 1) * 100, 2) if c5 else None}
            except Exception as ex:  # noqa: BLE001 單檔失敗不擋整份預估
                st.warn(f"{name} 抓取失敗：{ex}")
        if not out:
            die(st, "美股資料全部抓不到", "Yahoo/stooq 都失敗（可能擋雲端 IP）；大盤預估會缺美股訊號")
        st.info("檔數", len(out))
    return out


def _fmtqik_month(st, cfg, yyyymm):
    obj = S.get_json(st, FMTQIK.format(yyyymm=yyyymm), cfg)
    if not isinstance(obj, dict) or obj.get("stat") != "OK":
        return []
    out = []
    for r in obj.get("data", []):
        try:
            y, m, d = r[0].split("/")
            out.append((f"{int(y) + 1911}-{m}-{d}", float(r[4].replace(",", ""))))
        except (ValueError, IndexError):
            continue
    return out


def fetch_taiex(run, cfg, path="data/taiex_hist.json", months=25):
    """加權指數日收盤歷史（快取＋增量）：快取缺的月份才抓，永遠重抓當月與上月（補最新交易日）。"""
    hist = {}
    if os.path.exists(path):
        try:
            hist = {d: c for d, c in json.load(open(path, encoding="utf-8"))}
        except (ValueError, OSError):
            hist = {}
    today = datetime.now(TZ).date()
    want = []
    y, m = today.year, today.month
    for _ in range(months):
        want.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    with run.step("outlook:taiex") as st:
        fetched = 0
        for i, ym in enumerate(want):
            have = any(d.startswith(f"{ym[:4]}-{ym[4:]}") for d in hist)
            if have and i >= 2:
                continue
            rows = _fmtqik_month(st, cfg, ym)
            if rows:
                fetched += 1
                hist.update(rows)
        if not hist:
            die(st, "加權指數歷史抓不到", "FMTQIK 端點異常；大盤預估停用")
        st.info("月份補抓", fetched)
        st.info("交易日數", len(hist))
    rows = sorted(hist.items())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    return rows


# ---------- 費波 / 波浪 ----------

def zigzag(closes, pct=0.05):
    """百分比 zigzag：回傳轉折點 index 清單（首尾含目前極值端點）。"""
    if len(closes) < 2:
        return list(range(len(closes)))
    piv, ext, trend = [0], 0, 0
    for i in range(1, len(closes)):
        if trend == 1:
            if closes[i] > closes[ext]:
                ext = i
            elif closes[i] <= closes[ext] * (1 - pct):
                piv.append(ext)
                trend, ext = -1, i
        elif trend == -1:
            if closes[i] < closes[ext]:
                ext = i
            elif closes[i] >= closes[ext] * (1 + pct):
                piv.append(ext)
                trend, ext = 1, i
        else:
            if closes[i] >= closes[ext] * (1 + pct):
                trend, ext = 1, i
            elif closes[i] <= closes[ext] * (1 - pct):
                trend, ext = -1, i
    piv.append(ext)
    return piv


def _close_to(x, targets, tol=0.35):
    """x 與任一費波比率的接近程度 0~1（越接近 1 越高）。"""
    return max(0.0, 1 - min(abs(x - t) for t in targets) / tol)


def _impulse_score(p):
    """p = 6 個轉折價（P0..P5）。回傳 (分數, 明細)；違反硬規則回 (None, 原因)。方向由 P5>P0 決定。"""
    up = p[5] > p[0]
    s = 1 if up else -1
    w1, w2, w3, w4, w5 = (s * (p[i + 1] - p[i]) for i in range(5))
    if min(w1, w3, w5) <= 0 or w2 >= 0 or w4 >= 0:
        return None, "方向不一致"
    if s * (p[2] - p[0]) <= 0:
        return None, "第2波跌破起點"
    if w3 < w1 and w3 < w5:
        return None, "第3波最短"
    if s * (p[4] - p[1]) <= 0:
        return None, "第4波與第1波重疊"
    score = (_close_to(-w2 / w1, [0.382, 0.5, 0.618])
             + _close_to(w3 / w1, [1.618, 2.618, 1.0])
             + _close_to(-w4 / w3, [0.236, 0.382, 0.5])
             + _close_to(w5 / w1, [0.618, 1.0, 1.618])) / 4
    return score, {"w2_retr": round(-w2 / w1, 3), "w3_w1": round(w3 / w1, 3),
                   "w4_retr": round(-w4 / w3, 3), "w5_w1": round(w5 / w1, 3), "up": up}


def wave_count(dates, closes, pcts=(0.03, 0.05, 0.08, 0.12)):
    """多尺度找最佳五波推動＋其後 ABC（波浪是碎形的：主浪在小尺度下會被子浪切碎，
    要在多個 zigzag 尺度都找，再用幅度與新近程度挑「現在這一段」的主浪）。
    回傳 dict（找不到合格推動波時 impulse=None，改用最大波段做費波）。"""
    cands = []
    for pct in pcts:
        piv = zigzag(closes, pct)
        P = [closes[i] for i in piv]
        for k in range(len(P) - 5):
            score, info = _impulse_score(P[k:k + 6])
            if score is not None:
                cands.append((pct, piv, P, k, score, info))
    piv = zigzag(closes, 0.05)
    P = [closes[i] for i in piv]
    best = None
    if cands:
        max_amp = max(abs(P_[k + 5] - P_[k]) for _, _, P_, k, _, _ in cands) or 1
        n = len(closes)
        for pct, piv_, P_, k, score, info in cands:
            amp_n = abs(P_[k + 5] - P_[k]) / max_amp
            recency = piv_[k + 5] / n
            total = score * 0.55 + amp_n * 0.3 + recency * 0.15
            if best is None or total > best[0]:
                best = (total, score, k, info, piv_, P_, pct)
        _, score, k, info, piv, P, pct_used = best
        best = (score, abs(P[k + 5] - P[k]), k, info)
    else:
        pct_used = 0.05
    out = {"pivots": [{"i": int(i), "date": dates[i], "price": closes[i]} for i in piv],
           "impulse": None, "correction": None}
    if best is None:
        return out
    score, _, k, info = best
    labels = ["0", "1", "2", "3", "4", "5"]
    pts = [{"label": labels[j], "date": dates[piv[k + j]], "price": P[k + j]} for j in range(6)]
    out["impulse"] = {"points": pts, "score": round(score, 2), "up": info["up"], "ratios": info,
                      "zigzag_pct": pct_used,
                      "invalid_below": P[k] if info["up"] else None,
                      "invalid_above": None if info["up"] else P[k]}
    # ABC：推動波結束後的轉折
    rest = list(range(k + 5, len(P)))
    if len(rest) >= 2:
        s = 1 if info["up"] else -1
        a_len = s * (P[k + 5] - P[k + 6]) if len(rest) >= 2 else None
        corr = {"a_end": {"date": dates[piv[k + 6]], "price": P[k + 6]}, "b_end": None, "c_targets": []}
        if len(rest) >= 3:
            b = P[k + 7]
            retr = s * (b - P[k + 6]) / a_len if a_len else None
            corr["b_end"] = {"date": dates[piv[k + 7]], "price": b,
                             "retr": round(retr, 3) if retr is not None else None}
            if retr is not None and retr > 1.0:
                corr["note"] = "B 波已超越推動波終點，ABC 修正不成立（可能已展開新推動）"
            else:
                corr["c_targets"] = [{"ratio": r, "price": round(b - s * a_len * r, 2)} for r in (0.618, 1.0, 1.618)]
        if len(rest) >= 4:
            corr["c_end"] = {"date": dates[piv[k + 8]], "price": P[k + 8]}
        out["correction"] = corr
    return out


def fib_block(lo, hi, cur):
    """lo→hi 波段的回檔/延伸價位與目前位置。"""
    rng = hi - lo
    retr = [{"ratio": r, "price": round(hi - rng * r, 2)} for r in RETR]
    ext = [{"ratio": r, "price": round(lo + rng * r, 2)} for r in EXT]
    pos = (cur - lo) / rng if rng else None
    near = min(retr, key=lambda x: abs(x["price"] - cur)) if retr else None
    return {"lo": lo, "hi": hi, "retr": retr, "ext": ext,
            "pos_pct": round(pos * 100, 1) if pos is not None else None,
            "nearest_retr": near}


def bias_score(us, night_chg, wave):
    """綜合偏向分數 -100~100：美股隔夜（費半/那指權重高）＋台指夜盤＋波浪位置。"""
    parts, notes = [], []
    w = {"^SPX": 0.25, "^NDQ": 0.3, "^SOX": 0.35, "TSM.US": 0.1}
    us_score, wsum = 0.0, 0.0
    for sym, wt in w.items():
        if sym in us:
            us_score += wt * max(-3.0, min(3.0, us[sym]["chg"]))
            wsum += wt
    if wsum:
        us_score = us_score / wsum / 3 * 50
        parts.append(us_score)
        notes.append(f"美股隔夜合成 {us_score:+.0f}")
    if "^VIX" in us:
        v = max(-25.0, min(25.0, -us["^VIX"]["chg"] * 0.8))
        parts.append(v)
        notes.append(f"VIX {us['^VIX']['chg']:+.1f}%")
    if night_chg is not None:
        n = max(-30.0, min(30.0, night_chg * 12))
        parts.append(n)
        notes.append(f"台指夜盤 {night_chg:+.2f}%")
    if wave and wave.get("correction"):
        parts.append(-15 if wave["impulse"]["up"] else 15)
        notes.append("波浪：推動後修正中" if wave["impulse"]["up"] else "波浪：下跌推動後反彈修正中")
    score = round(max(-100.0, min(100.0, sum(parts))), 1)
    label = ("偏多" if score >= 30 else "中性偏多" if score >= 10 else
             "偏空" if score <= -30 else "中性偏空" if score <= -10 else "中性")
    return score, label, notes


def pick_cap(score, cfg):
    """偏向分數→做多候選上限。回傳 (cap 或 None, 說明)。tiers: [[門檻, 上限], ...] 由嚴到寬。

    依據（近兩年 499 日對照）：費半隔夜跌逾 2% 時台股隔日平均 −1.55%、81% 收跌，
    做多候選在這種日子多半開盤就跌破停損；分數越偏空、留的檔數越少，只留排名最前面的。
    """
    f = cfg.get("outlook_filter") or {}
    if not f.get("enabled", True) or score is None:
        return None, ""
    for thr, cap in sorted(f.get("tiers", [[-80, 2], [-50, 4], [-30, 6]])):
        if score <= thr:
            return cap, f"大盤預估偏空（{score:+.0f}），做多候選上限 {cap} 檔"
    return None, ""


def build_outlook(run, cfg, night_chg=None):
    """組出大盤預估 dict（寫入 data/outlook.json 由呼叫端負責）。"""
    us = fetch_us(run, cfg)
    rows = fetch_taiex(run, cfg)
    dates = [d for d, _ in rows]
    closes = [c for _, c in rows]
    cur, prev = closes[-1], closes[-2]
    wave = wave_count(dates, closes)
    if wave["impulse"]:
        p0, p5 = wave["impulse"]["points"][0]["price"], wave["impulse"]["points"][5]["price"]
        lo, hi = (p0, p5) if wave["impulse"]["up"] else (p5, p0)
        fib_src = f"推動波 {wave['impulse']['points'][0]['date']} → {wave['impulse']['points'][5]['date']}"
    else:
        lo, hi = min(closes), max(closes)
        fib_src = "近兩年最大波段（未找到合格五波）"
    fib = fib_block(lo, hi, cur)
    fib["source"] = fib_src
    score, label, notes = bias_score(us, night_chg, wave)
    # 支撐/壓力：費波回檔位＋C 波目標＋近期轉折
    levels = sorted({x["price"] for x in fib["retr"]} |
                    {x["price"] for x in (wave["correction"] or {}).get("c_targets", [])})
    support = [x for x in levels if x < cur][-3:]
    resistance = [x for x in levels if x > cur][:3]
    state, scenarios = _state_text(cur, wave, fib, support, resistance)
    # 圖表序列要涵蓋推動波起點，浪標籤 0 才畫得出來（至少 250 天）
    start = max(0, len(dates) - 250)
    if wave["impulse"]:
        d0 = wave["impulse"]["points"][0]["date"]
        if d0 in dates:
            start = min(start, dates.index(d0))
    return {
        "date": dates[-1], "updated": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"),
        "taiex": {"close": cur, "chg": round((cur / prev - 1) * 100, 2)},
        "us": us, "night_chg": night_chg,
        "bias": {"score": score, "label": label, "notes": notes},
        "fib": fib, "wave": wave, "state": state, "scenarios": scenarios,
        "levels": {"support": support, "resistance": resistance},
        "series": {"dates": dates[start:], "closes": closes[start:]},
    }


def _state_text(cur, wave, fib, support, resistance):
    """波浪現況一句話＋情境推演（守住/跌破關鍵位各看哪裡）。"""
    imp, corr = wave.get("impulse"), wave.get("correction")
    state = "未找到合格五波推動，以最大波段費波判讀"
    if imp:
        p5 = imp["points"][5]
        state = f"{'上升' if imp['up'] else '下跌'}五波已於 {p5['date']} 完成（{p5['price']:,.0f}，貼合度 {imp['score']}）"
        if corr:
            ce = corr.get("c_end")
            if ce:
                state += (f"；ABC 修正 C 波低點 {ce['price']:,.0f}（{ce['date']}），"
                          + (f"現價在其上方 {(cur / ce['price'] - 1) * 100:.1f}%，修正可能已結束或轉複雜修正"
                             if cur > ce["price"] else "現價已跌破 C 波低點，C 波延伸中"))
            elif corr.get("b_end"):
                state += "；ABC 修正 C 波進行中"
            else:
                state += "；A 波進行中"
    near = fib.get("nearest_retr")
    scenarios = []
    if near:
        scenarios.append(f"現價 {cur:,.0f} 最接近費波 {near['ratio']:.1%} 回檔位 {near['price']:,.0f}"
                         f"（推動波全段回檔 {100 - (fib['pos_pct'] or 0):.1f}%）")
    if support:
        scenarios.append(f"守住 {support[-1]:,.0f}：短線止穩，反彈先看 " +
                         (f"{resistance[0]:,.0f}" if resistance else "前高"))
        scenarios.append(f"跌破 {support[-1]:,.0f}：下看 " +
                         (f"{support[-2]:,.0f}" if len(support) > 1 else "推動波起點"))
    if corr and corr.get("c_targets"):
        t = corr["c_targets"]
        scenarios.append("C 波目標：" + "／".join(f"{x['ratio']}×A＝{x['price']:,.0f}" for x in t))
    return state, scenarios
