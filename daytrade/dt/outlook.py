"""大盤預估：美股隔夜訊號＋台指夜盤＋斐波那契納契＋波浪理論（自動判讀）。

- 美股：stooq 日 CSV（^SPX/^NDQ/^SOX/^VIX/TSM ADR），取最近兩個收盤算隔夜漲跌。
- 加權指數歷史：證交所 FMTQIK 月資料（收盤），快取在 data/taiex_hist.json，增量補當月。
- 斐波那契：對最近一個完整推動波（或最大波段）算回檔 23.6/38.2/50/61.8/78.6 與延伸 127.2/161.8。
- 波浪：5% zigzag 轉折點找五波推動（規則檢查＋斐波那契比率評分），之後接 ABC 修正與 C 波目標。
  自動數浪是啟發式判讀，不是預言：輸出會標示失效價位，網頁上也註明僅供參考。
- 綜合偏向：美股隔夜合成（費半權重高，台股電子權重重）＋台指夜盤漲跌＋波浪位置 → 偏多/中性/偏空。
"""
import csv
import io
import json
import os
import re
import time
from datetime import date, datetime, timedelta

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


# ---------- 斐波那契 / 波浪 ----------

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
    """x 與任一斐波那契比率的接近程度 0~1（越接近 1 越高）。"""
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
    回傳 dict（找不到合格推動波時 impulse=None，改用最大波段做斐波那契）。"""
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
    做多候選在這種日子多半開盤就跌破停損；分數越偏空、留的檔數越少，≤-80 直接不做多
    （126 日回測：歸零成本為零、收緊檔數全期間優於舊版；保留排序見 mode，預設 limgap）。
    """
    f = cfg.get("outlook_filter") or {}
    if not f.get("enabled", True) or score is None:
        return None, ""
    for thr, cap in sorted(f.get("tiers", [[-80, 2], [-50, 4], [-30, 6]])):
        if score <= thr:
            return cap, (f"大盤預估偏空（{score:+.0f}），今天不做多" if cap == 0 else f"大盤預估偏空（{score:+.0f}），做多候選上限 {cap} 檔")
    return None, ""


def scale_states(dates, closes, pcts=(0.03, 0.05, 0.08, 0.12)):
    """每個 zigzag 尺度各自的最佳五波方向與狀態（多尺度是否同向＝信心參考）。"""
    out = []
    for pct in pcts:
        piv = zigzag(closes, pct)
        P = [closes[i] for i in piv]
        best = None
        for k in range(len(P) - 5):
            score, info = _impulse_score(P[k:k + 6])
            if score is not None and (best is None or score > best[0]):
                best = (score, k, info)
        if best is None:
            out.append({"pct": pct, "found": False})
            continue
        score, k, info = best
        rest = len(P) - (k + 5)
        state = "推動進行中" if rest <= 1 else ("ABC 修正中" if rest <= 3 else "修正後段")
        out.append({"pct": pct, "found": True, "up": info["up"], "score": round(score, 2),
                    "p5_date": dates[piv[k + 5]], "p5": P[k + 5], "state": state})
    return out


def wave_forecast(cur, wave, scales):
    """波浪獨立預測：目前位置、下一浪目標、失效點、多尺度一致性。"""
    lines, targets = [], []
    imp, corr = wave.get("impulse"), wave.get("correction")
    agree = sum(1 for s in scales if s.get("found") and s.get("up") == (imp or {}).get("up"))
    found = sum(1 for s in scales if s.get("found"))
    if not imp:
        return {"lines": ["未找到合格五波推動，波浪預測暫停（改看斐波那契與偏向分數）。"],
                "targets": [], "agree": f"{agree}/{found} 尺度同向" if found else "無"}
    P = [p["price"] for p in imp["points"]]
    w1 = abs(P[1] - P[0])
    if corr and corr.get("c_end"):
        clow = corr["c_end"]["price"]
        lines.append(f"ABC 修正 C 波低點 {clow:,.0f}（{corr['c_end']['date']}）；現價高於 C 低 {(cur / clow - 1) * 100:.1f}%。")
        targets.append({"label": "新上升波第一目標（C低＋0.618×W1）", "price": round(clow + 0.618 * w1, 2)})
        targets.append({"label": "新上升波強勢目標（C低＋1.0×W1）", "price": round(clow + w1, 2)})
        if corr.get("b_end"):
            lines.append(f"站上 B 波高點 {corr['b_end']['price']:,.0f} 才確認修正結束；跌破 C 低 {clow:,.0f} 則修正延伸、預測失效。")
    elif corr and corr.get("c_targets"):
        for t in corr["c_targets"]:
            targets.append({"label": f"C 波目標 {t['ratio']}×A", "price": t["price"]})
        lines.append("C 波進行中（或剛觸及目標區）：跌破 1.0×A 目標後往 1.618×A 看；站回 B 波高點則修正提前結束。")
        if corr.get("b_end"):
            lines.append(f"B 波高點 {corr['b_end']['price']:,.0f} 是修正結束的確認線。")
    elif corr and corr.get("note"):
        lines.append(corr["note"] + "；以新推動波看待，W3 目標＝起點＋1.618×W1。")
        targets.append({"label": "新推動 W3 目標（1.618×W1）", "price": round(P[0] + 1.618 * w1, 2) if imp["up"] else round(P[0] - 1.618 * w1, 2)})
    else:
        lines.append("推動波剛完成、修正尚未成形：先看 W2 式回檔 38.2%～61.8% 區間是否守住。")
    inv = imp.get("invalid_below") or imp.get("invalid_above")
    if inv:
        lines.append(f"推動波失效點 {inv:,.0f}（{'跌破' if imp['up'] else '站上'}即整組數浪重來）。")
    return {"lines": lines, "targets": targets, "agree": f"{agree}/{found} 尺度同向" if found else "無"}


def fib_forecast(cur, wave, closes):
    """斐波那契獨立預測：三個錨點（推動波、B→C 波段、W3 波段）的價位與共振區。"""
    anchors = []
    imp, corr = wave.get("impulse"), wave.get("correction")
    if imp:
        P = [p["price"] for p in imp["points"]]
        lo, hi = (P[0], P[5]) if imp["up"] else (P[5], P[0])
        anchors.append({"name": "推動波 0→5", "lo": lo, "hi": hi})
        lo3, hi3 = (P[2], P[3]) if imp["up"] else (P[3], P[2])
        anchors.append({"name": "第 3 浪 2→3", "lo": lo3, "hi": hi3})
        if corr and corr.get("b_end") and corr.get("c_end"):
            anchors.append({"name": "修正波 B→C", "lo": corr["c_end"]["price"], "hi": corr["b_end"]["price"]})
    if not anchors:
        anchors.append({"name": "近兩年最大波段", "lo": min(closes), "hi": max(closes)})
    all_lv = []
    for a in anchors:
        fb = fib_block(a["lo"], a["hi"], cur)
        a["retr"] = [{**x, "dist": round((x["price"] / cur - 1) * 100, 2)} for x in fb["retr"]]
        a["ext"] = [{**x, "dist": round((x["price"] / cur - 1) * 100, 2)} for x in fb["ext"]]
        for x in fb["retr"]:
            all_lv.append((x["price"], f"{a['name']} {x['ratio'] * 100:.1f}%"))
    # 共振區：價位彼此在 0.6% 內視為同一區
    all_lv.sort()
    zones = []
    for price, src in all_lv:
        if zones and price <= zones[-1]["hi"] * 1.006:
            zones[-1]["hi"] = price
            zones[-1]["src"].append(src)
        else:
            zones.append({"lo": price, "hi": price, "src": [src]})
    for z in zones:
        z["mid"] = round((z["lo"] + z["hi"]) / 2, 2)
        z["dist"] = round((z["mid"] / cur - 1) * 100, 2)
        z["strong"] = len(z["src"]) >= 2
    sup = [z for z in zones if z["mid"] < cur]
    res = [z for z in zones if z["mid"] > cur]
    ladder = []
    if sup:
        ladder.append(f"守住 {sup[-1]['mid']:,.0f} 共振支撐（{sup[-1]['dist']:+.1f}%）→ 反彈先看 {res[0]['mid']:,.0f}" if res else f"守住 {sup[-1]['mid']:,.0f} 支撐")
        if len(sup) >= 2:
            ladder.append(f"跌破 {sup[-1]['mid']:,.0f} → 下看 {sup[-2]['mid']:,.0f}（{sup[-2]['dist']:+.1f}%）")
    if res:
        ladder.append(f"突破 {res[0]['mid']:,.0f} 壓力（{res[0]['dist']:+.1f}%）→ 上看 {res[1]['mid']:,.0f}" if len(res) >= 2 else f"突破 {res[0]['mid']:,.0f} 壓力後看延伸位")
    return {"anchors": anchors, "zones": zones, "ladder": ladder,
            "support": sup[-1]["mid"] if sup else None, "resistance": res[0]["mid"] if res else None}


def fetch_txo(run, cfg, spot):
    """台指選擇權 TXO 近月 ATM 跨式價格 → 隱含波動與預期波動幅度。抓不到回 None。"""
    with run.step("outlook:txo") as st:
        try:
            from .overview import _taifex
            q = {"QuoteList": []}
            _seen = set()
            for _pg in range(1, 7):
                _q = _taifex(st, "getQuoteList", {"MarketType": "0", "SymbolType": "O", "KindID": "1", "CID": "TXO",
                                                  "ExpireMonth": "", "RowSize": "全部", "PageNo": str(_pg), "SortColumn": "", "AscDesc": "A"}, cfg)
                _rows = _q.get("QuoteList") or []
                _fresh = [x for x in _rows if x.get("SymbolID") not in _seen]
                for x in _fresh:
                    _seen.add(x.get("SymbolID"))
                q["QuoteList"].extend(_fresh)
                if len(_fresh) < 20:
                    break
        except Exception as ex:  # noqa: BLE001 即時清單失敗（429 等）不放棄：改走下方結算 CSV 備援
            st.warn(f"TXO 即時行情未取得，改用結算 CSV 備援：{ex}"[:160])
            q = {"QuoteList": []}
        rows = []
        _diag = {"psym": 0, "pfield": 0, "sample": ""}
        def _px(x, keys):
            for k in keys:
                if x.get(k) not in (None, "", "-"):
                    try:
                        return float(str(x[k]).replace(",", ""))
                    except ValueError:
                        continue
            return None
        for x in q.get("QuoteList") or []:
            sid = x.get("SymbolID", "")
            strike = None
            for k in ("CStrikePrice", "PStrikePrice", "StrikePrice", "Strike"):
                if x.get(k):
                    strike = float(str(x[k]).replace(",", ""))
                    break
            if strike is None:
                m = re.search(r"(\d{4,6})[CP]", sid)
                strike = float(m.group(1)) if m else None
            if not strike:
                continue
            _m = re.search(r"\d([CP])\d", sid)
            cp = x.get("CallPut") or x.get("CP") or (_m.group(1) if _m else None)
            if cp not in ("C", "P"):
                cp = {"C": "C", "P": "P", "Call": "C", "Put": "P", "買權": "C", "賣權": "P"}.get(str(cp), cp)
            exp = x.get("ExpireMonth") or x.get("CExpireMonth") or x.get("PExpireMonth") or ""
            if not exp:   # 欄位缺到期別時，用代號尾碼（TXO38000C7-O 的 7）分組，避免不同到期別誤配對
                _em2 = re.search(r"\d[CP](\d+)-", sid)
                exp = f"sym{_em2.group(1)}" if _em2 else ""
            # 期交所清單可能一列同時帶買權（C*）與賣權（P*）價格欄位：兩邊各自取價、各自成列
            cpr = _px(x, ("CLastPrice", "CRefPrice"))
            ppr = _px(x, ("PLastPrice", "PRefPrice"))
            gpr = _px(x, ("LastPrice", "RefPrice"))
            if gpr is None:   # 欄位名不同時，掃所有含 LastPrice/RefPrice 的欄位
                for k, v in x.items():
                    if ("LastPrice" in k or "RefPrice" in k) and v not in (None, "", "-"):
                        try:
                            gpr = float(str(v).replace(",", ""))
                            break
                        except ValueError:
                            continue
            if cp == "P":
                _diag["psym"] += 1
            if ppr is not None:
                _diag["pfield"] += 1
            if not _diag["sample"] and (cpr is not None or ppr is not None):
                _diag["sample"] = str({k: v for k, v in x.items() if "Price" in k or k in ("SymbolID", "ExpireMonth")})[:220]
            if cpr is not None:
                rows.append({"strike": strike, "cp": "C", "price": cpr, "sym": sid, "exp": exp})
            if ppr is not None:
                rows.append({"strike": strike, "cp": "P", "price": ppr, "sym": sid, "exp": exp})
            if cpr is None and ppr is None and gpr is not None and cp in ("C", "P"):
                rows.append({"strike": strike, "cp": cp, "price": gpr, "sym": sid, "exp": exp})
        from collections import Counter as _C
        st.info("txo解析", f"原始 {len(q.get('QuoteList') or [])} 筆，解析 {len(rows)} 筆，CP分布 {dict(_C(r['cp'] for r in rows))}，"
                           f"P代號 {_diag['psym']} 筆，P價格欄 {_diag['pfield']} 筆，範例 {_diag['sample']}"[:400])
        if not any(r["cp"] == "P" for r in rows):
            try:   # 用買權代號推賣權代號，逐檔查明細
                _calls = [r for r in rows if r["cp"] == "C"]
                _calls.sort(key=lambda r: abs(r["strike"] - spot))
                _ym = datetime.now().strftime("%Y%m")
                for _em in (_ym, _ym + "W2", _ym + "W3", _ym + "W4", _ym + "W1"):
                    try:
                        _q = _taifex(st, "getQuoteList", {"MarketType": "0", "SymbolType": "O", "KindID": "1", "CID": "TXO",
                                                          "ExpireMonth": _em, "RowSize": "全部", "PageNo": "1", "SortColumn": "", "AscDesc": "A"}, cfg)
                    except Exception as _ex:
                        st.info("txo到期查詢", f"{_em} 失敗 {_ex}"[:100])
                        continue
                    _lst = _q.get("QuoteList") or []
                    _np = sum(1 for x in _lst if re.search(r"\dP\d", str(x.get("SymbolID") or "")))
                    st.info("txo到期查詢", f"{_em} 共 {len(_lst)} 筆，賣權 {_np}")
                    for x in _lst:
                        _sid = str(x.get("SymbolID") or "")
                        _m = re.search(r"(\d{4,6})P\d", _sid)
                        if not _m:
                            continue
                        _pr = None
                        for _k in ("PLastPrice", "PRefPrice", "CLastPrice", "CRefPrice", "LastPrice", "RefPrice"):
                            if x.get(_k) not in (None, "", "-"):
                                _pr = float(str(x[_k]).replace(",", ""))
                                break
                        if _pr is not None:
                            rows.append({"sym": _sid, "strike": float(_m.group(1)), "cp": "P", "price": _pr, "exp": _em})
                    if _np:
                        break
                for _c in _calls[:0]:
                    _psym = re.sub(r"(\d)C(\d)", r"\g<1>P\g<2>", _c["sym"])
                    for _path, _body in (("getQuoteList", {"MarketType": "0", "SymbolType": "O", "KindID": "1", "CID": "TXO", "SymbolID": _psym, "RowSize": "全部", "PageNo": "1"}),
                                         ("getQuoteDetail", {"SymbolID": _psym})):
                        try:
                            _q = _taifex(st, _path, _body, cfg)
                        except Exception as _ex:
                            st.info("txo賣權查詢失敗", f"{_path} {_psym} {_ex}"[:120])
                            continue
                        _lst = _q.get("QuoteList") or ([_q] if _q.get("SymbolID") else [])
                        _hit = False
                        for x in _lst:
                            if str(x.get("SymbolID") or "") != _psym:
                                continue
                            _pr = None
                            for _k in ("PLastPrice", "PRefPrice", "CLastPrice", "CRefPrice", "LastPrice", "RefPrice"):
                                if x.get(_k) not in (None, "", "-"):
                                    _pr = float(str(x[_k]).replace(",", ""))
                                    break
                            if _pr is not None:
                                rows.append({"sym": _psym, "strike": _c["strike"], "cp": "P", "price": _pr, "exp": _c["exp"]})
                                _hit = True
                        if _hit:
                            break
                st.info("txo賣權明細", f"補入 {sum(1 for r in rows if r['cp'] == 'P')} 筆")
            except Exception as ex:  # noqa: BLE001
                st.warn(f"TXO 賣權明細查詢失敗：{ex}"[:160])
        if not any(r["cp"] == "P" for r in rows):
            try:
                from .overview import _taifex_csv
                _d = datetime.now()
                for _back in range(5):
                    _qd = (_d - timedelta(days=_back)).strftime("%Y/%m/%d")
                    _csv = None
                    for _att in range(2):   # HTML 限流頁等暫時性失敗，同日重試一次再換前一天
                        try:
                            _csv = _taifex_csv("https://www.taifex.com.tw/cht/3/optDailyMarketExcel",
                                               {"queryType": "2", "marketCode": "0", "commodity_id": "TXO", "queryDate": _qd}, cfg)
                            break
                        except Exception as _ex:   # 連線中斷時用已讀到的部分；查無資料換前一天
                            import http.client as _hc, csv as _csvmod, io as _io
                            if isinstance(_ex, _hc.IncompleteRead) and _ex.partial:
                                _txt = _ex.partial.decode("cp950", errors="replace")
                                if _txt.lstrip().startswith("<"):   # 中斷的是 HTML 擋頁而非 CSV：當暫時性失敗重試
                                    st.info("txo結算CSV", f"{_qd} 第{_att + 1}次 回傳 HTML（限流頁）")
                                    if _att == 0:
                                        time.sleep(3)
                                    continue
                                _csv = list(_csvmod.reader(_io.StringIO(_txt)))
                                break
                            st.info("txo結算CSV", f"{_qd} 第{_att + 1}次 {_ex}"[:100])
                            if _att == 0:
                                time.sleep(3)
                    if not _csv:
                        continue
                    _hdr = [c.strip() for c in _csv[0]] if _csv else []
                    def _col(*names):
                        for n in names:
                            if n in _hdr:
                                return _hdr.index(n)
                        return None
                    _ci = {k: _col(*v) for k, v in {"exp": ("到期月份(週別)", "到期月份"), "strike": ("履約價",), "cp": ("買賣權",), "settle": ("結算價",), "last": ("最後成交價",)}.items()}
                    if _ci["strike"] is None or _ci["cp"] is None:
                        st.info("txo結算CSV", f"{_qd} 欄位無法辨識：{_hdr[:8]}"[:140])
                        continue
                    _added = 0
                    for _r in _csv[1:]:
                        try:
                            _k = float(_r[_ci["strike"]].replace(",", ""))
                            _cp = "C" if "買" in _r[_ci["cp"]] else "P"
                            _pr = None
                            for _kk in ("settle", "last"):
                                if _ci[_kk] is not None and _r[_ci[_kk]].strip() not in ("", "-"):
                                    _pr = float(_r[_ci[_kk]].replace(",", ""))
                                    break
                            if _pr is None:
                                continue
                            rows.append({"sym": f"TXO{int(_k)}{_cp}", "strike": _k, "cp": _cp, "price": _pr,
                                         "exp": _r[_ci["exp"]].strip() if _ci["exp"] is not None else ""})
                            _added += 1
                        except (ValueError, IndexError):
                            continue
                    st.info("txo結算CSV", f"{_qd} 補入 {_added} 筆")
                    if _added:
                        break
            except Exception as ex:  # noqa: BLE001
                st.warn(f"TXO 結算 CSV 備援失敗：{ex}"[:160])
        if not rows:
            st.warn("TXO 清單無可解析報價")
            return None
        # 挑成對報價最多、且履約價最接近現價的到期別（週選/月選分開看）
        _exps = sorted({r["exp"] for r in rows if r["exp"]}) or [""]
        _best = None
        for _e in _exps:
            _sub = [r for r in rows if r["exp"] == _e] if _e else rows
            _pr = {}
            for r in _sub:
                _pr.setdefault(r["strike"], {})[r["cp"]] = r["price"]
            _both = [k for k, d in _pr.items() if d.get("C") and d.get("P")]
            if _both:
                _atm = min(_both, key=lambda k: abs(k - spot))
                _score = (abs(_atm - spot), -len(_both))
                if _best is None or _score < _best[0]:
                    _best = (_score, _sub)
        if _best:
            rows = _best[1]
        pair = {}
        for r in rows:
            pair.setdefault(r["strike"], {})[r["cp"]] = r["price"]
        both = [s_ for s_, d in pair.items() if d.get("C") and d.get("P")]
        if not both:
            st.warn(f"TXO 無成對買賣權（解析 {len(rows)} 筆，範例 {[r['sym'] for r in rows[:3]]}）")
            return None
        atm = min(both, key=lambda s_: abs(s_ - spot))
        call, put = pair[atm]["C"], pair[atm]["P"]
        straddle = call + put
        today = datetime.now(TZ).date()
        # 月選到期＝當月第三個星期三；過了就下個月
        def third_wed(y, m):
            d = datetime(y, m, 1).date()
            return d + timedelta(days=(2 - d.weekday()) % 7 + 14)
        exp = third_wed(today.year, today.month)
        if exp < today:
            exp = third_wed(today.year + (today.month == 12), today.month % 12 + 1)
        days = max((exp - today).days, 1)
        iv = straddle / (0.4 * spot * (days / 365) ** 0.5) * 100
        st.info("txo", f"ATM {atm:,.0f} 跨式 {straddle:.0f} 點，隱含波動 {straddle / spot * 100:.1f}%，到期 {exp}（{days} 天）")
        premiums = {}
        for r in rows:
            if abs(r["strike"] - spot) <= spot * 0.15:
                premiums.setdefault(str(int(r["strike"])), {})[r["cp"]] = r["price"]
        return {"atm": atm, "call": call, "put": put, "straddle": round(straddle, 1),
                "implied_move_pct": round(straddle / spot * 100, 2), "iv": round(iv, 1),
                "expiry": exp.isoformat(), "days": days, "premiums": premiums}


def _strike(price):
    """履約價取整到 100（TXO 月選間距）。"""
    return int(round(price / 100) * 100) if price else None


def backtest_stats(dates, closes):
    """歷史回測：斐波那契回檔位的支撐反彈率＋波浪 C 目標命中率（給預測卡當可信度依據）。

    方法：5% zigzag 切出已完成波段；每個上升波段（低→高）算回檔位，之後 15 個交易日內
    若價格觸及該位（±0.5%）且其後 10 日內反彈 ≥2% 且未先跌破該位 1% 以上，記為支撐成功。
    波浪：每個已完成推動＋修正（用 wave_count 對歷史切片重跑太貴，改用 zigzag 五段近似：
    連續 5 段同向推進後出現反向 A 段，C 目標＝B 點 - 1.0×A 長度，之後 40 日內觸及記命中）。
    """
    piv = zigzag(closes, 0.05)
    ratios = (0.382, 0.5, 0.618)
    fib_stat = {r: {"n": 0, "ok": 0, "reb": []} for r in ratios}
    for i in range(len(piv) - 1):
        ia, ib = piv[i], piv[i + 1]
        if not (closes[ib] > closes[ia]):
            continue
        lo, hi = closes[ia], closes[ib]
        j0 = ib
        for r in ratios:
            lvl = hi - (hi - lo) * r
            touch = None
            for j in range(j0 + 1, min(j0 + 16, len(closes))):
                if closes[j] <= lvl * 1.005:
                    touch = j
                    break
            if touch is None:
                continue
            fib_stat[r]["n"] += 1
            seg = closes[touch:touch + 11]
            if seg and min(seg) >= lvl * 0.99 and max(seg) >= lvl * 1.02:
                fib_stat[r]["ok"] += 1
                fib_stat[r]["reb"].append((max(seg) / lvl - 1) * 100)
    fib_out = []
    for r in ratios:
        s = fib_stat[r]
        fib_out.append({"ratio": r, "n": s["n"], "bounce": round(s["ok"] / s["n"] * 100) if s["n"] else None,
                        "avg_reb": round(sum(s["reb"]) / len(s["reb"]), 1) if s["reb"] else None})
    # 波浪 C 目標命中率（zigzag 近似）：五段推進後 A 段下跌、B 段反彈，C 目標＝B－1.0×A
    c_n = c_ok = 0
    prices = [closes[i] for i in piv]
    for i in range(len(piv) - 7):
        p = prices[i:i + 8]
        if p[1] > p[0] and p[2] > p[0] and p[3] > p[1] and p[4] > p[2] and p[5] > p[3] and p[6] < p[5] and p[7] > p[6]:
            c_tgt = p[7] - (p[5] - p[6])
            j0 = piv[i + 7]
            c_n += 1
            if min(closes[j0:j0 + 41] or [1e18]) <= c_tgt * 1.01:
                c_ok += 1
    return {"fib": fib_out, "wave_c": {"n": c_n, "hit": round(c_ok / c_n * 100) if c_n else None},
            "days": len(closes)}


def options_plan(spot, bias, wave_fc, fib_fc, txo, pcr):
    """依偏向＋波浪＋斐波那契共振給選擇權策略建議（規則式、附失效點與最大損失說明）。"""
    score = bias["score"]
    sup, res = fib_fc.get("support"), fib_fc.get("resistance")
    atm = _strike(spot)
    sup_k, res_k = _strike(sup), _strike(res)
    ctx = []
    if txo:
        ctx.append(f"ATM {txo['atm']:,.0f} 跨式 {txo['straddle']:.0f} 點（市場預期到期前波動約 ±{txo['implied_move_pct']:.1f}%、IV 約 {txo['iv']:.0f}%），到期 {txo['expiry']}（{txo['days']} 天）。")
    else:
        ctx.append("TXO 即時權利金未取得，以下履約價以指數價位推算，實際權利金請以期交所報價為準。")
    if pcr:
        ctx.append(f"Put/Call 未平倉比 {pcr:.0f}（>110 賣權部位偏重、氛圍偏空；<80 偏多氛圍）。")
    zones = fib_fc.get("zones") or []
    sups = sorted([z["mid"] for z in zones if z["mid"] < spot], reverse=True)
    ress = sorted([z["mid"] for z in zones if z["mid"] > spot])
    sup2 = sups[1] if len(sups) > 1 else None
    res2 = ress[1] if len(ress) > 1 else None
    days = txo["days"] if txo else None
    def profit_put_spread():
        t1 = f"指數跌到 {sup:,.0f} 支撐共振區（賣腳 {sup_k:,.0f} 附近）" if sup else "指數跌到支撐區"
        return [f"第一目標：{t1} 時，價差價值接近最大獲利，先平一半鎖利。",
                f"第二目標：跌破支撐續看 {sup2:,.0f} 時，剩餘部位可把賣腳下移一檔（展延價差）續抱，或全數了結。" if sup2 else "跌破支撐後剩餘部位可把賣腳下移續抱，或全數了結。",
                "停利紀律：價差市價達最大獲利的 70% 就先出場，不等到期；指數反彈站回進場價上方（買腳履約價）且權利金剩一半以下就停損。"]
    def profit_long_put():
        return [f"第一目標：{sup:,.0f} 支撐區，先賣一半。" if sup else "先賣一半鎖利。",
                f"第二目標：{sup2:,.0f}；到價或權利金漲到進場成本 2 倍時再賣一半，剩餘用移動停損（指數反彈 1% 就出場）。" if sup2 else "權利金漲到成本 2 倍時再賣一半，剩餘用移動停損。",
                "時間停損：持有 3 個交易日指數沒跌破進場當日低點，就出場換倉或放棄，避免時間價值吃掉獲利。"]
    def profit_call_spread():
        t1 = f"指數漲到 {res:,.0f} 壓力共振區（賣腳 {res_k:,.0f} 附近）" if res else "指數漲到壓力區"
        return [f"第一目標：{t1} 時先平一半鎖利。",
                f"第二目標：突破壓力續看 {res2:,.0f} 時，剩餘部位可把賣腳上移一檔續抱，或全數了結。" if res2 else "突破壓力後剩餘部位可把賣腳上移續抱，或全數了結。",
                "停利紀律：價差市價達最大獲利的 70% 就先出場；指數跌回進場價下方且權利金剩一半以下就停損。"]
    def profit_long_call():
        return [f"第一目標：{res:,.0f} 壓力區，先賣一半。" if res else "先賣一半鎖利。",
                f"第二目標：{res2:,.0f}；到價或權利金漲到成本 2 倍時再賣一半，剩餘用移動停損（指數回落 1% 就出場）。" if res2 else "權利金漲到成本 2 倍時再賣一半，剩餘用移動停損。",
                "時間停損：持有 3 個交易日指數沒突破進場當日高點，就出場換倉或放棄。"]
    def profit_sell_spread():
        return ["獲利目標：收到的權利金衰減到剩 30%（賺到 70%）就平倉，不等到期。",
                "時間管理：到期前 5 天若指數仍遠離賣腳，可持有到期；指數逼近賣腳 1% 內就先平倉避險。",
                "停損紀律：虧損達收到權利金的 2 倍就停損出場，不凹單。"]
    plans = []
    if score <= -50:
        plans.append({"name": "買進賣權價差（主策略）", "structure": f"買 {atm} Put ＋ 賣 {sup_k} Put",
                      "why": "強偏空＋修正進行中：價差把成本壓低，目標位就是斐波那契支撐，到了就獲利了結。",
                      "max_loss": "淨權利金（兩腳價差），不超過買單獨 Put 的一半左右", "profit": profit_put_spread(), "invalid": f"指數站上 {res:,.0f} 壓力共振區即失效，停損出場。" if res else "指數站回壓力區即失效。"})
        plans.append({"name": "買進賣權（積極）", "structure": f"買 {atm} Put",
                      "why": "若 C 波延伸到 1.618×A，單買 Put 的爆發力最大；代價是時間價值流失快。",
                      "max_loss": "全部權利金", "profit": profit_long_put(), "invalid": f"站上 {res:,.0f} 即失效。" if res else "站回壓力區即失效。"})
    elif score <= -10:
        plans.append({"name": "買進賣權價差", "structure": f"買 {atm} Put ＋ 賣 {sup_k} Put",
                      "why": "中性偏空：方向偏下但力道未確認，價差控制成本、目標對齊支撐。",
                      "max_loss": "淨權利金", "profit": profit_put_spread(), "invalid": f"站上 {res:,.0f} 即失效。" if res else "站回壓力區即失效。"})
        plans.append({"name": "賣出買權價差（收權利金）", "structure": f"賣 {res_k} Call ＋ 買 {(_strike(res * 1.02) if res else atm)} Call",
                      "why": "壓力區之上賣 Call 收租，適合預期漲不上去的盤；IV 偏高時更划算。",
                      "max_loss": "兩履約價差距減淨收權利金", "profit": profit_sell_spread(), "invalid": f"突破 {res:,.0f} 並站穩即停損。" if res else "突破壓力即停損。"})
    elif score < 10:
        plans.append({"name": "鐵兀鷹（區間收租、風險有限）", "structure": f"賣 {sup_k} Put＋買 {(_strike(sup * 0.98) if sup else atm)} Put；賣 {res_k} Call＋買 {(_strike(res * 1.02) if res else atm)} Call",
                      "why": "中性盤：指數在支撐與壓力共振區之間震盪，收時間價值；兩邊都有保護腳，最大損失固定。",
                      "max_loss": "任一邊價差寬度減淨收權利金", "profit": profit_sell_spread(), "invalid": "任一邊被突破並站穩（收盤確認）就平倉該邊。"})
    elif score < 50:
        plans.append({"name": "買進買權價差", "structure": f"買 {atm} Call ＋ 賣 {res_k} Call",
                      "why": "中性偏多：目標對齊壓力共振區，價差降低成本。",
                      "max_loss": "淨權利金", "profit": profit_call_spread(), "invalid": f"跌破 {sup:,.0f} 支撐即失效。" if sup else "跌破支撐即失效。"})
    else:
        plans.append({"name": "買進買權價差（主策略）", "structure": f"買 {atm} Call ＋ 賣 {res_k} Call",
                      "why": "強偏多：順勢做多，目標壓力區；強勢突破後可把賣腳往上移。",
                      "max_loss": "淨權利金", "profit": profit_call_spread(), "invalid": f"跌破 {sup:,.0f} 即失效。" if sup else "跌破支撐即失效。"})
        plans.append({"name": "買進買權（積極）", "structure": f"買 {atm} Call",
                      "why": "新上升波展開時爆發力最大；注意時間價值。",
                      "max_loss": "全部權利金", "profit": profit_long_call(), "invalid": f"跌破 {sup:,.0f} 即失效。" if sup else "跌破支撐即失效。"})
    # 結構化腳位＋到期損益數字（給前端畫損益圖；有 TXO 權利金時算實際損益兩平與最大損益）
    prem = (txo or {}).get("premiums") or {}
    for p in plans:
        legs = []
        for m in re.finditer(r"(買|賣)\s*([\d,]+)\s*(Put|Call)", p["structure"]):
            k = float(m.group(2).replace(",", ""))
            cp = "P" if m.group(3) == "Put" else "C"
            legs.append({"side": "buy" if m.group(1) == "買" else "sell", "cp": cp, "strike": k,
                         "premium": (prem.get(str(int(k))) or {}).get(cp)})
        p["legs"] = legs
        if legs and all(l["premium"] is not None for l in legs):
            def payoff(s):
                v = 0.0
                for l in legs:
                    iv = max(l["strike"] - s, 0) if l["cp"] == "P" else max(s - l["strike"], 0)
                    v += (iv - l["premium"]) if l["side"] == "buy" else (l["premium"] - iv)
                return v
            grid = [spot * (0.85 + 0.003 * i) for i in range(101)]
            vals = [payoff(s) for s in grid]
            be = None
            for i in range(len(grid) - 1):
                if vals[i] == 0 or vals[i] * vals[i + 1] < 0:
                    be = round(grid[i] + (grid[i + 1] - grid[i]) * abs(vals[i]) / (abs(vals[i]) + abs(vals[i + 1])))
                    break
            p["payoff"] = {"max_profit": round(max(vals)), "max_loss": round(min(vals)), "breakeven": be,
                           "net_premium": round(sum(l["premium"] if l["side"] == "buy" else -l["premium"] for l in legs), 1)}
        else:
            p["payoff"] = None
    if txo and txo["days"] <= 3:
        ctx.append("到期只剩 3 天內：時間價值流失極快，買方策略縮小部位或改用下週/下月合約。")
    return {"context": ctx, "plans": plans,
            "note": "選擇權買方最大損失＝權利金；賣方需繳保證金且風險較大。以上是依偏向與價位規則的參考結構，不是投資建議；下單前請確認即時報價與流動性。"}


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
    # 支撐/壓力：斐波那契回檔位＋C 波目標＋近期轉折
    levels = sorted({x["price"] for x in fib["retr"]} |
                    {x["price"] for x in (wave["correction"] or {}).get("c_targets", [])})
    support = [x for x in levels if x < cur][-3:]
    resistance = [x for x in levels if x > cur][:3]
    state, scenarios = _state_text(cur, wave, fib, support, resistance)
    # 分開預測：波浪（多尺度＋下一浪目標）、斐波那契（三錨點共振區）、選擇權策略
    scales = scale_states(dates, closes)
    wave_fc = wave_forecast(cur, wave, scales)
    wave_fc["scales"] = scales
    fib_fc = fib_forecast(cur, wave, closes)
    txo = fetch_txo(run, cfg, cur)
    pcr = None
    try:
        from . import overview as _ov
        _pcr = _ov.load().get("pcr") or {}
        if _pcr:
            pcr = _pcr[sorted(_pcr)[-1]][0]
    except Exception:  # noqa: BLE001
        pcr = None
    opt = options_plan(cur, {"score": score, "label": label}, wave_fc, fib_fc, txo, pcr)
    opt["txo"] = txo
    opt["pcr"] = pcr
    bt = backtest_stats(dates, closes)
    wave_fc["backtest"] = bt["wave_c"]
    fib_fc["backtest"] = bt["fib"]
    backtest_days = f"{bt['days']} 個交易日"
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
        "wave_forecast": wave_fc, "fib_forecast": fib_fc, "options": opt, "backtest_days": backtest_days,
        "levels": {"support": support, "resistance": resistance},
        "series": {"dates": dates[start:], "closes": closes[start:]},
    }


def _state_text(cur, wave, fib, support, resistance):
    """波浪現況一句話＋情境推演（守住/跌破關鍵位各看哪裡）。"""
    imp, corr = wave.get("impulse"), wave.get("correction")
    state = "未找到合格五波推動，以最大波段斐波那契判讀"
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
        scenarios.append(f"現價 {cur:,.0f} 最接近斐波那契 {near['ratio']:.1%} 回檔位 {near['price']:,.0f}"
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
