"""盤中即時監控：輪詢證交所 MIS 即時行情，碰到條件就推 Discord（webhook）。

監控對象：docs/picks.json 的做多／做空候選 ＋ config.live.watch 自訂代號。
通知類型：
  1. 價格觸發：突破進場價／觸及停損／到達目標（做多、做空各自方向）
  2. 漲跌幅跨過 ±3% / 5% / 7% / 9%（可在 config.live.pct_steps 改）
  3. 大額成交：近 N 秒成交金額 ≥ 門檻（門檻依各檔近 5 日均成交值等比例調整；以成交價對上一刻委買賣價判斷內外盤，只是粗估）
  4. 委買／委賣大單：最佳五檔裡單一價位掛單金額 ≥ 門檻（同一價位同方向 10 分鐘內只通知一次）
  5. 做多候選的盤中策略訊號（09:05 前不發，避開開盤情緒）：
     - ORB 開盤區間突破：突破開盤 5 分鐘高點且量增
     - 均價線回測不破：站上當日均價線（VWAP，用輪詢的累計量估算）→ 回測均價線附近守住 → 再轉強
     - N 字突破：盤中最高漲 2% 以上 → 回檔 1% 以上但守住均價線 → 放量突破前高
     - 開盤量能：開盤 15 分鐘成交值達近 5 日均成交值 20% 以上
     接近漲停（漲停價 2% 內）的訊號會加註「不追」。
  6. 做空候選的盤中訊號（09:15 前不發，先觀察 15 分鐘）：
     - 爆量漲不動：量能是開盤以來平均的 2 倍以上，價格卻沒創高、離高點 0.5% 以上
     - 大單倒貨：近 60 秒大額成交以內盤為主，且價格在均價線下
     - 五檔賣壓：委賣五檔總張數是委買的 2.5 倍以上，且價格在均價線下
     - 反彈均價線不過：跌破均價線 → 反彈到均價線附近 → 再跌 0.8%
     - 午盤空點：12:00 後大盤開高走低，弱勢股反彈 0.8% 後再轉弱
     - 急殺回補：已到做空進場價後，3 分鐘內急跌 1.5% 以上
     大盤開低（加權指數開盤跌 0.5% 以上）或個股漲幅已逾 8% 時，加註「不追空」。
當天的大單／大掛單／策略訊號寫到 docs/data/live_events.json，網站總覽會列出。
來源是 MIS 公開網頁用的非官方介面，延遲約 5 秒；不是逐筆資料，也看不到法人盤中買賣。
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timedelta
from http.cookiejar import CookieJar

from . import output
from .debug import TZ, Run, die, redact

LIVE_DEFAULT = {"poll_sec": 15, "start": "08:55", "open": "09:00", "end": "13:36", "pct_steps": [3, 5, 7, 9],
                "big_window_sec": 60, "big_value": 50_000_000, "big_cooldown_sec": 180,
                # 大額成交門檻＝近5日均成交值 × big_ratio，夾在 big_min～big_max；沒有均值時用 big_value
                "big_ratio": 0.05, "big_min": 30_000_000, "big_max": 500_000_000,
                # 委買／委賣大單門檻＝近5日均成交值 × wall_ratio，夾在 wall_min～wall_max
                "wall_ratio": 0.03, "wall_min": 20_000_000, "wall_max": 1_000_000_000, "wall_cooldown_sec": 600,
                # 盤中策略（做多候選）
                "close_auction_min": 265, "last_entry_min": 240,   # 13:25 收盤集合競價、13:00 後不發新進場
                "orb_min": 5, "orb_far_pct": 2.0, "strat_start": "09:10", "vol_burst": 1.5, "n_rise_pct": 2.0, "n_pull_pct": 1.0,
                "vwap_band_pct": 0.3, "vwap_go_pct": 0.8, "vwap_cooldown_sec": 1200, "open_vol_min": 15, "open_vol_ratio": 0.2,
                "limit_near_pct": 2.0,
                # 做空訊號
                "short_start_min": 15, "short_burst": 2.0, "ask_bid_ratio": 2.5, "pm_start": "12:00", "pm_bounce_pct": 0.8,
                "pm_turn_pct": 0.4, "crash_pct": 1.5, "crash_sec": 180, "short_cooldown_sec": 900, "chase_pct": 8.0,
                "mkt_open_low_pct": 0.5, "mkt_fade_pct": 0.3,
                # 全市場大單打入（收錄清單、約每分鐘一輪）：成交值 ≥ 近5日均成交值 × flow_ratio（夾在 flow_min～flow_max，以 60 秒計）
                "flow": True, "flow_ratio": 0.05, "flow_min": 30_000_000, "flow_max": 500_000_000, "flow_start_min": 5,
                "flow_pct_min": 1.0, "flow_pct_max": 7.5, "flow_cooldown_sec": 1800, "flow_max_per_code": 3, "flow_max_lines": 8,
                "flow_cost_pct": 0.35,
                # 盤中選股訊號（收錄清單、約每分鐘一輪）：09:30～12:30，漲 3%～8% 站在當日最高附近、在開盤價之上、
                # 成交值進度 ≥ 近5日均成交值 × 已過時間比例 × pick_pace → 強勢；跌幅對稱、在當日最低附近 → 弱勢（可當沖才發）。每檔每天一次。
                "pick": True, "pick_start_min": 30, "pick_end_min": 210, "pick_pct_min": 3.0, "pick_pct_max": 8.0,
                "pick_hl_pct": 0.5, "pick_pace": 1.5, "pick_max_lines": 8,
                "watch": [], "near_pct": 0.5, "price_alerts": [], "max_failures": 20, "report_every_min": 30}
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15",
      "Accept-Language": "zh-TW,zh;q=0.9", "Referer": "https://mis.twse.com.tw/stock/index?lang=zhHant"}


def live_cfg(cfg):
    return {**LIVE_DEFAULT, **cfg.get("live", {})}


def num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def parse_msg(m):
    """MIS 單檔回應 → 統一欄位。z=成交價（尚未成交是 '-'），v=累計成交量（張）。"""
    bids = [num(x) for x in str(m.get("b", "")).split("_") if x]
    asks = [num(x) for x in str(m.get("a", "")).split("_") if x]
    bsz = [num(x) for x in str(m.get("g", "")).split("_") if x]   # 委買張數（對應 b）
    asz = [num(x) for x in str(m.get("f", "")).split("_") if x]   # 委賣張數（對應 a）
    z, est = num(m.get("z")), False
    if z is None:   # 這一刻沒有新成交時 z 是「-」，pz 仍是最近一筆真實成交價
        z = num(m.get("pz"))
    if z is None and bids and asks and bids[0] and asks[0]:
        z, est = (bids[0] + asks[0]) / 2, True  # 這一刻沒有成交價：用最佳買賣價中間價（只當參考，不觸發價格通知）
    return {"code": m.get("c"), "name": m.get("n", ""), "z": z, "est": est, "y": num(m.get("y")), "o": num(m.get("o")),
            "h": num(m.get("h")), "l": num(m.get("l")), "v": int(num(m.get("v")) or 0),
            "t": m.get("t", ""), "tlong": m.get("tlong"),
            "book": {"bid": list(zip(bids, bsz)), "ask": list(zip(asks, asz))}}


class Monitor:
    """純邏輯、不連網：餵進即時資料，吐出要通知的訊息。方便離線測試。"""

    def __init__(self, targets, lc):
        self.lc, self.T = lc, targets          # targets: {code: {name, side, entry, stop, target, ex}}
        self.sent, self.state, self.events = set(), {}, []
        self.ustate, self.uinfo = {}, {}       # 全市場掃描：每檔狀態／基本資料（均成交值、可否當沖、是否排除）
        self.index = None                      # 加權指數（MIS 的 t00）；拿不到就不判斷大盤
        self.otc = None                        # 櫃買指數（MIS 的 o00）
        self.fut = None                        # 台指期近月即時報價（期交所 API）
        self.fut_ticks = []                    # 台指期 1 分 K：[HHMM, 價, 量]
        self._fut_vol = 0                      # 上一筆累計量（算每分鐘量用）
        self.quotes = {}                       # 即時股價（監控名單＋網站收錄全清單）：{code: {p, chg, o, h, l, v, t}}

    def feed_quote(self, q):
        """只記錄即時報價（網站顯示用），不觸發通知。"""
        z, y = q.get("z"), q.get("y")
        if q.get("code") and z and y:
            self.quotes[q["code"]] = {"p": z, "chg": round((z - y) / y * 100, 2),
                                      "o": q.get("o"), "h": q.get("h"), "l": q.get("l"),
                                      "v": q.get("v"), "t": q.get("t", "")}

    def flow(self, q, now_ts):
        """全市場大單打入：收錄清單（非監控名單）每輪比較累計量增量。
        大額成交＋外盤（成交價 ≥ 上一輪委賣價）＋漲 1%～7.5%＋在開盤價之上 → 多方訊號；反之 → 空方訊號。
        只是盤中選股的提示（未回測）：每則記下訊號價，收盤後自動算到收盤的結果，累積後再評估。"""
        self.feed_quote(q)
        code, z, y, lc = q.get("code"), q.get("z"), q.get("y"), self.lc
        if not code or not z or not y or q.get("est"):
            return None
        u = self.ustate.setdefault(code, {})
        hm_ = datetime.fromtimestamp(now_ts, TZ).strftime("%H%M")
        if q.get("o"):
            u.setdefault("bars", {})[hm_] = [z, q.get("v")]      # 1 分 K（只取樣收盤價與累計量，供之後回測）
        prev, u["prev"] = u.get("prev"), {"v": q["v"], "z": z, "ts": now_ts, "bb": None, "ba": None}
        bk = q.get("book") or {}
        u["prev"]["bb"] = bk["bid"][0][0] if bk.get("bid") and bk["bid"][0][0] else None
        u["prev"]["ba"] = bk["ask"][0][0] if bk.get("ask") and bk["ask"][0][0] else None
        mins = self._mins(now_ts)
        if (not lc["flow"] or not prev or not prev["v"] or q["v"] <= prev["v"] or mins < lc["flow_start_min"]
                or mins >= lc["last_entry_min"] or now_ts - prev["ts"] > 150):
            return None
        info = self.uinfo.get(code) or {}
        if info.get("x"):
            return None   # 處置／注意等排除股不發
        dt = max(15.0, now_ts - prev["ts"])
        val = (q["v"] - prev["v"]) * 1000 * z
        avg = info.get("avgVal")
        thr = min(lc["flow_max"], max(lc["flow_min"], avg * lc["flow_ratio"])) if avg else lc["big_value"]
        if val < thr * dt / 60:
            return None
        side = self._side(z, {"ba": prev["ba"], "bb": prev["bb"], "z": prev["z"]})
        pct, o = (z - y) / y * 100, q.get("o") or z
        if side > 0 and lc["flow_pct_min"] <= pct <= lc["flow_pct_max"] and z >= o:
            kind = "long"
        elif side < 0 and -lc["flow_pct_max"] <= pct <= -lc["flow_pct_min"] and z <= o and info.get("dt", True) and not info.get("dts"):
            kind = "short"
        else:
            return None
        if now_ts - u.get("last", -1e9) < lc["flow_cooldown_sec"] or u.get("n", 0) >= lc["flow_max_per_code"]:
            return None
        u["last"], u["n"] = now_ts, u.get("n", 0) + 1
        name = q.get("name") or info.get("name") or ""
        self._event(now_ts, type="flow", code=code, name=name, side=kind, val=round(val), z=z, pct=round(pct, 2), sec=round(dt))
        return (kind, f"{'🟥多' if kind == 'long' else '🟩空'} {code} {name} {z:g}（{pct:+.1f}%）"
                      f"{round(dt)}秒成交 {val / 1e8:.2f} 億（門檻 {thr * dt / 60 / 1e8:.2f} 億）")

    def pick(self, q, now_ts):
        """盤中選股訊號：強勢創高／弱勢破底＋量增（未回測，收盤後自動算到收盤的結果）。q 是同一輪的即時報價。"""
        lc, code, z, y = self.lc, q.get("code"), q.get("z"), q.get("y")
        if not lc.get("pick") or not code or not z or not y or q.get("est") or not q.get("o") or not q.get("v"):
            return None
        mins = self._mins(now_ts)
        if not lc["pick_start_min"] <= mins < lc["pick_end_min"]:
            return None
        info = self.uinfo.get(code) or {}
        u = self.ustate.setdefault(code, {})
        if info.get("x") or u.get("picked") or not info.get("avgVal"):
            return None
        pct, o, h, l = (z - y) / y * 100, q["o"], q.get("h") or z, q.get("l") or z
        val = q["v"] * 1000 * z
        pace = val / (info["avgVal"] * min(1.0, mins / 270))
        if pace < lc["pick_pace"]:
            return None
        band = lc["pick_hl_pct"] / 100
        if lc["pick_pct_min"] <= pct <= lc["pick_pct_max"] and z >= h * (1 - band) and z > o:
            kind = "long"
        elif -lc["pick_pct_max"] <= pct <= -lc["pick_pct_min"] and z <= l * (1 + band) and z < o and info.get("dt", True) and not info.get("dts"):
            kind = "short"
        else:
            return None
        u["picked"] = True
        name = q.get("name") or info.get("name") or ""
        self._event(now_ts, type="pick", code=code, name=name, side=kind, z=z, pct=round(pct, 2), pace=round(pace, 1))
        return (kind, f"{'🟥強' if kind == 'long' else '🟩弱'} {code} {name} {z:g}（{pct:+.1f}%）"
                      f"{'貼近最高' if kind == 'long' else '貼近最低'}，量 {pace:.1f} 倍")

    def flow_eval(self, etype="flow"):
        """收盤後：每則大單（或盤中選股）訊號從訊號價到最後成交價的報酬（多：收/訊號−1；空：訊號/收−1），扣約 flow_cost_pct 成本。"""
        rows = []
        for e in self.events:
            if e.get("type") != etype or not (self.quotes.get(e["code"]) or {}).get("p"):
                continue
            c = self.quotes[e["code"]]["p"]
            r = (c / e["z"] - 1) * 100 if e["side"] == "long" else (e["z"] / c - 1) * 100
            e["close"], e["ret"] = c, round(r - self.lc["flow_cost_pct"], 2)
            rows.append(e)
        out = {}
        for k in ("long", "short"):
            rs = [e["ret"] for e in rows if e["side"] == k]
            out[k] = {"n": len(rs), "avg": round(sum(rs) / len(rs), 2) if rs else None,
                      "win": round(sum(r > 0 for r in rs) / len(rs) * 100) if rs else None}
        return out

    def thr(self, code, kind):
        """大額成交（kind=big）／大掛單（kind=wall）門檻：依該檔近5日均成交值調整。"""
        lc, avg = self.lc, (self.T.get(code) or {}).get("avgVal")
        if not avg:
            return lc["big_value"]
        return min(lc[kind + "_max"], max(lc[kind + "_min"], avg * lc[kind + "_ratio"]))

    def _event(self, now_ts, **kv):
        self.events.append({"t": datetime.fromtimestamp(now_ts, TZ).strftime("%H:%M:%S"), **kv})

    def feed_fut(self, q, ts):
        """台指期報價 → 更新即時價與 1 分 K（同分鐘覆蓋、量用累計量差）。"""
        if not q or not q.get("last"):
            return
        self.fut = q
        self.fut_sess = q.get("sess", "day")
        hm = datetime.fromtimestamp(ts, TZ).strftime("%H%M")
        vol = q.get("vol") or 0
        dvol = max(0, vol - self._fut_vol) if self._fut_vol else 0
        self._fut_vol = vol
        if self.fut_ticks and self.fut_ticks[-1][0] == hm:
            self.fut_ticks[-1][1] = q["last"]
            self.fut_ticks[-1][2] += dvol
        else:
            self.fut_ticks.append([hm, q["last"], dvol])

    def index_block(self, ts):
        """寫進 live_events.json 的即時指數區塊（網站即時更新用）。"""
        pick = lambda q: ({k: q.get(k) for k in ("z", "y", "o", "h", "l", "t")} if q else None)
        fut = None
        if self.fut:
            fut = {k: self.fut.get(k) for k in ("name", "last", "ref", "diff", "rate", "time")}
            if fut.get("diff") is None and fut.get("last") and fut.get("ref"):
                fut["diff"] = round(fut["last"] - fut["ref"], 1)
                fut["rate"] = round(fut["diff"] / fut["ref"] * 100, 2)
            fut["sess"] = getattr(self, "fut_sess", "day")
            fut["ticks"] = self.fut_ticks[-900:]
        return {"ts": datetime.fromtimestamp(ts, TZ).strftime("%H:%M:%S"),
                "twse": pick(self.index), "tpex": pick(self.otc), "fut": fut}

    def mkt(self):
        """大盤狀態：開低／開高走低（沒有指數資料時都是 False）。"""
        ix = self.index or {}
        z, y, o = ix.get("z"), ix.get("y"), ix.get("o")
        if not (z and y and o):
            return {"open_low": False, "fade": False}
        return {"open_low": o <= y * (1 - self.lc["mkt_open_low_pct"] / 100),
                "fade": o > y and z <= o * (1 - self.lc["mkt_fade_pct"] / 100)}

    @staticmethod
    def _side(z, st):
        """內外盤：成交價 ≥ 上一刻委賣價＝外盤（買方主動）、≤ 委買價＝內盤（賣方主動）；
        介於中間才看價格漲跌，價格沒變＝不明（不再沿用上一筆方向，避免整窗都算同一邊）。"""
        if st.get("ba") and z >= st["ba"]:
            return 1
        if st.get("bb") and z <= st["bb"]:
            return -1
        if st.get("z") is not None and z != st["z"]:
            return 1 if z > st["z"] else -1
        return 0

    def _mins(self, now_ts):
        now = datetime.fromtimestamp(now_ts, TZ)
        return (now.hour * 60 + now.minute) - 9 * 60

    def _burst(self, st, now_ts, recent):
        """近一個視窗的成交值 ÷ 開盤以來每個視窗的平均成交值。"""
        mins = self._mins(now_ts)
        per_win = (st["pv"] * 1000 / max(1.0, mins * 60 / self.lc["big_window_sec"])) if st.get("pv") and mins > 0 else None
        return recent / per_win if per_win else None

    def _st(self, code):
        return self.state.setdefault(code, {"v": None, "z": None, "ts": None, "dir": 0, "win": deque(), "last_big": -1e9, "seen": False})

    def feed(self, q, now_ts):
        code, z, y = q["code"], q["z"], q["y"]
        self.feed_quote(q)
        if code not in self.T or z is None or not y:
            return []
        t, st, out = self.T[code], self._st(code), []
        if not q.get("est") and q.get("o") and q.get("h") and q.get("l"):   # 收盤時算暫定盤後檢討用
            st["ohlc"] = {"open": q["o"], "high": q["h"], "low": q["l"], "close": z}
            hm = datetime.fromtimestamp(now_ts, TZ).strftime("%H%M")      # 1 分 K（盤後存檔，之後回測停損用）
            b = st.setdefault("bars", {}).get(hm)
            st["bars"][hm] = [b[0], max(b[1], z), min(b[2], z), z, q.get("v")] if b else [z, z, z, z, q.get("v")]
        if self._mins(now_ts) >= self.lc["close_auction_min"]:
            return []   # 13:25 起是收盤集合競價、13:30 一次撮合：不是盤中交易，不再發任何通知
        if t.get("side") == "gap":
            return []   # 開盤跳空單：只記錄行情（網站現價、收盤結算），盤中不發其他通知
        prev_z = st["z"]
        label = f"{code} {t['name'] or q['name']}"
        pct = (z - y) / y * 100
        est = q.get("est", False)
        first = not st["seen"]
        if not est:
            st["seen"] = True
        # 1) 價格觸發（中間價是估的，不拿來觸發，避免沒成交就喊進場）
        side = t.get("side")
        if side == "long" and t.get("openMin") is not None and not est and ("open", code) not in self.sent:
            o = q.get("o") or z    # 開盤濾網：開盤價不在區間就今天不做（不再發進場提醒）
            self.sent.add(("open", code))
            if not (t["openMin"] <= o <= t["openMax"]):
                self.sent.add(("skip", code))
                g = (o - y) / y * 100
                out.append(f"🚫 {label} 開盤 {o:g}（{g:+.2f}%）不在 {t['openMin']:g}～{t['openMax']:g}，今天不做")
        if side in ("long", "short") and t.get("entry") and not est and ("skip", code) not in self.sent:
            lo_side = side == "long"
            hit_entry = z >= t["entry"] if lo_side else z <= t["entry"]
            hit_stop = z <= t["stop"] if lo_side else z >= t["stop"]
            hit_tgt = z >= t["target"] if lo_side else z <= t["target"]
            word = "做多" if lo_side else "做空"
            near = t["entry"] * (1 - self.lc["near_pct"] / 100) if lo_side else t["entry"] * (1 + self.lc["near_pct"] / 100)
            in_near = (near <= z < t["entry"]) if lo_side else (t["entry"] < z <= near)
            late = self._mins(now_ts) >= self.lc["last_entry_min"]   # 13:00 後不提醒新進場（來不及當沖出場）
            if in_near and not late and ("near", code) not in self.sent and ("entry", code) not in self.sent:
                self.sent.add(("near", code))
                dist = abs(z - t["entry"]) / t["entry"] * 100
                out.append(f"👀 {label} 接近{word}進場價 現價 {z:g}，距進場 {t['entry']:g} 還差 {dist:.2f}%")
            if hit_entry and not late and ("entry", code) not in self.sent:
                self.sent.add(("entry", code))
                o = q.get("o")
                opened_past = (o >= t["entry"] if lo_side else o <= t["entry"]) if o else first
                gap = ""
                if opened_past:   # 開盤就越過進場價：依規則不追，之後的停損／目標只當參考
                    self.sent.add(("gapskip", code))
                    og = f"開盤 {o:g}（{(o - y) / y * 100:+.1f}%）" if o else "開盤"
                    gap = f"（{og}已跳空越過進場價，依規則不追）"
                if lo_side and z >= y * 1.1 * (1 - self.lc["limit_near_pct"] / 100):
                    gap += "（⚠️ 接近漲停，不追）"
                if not lo_side:
                    gap += self._short_warn(pct, now_ts, entry=True)
                out.append(f"🎯 {label} {word}進場價到了 現價 {z:g}（進場 {t['entry']:g}／損 {t['stop']:g}／標 {t['target']:g}）{gap}")
            if hit_stop and ("entry", code) in self.sent and ("stop", code) not in self.sent:
                self.sent.add(("stop", code))
                out.append(f"🛑 {label} 觸及停損 現價 {z:g}（停損 {t['stop']:g}）" + ("（開盤跳空未進場，僅參考）" if ("gapskip", code) in self.sent else ""))
            if hit_tgt and ("entry", code) in self.sent and ("tgt", code) not in self.sent:
                self.sent.add(("tgt", code))
                out.append(f"✅ {label} 到達目標 現價 {z:g}（目標 {t['target']:g}）" + ("（開盤跳空未進場，僅參考）" if ("gapskip", code) in self.sent else ""))
        # 1b) 自訂到價提醒（config.live.price_alerts）
        for i, a in enumerate(self.lc["price_alerts"]):
            _k = ("pa", a.get("id") or i)
            if est or str(a.get("code")) != code or _k in self.sent:
                continue
            p = float(a["price"])
            if (a.get("dir", "up") == "up" and z >= p) or (a.get("dir") == "down" and z <= p):
                self.sent.add(_k)
                _lab = (a.get("label") + " ") if a.get("label") else ""
                out.append(f"🔔 {label} 到價 {_lab}{'突破' if a.get('dir', 'up') == 'up' else '跌破'} {p:g}，現價 {z:g}")
        # 2) 漲跌幅跨階
        for sign in ((1, -1) if not est else ()):  # 一次跨好幾階只通知最高那階，低階標記成已通知
            hit = [stp for stp in self.lc["pct_steps"] if sign * pct >= stp]
            fresh = [stp for stp in hit if ("pct", code, sign * stp) not in self.sent]
            for stp in hit:
                self.sent.add(("pct", code, sign * stp))
            if fresh:
                out.append(f"{'📈' if sign > 0 else '📉'} {label} 漲跌幅 {pct:+.1f}% 現價 {z:g}")
        # 0) 當日均價線（VWAP）：用累計量的增量 × 當下成交價估算；第一次看到時用開盤價估前面的量
        if not est:
            if st.get("vv") is None:
                st["vv"], st["pv"] = q["v"], q["v"] * (q.get("o") or z)
            elif q["v"] > st["vv"]:
                st["pv"] += (q["v"] - st["vv"]) * z
                st["vv"] = q["v"]
        # 3) 大額成交（用累計量的增量估算）；距上次觀察超過一個視窗（例如中間連線失敗）就只更新基準，
        #    不然好幾分鐘的累積量會被當成「一瞬間的大單」
        gap_ok = st["ts"] is not None and now_ts - st["ts"] <= self.lc["big_window_sec"]
        if not st["v"]:   # 當天第一筆成交量＝開盤集合競價（一次撮合），不是盤中大單：只當基準
            gap_ok = False
        if gap_ok and st["v"] is not None and q["v"] > st["v"]:
            dv = (q["v"] - st["v"]) * 1000 * z          # 張→股→金額
            st["win"].append((now_ts, dv, 0 if est else self._side(z, st)))
        st["v"], st["z"], st["ts"] = q["v"], z, now_ts
        bk = q.get("book") or {}
        st["bb"] = bk["bid"][0][0] if bk.get("bid") and bk["bid"][0][0] else None
        st["ba"] = bk["ask"][0][0] if bk.get("ask") and bk["ask"][0][0] else None
        w = st["win"]
        while w and now_ts - w[0][0] > self.lc["big_window_sec"]:
            w.popleft()
        tot = sum(x[1] for x in w)
        if tot >= self.thr(code, "big") and now_ts - st["last_big"] >= self.lc["big_cooldown_sec"]:
            st["last_big"] = now_ts
            buy = sum(x[1] for x in w if x[2] > 0)
            sell = sum(x[1] for x in w if x[2] < 0)
            mid = tot - buy - sell
            lean = "外盤為主" if buy > sell * 1.3 + mid else "內盤為主" if sell > buy * 1.3 + mid else "內外盤均衡"
            if lean == "內盤為主":
                st["bigSellTs"] = now_ts
            rough = "，取樣少僅粗估" if len(w) < 3 else ""
            out.append(f"💰 {label} 近{self.lc['big_window_sec']}秒成交 {tot / 1e8:.2f} 億（{lean}：外盤 {buy / 1e8:.2f}／內盤 {sell / 1e8:.2f}"
                       + (f"／不明 {mid / 1e8:.2f}" if mid > 0 else "") + f"{rough}），現價 {z:g}（{pct:+.1f}%）")
            self._event(now_ts, type="big", code=code, name=t["name"] or q["name"], val=round(tot), buy=round(buy), sell=round(sell),
                        lean=lean, z=z, pct=round(pct, 2))
        # 開盤區間（ORB）：前 N 分鐘用當日高低記錄。開盤時 MIS 常回「-」（沒有成交價），
        # 只在有成交價時記錄會漏掉、區間變成一個價位，所以這裡不看 est
        if t.get("side") == "long" and q.get("h") and q.get("l") and 0 <= self._mins(now_ts) < self.lc["orb_min"]:
            st["orH"] = max(st.get("orH") or 0, q["h"])
            st["orL"] = min(st.get("orL") or q["l"], q["l"])
        # 5) 做多候選的盤中策略訊號
        if not est and t.get("side") == "long":
            out += self._strategies(q, t, st, label, z, y, pct, now_ts, tot)
        if not est and t.get("side") == "short":
            out += self._short_signals(q, t, st, label, z, pct, now_ts, tot, prev_z)
        # 4) 委買／委賣大單（最佳五檔裡單一價位的掛單金額）：同一檔同一邊合併成一則；
        #    冷卻期內只有出現比上次最大掛單大一倍以上的才再通知（避免同一批掛單每個價位各發一則）
        if not est:
            walls = st.setdefault("walls", {})
            wthr = self.thr(code, "wall")
            for side, word in (("bid", "委買"), ("ask", "委賣")):
                big = [(price, size, size * 1000 * price) for price, size in (q.get("book") or {}).get(side, [])
                       if price and size and size * 1000 * price >= wthr]
                if not big:
                    continue
                last_ts, last_max = walls.get(side, (-1e9, 0))
                top = max(v for _, _, v in big)
                if now_ts - last_ts < self.lc["wall_cooldown_sec"] and top < last_max * 2:
                    continue
                walls[side] = (now_ts, top)
                big.sort(key=lambda x: x[0], reverse=(side == "bid"))   # 由最接近成交價的開始列
                lst = "、".join(f"{price:g}×{size:,.0f}張" for price, size, _ in big)
                tot = sum(v for _, _, v in big)
                out.append(f"🧱 {label} {word}大單 {lst}（共約 {tot / 1e8:.2f} 億），現價 {z:g}（{pct:+.1f}%）")
                for price, size, val in big:
                    self._event(now_ts, type="wall", code=code, name=t["name"] or q["name"], side=side, price=price,
                                size=size, val=round(val), z=z, pct=round(pct, 2))
        return out


    def _strategies(self, q, t, st, label, z, y, pct, now_ts, recent):
        lc, out = self.lc, []
        if self._mins(now_ts) >= lc["last_entry_min"]:
            return out
        now = datetime.fromtimestamp(now_ts, TZ)
        mins = (now.hour * 60 + now.minute) - (9 * 60)            # 開盤後幾分鐘
        vwap = st["pv"] / st["vv"] if st.get("vv") else None
        lim = y * 1.1
        near_lim = z >= lim * (1 - lc["limit_near_pct"] / 100)
        warn = "；⚠️ 接近漲停，不追" if near_lim else ""
        vw = f"，均價 {vwap:.2f}" if vwap else ""
        # 量增：近一個視窗的成交值 ÷ 開盤以來每個視窗的平均成交值
        per_win = (st["pv"] * 1000 / max(1.0, mins * 60 / lc["big_window_sec"])) if st.get("pv") and mins > 0 else None
        burst = recent / per_win if per_win else None
        vol_ok = burst is not None and burst >= lc["vol_burst"]
        code = q["code"]

        skipped = ("skip", code) in self.sent   # 開盤濾網已判今天不做：策略訊號照發但註明只供參考

        def sig(kind, text):
            self._event(now_ts, type="sig", sig=kind, code=code, name=t["name"] or q["name"], z=z, pct=round(pct, 2),
                        vwap=round(vwap, 2) if vwap else None, **({"skip": True} if skipped else {}))
            out.append(text + warn + ("（開盤不在濾網區間，今天不做，僅參考）" if skipped else ""))

        # 開盤量能
        if mins >= lc["open_vol_min"] and ("openvol", code) not in self.sent and t.get("avgVal") and st.get("pv"):
            self.sent.add(("openvol", code))
            val = st["pv"] * 1000
            if val >= t["avgVal"] * lc["open_vol_ratio"] and pct > 0:   # 量大但下跌不是做多訊號
                sig("量能", f"🔊 {label} 開盤 {mins} 分鐘成交 {val / 1e8:.2f} 億，已是近5日均量的 {val / t['avgVal'] * 100:.0f}%（量能明顯放大），現價 {z:g}（{pct:+.1f}%）")
        # ORB：開盤 N 分鐘內的區間在 feed() 記錄（含沒有成交價的報價）；之後突破區間高點且量增
        if mins < lc["orb_min"]:
            return out
        if st.get("orH") and ("orb", code) not in self.sent and z > st["orH"] and vol_ok:
            self.sent.add(("orb", code))
            far = (z / st["orH"] - 1) * 100
            late = f"；已離突破點 {far:.1f}%，不追" if far >= lc["orb_far_pct"] and not near_lim else ""
            sig("ORB", f"🟢 {label} ORB 突破開盤 {lc['orb_min']} 分鐘高點 {st['orH']:g}（區間 {st['orL']:g}～{st['orH']:g}），量增 {burst:.1f} 倍，現價 {z:g}（{pct:+.1f}%）{vw}{late}")
        if mins < int(lc["strat_start"][3:]) + (int(lc["strat_start"][:2]) - 9) * 60 or not vwap:
            return out
        # 均價線回測不破
        band, go = lc["vwap_band_pct"] / 100, lc["vwap_go_pct"] / 100
        if z > vwap * (1 + band):
            st["vwUp"] = True
        if st.get("vwUp") and vwap * (1 - band) <= z <= vwap * (1 + band):
            st["vwTouch"] = True
        if z < vwap * (1 - 3 * band):
            st["vwUp"] = st["vwTouch"] = False                     # 跌破均價線：重來
        if st.get("vwTouch") and z >= vwap * (1 + go) and now_ts - st.get("vwLast", -1e9) >= lc["vwap_cooldown_sec"]:
            st["vwTouch"], st["vwLast"] = False, now_ts
            sig("均價線", f"📐 {label} 回測均價線 {vwap:.2f} 不破、再轉強，現價 {z:g}（{pct:+.1f}%）")
        # N 字：先漲 → 回檔守均價線 → 放量過前高
        hi = q.get("h") or z
        if hi >= y * (1 + lc["n_rise_pct"] / 100):
            if z <= hi * (1 - lc["n_pull_pct"] / 100) and z >= vwap:
                if not st.get("nPull"):
                    st["nPull"], st["nHigh"], st["nLow"] = True, hi, z
                st["nLow"] = min(st["nLow"], z)
            elif z < vwap:
                st["nPull"] = False                                # 跌破均價線：支撐失守
        if st.get("nPull") and z > st["nHigh"] and vol_ok and ("n", code) not in self.sent:
            self.sent.add(("n", code))
            st["nPull"] = False
            sig("N字", f"⚡ {label} N字突破：前高 {st['nHigh']:g}（漲 {(st['nHigh'] / y - 1) * 100:.1f}%）回檔到 {st['nLow']:g} 守住均價線，再放量（{burst:.1f} 倍）過前高，現價 {z:g}（{pct:+.1f}%）")
        return out


    def _short_warn(self, pct, now_ts, entry=False):
        w, m = "", self.mkt()
        if entry and self._mins(now_ts) < self.lc["short_start_min"]:
            w += "（9:15 前先觀察，別急著空）"
        if pct >= self.lc["chase_pct"]:
            w += f"（⚠️ 漲幅已逾 {self.lc['chase_pct']:g}%，不追空）"
        if m["open_low"]:
            w += "（⚠️ 大盤開低，不追空）"
        return w

    def _short_signals(self, q, t, st, label, z, pct, now_ts, recent, prev_z):
        if self._mins(now_ts) >= self.lc["last_entry_min"]:
            return []
        lc, out, code = self.lc, [], q["code"]
        mins = self._mins(now_ts)
        # 急殺回補要一直記錄近 3 分鐘價格
        zs = st.setdefault("zs", deque())
        zs.append((now_ts, z))
        while zs and now_ts - zs[0][0] > lc["crash_sec"]:
            zs.popleft()
        if mins < lc["short_start_min"]:
            return out
        vwap = st["pv"] / st["vv"] if st.get("vv") else None
        burst = self._burst(st, now_ts, recent)
        warn = self._short_warn(pct, now_ts)
        below = vwap is not None and z < vwap
        vw = f"，均價 {vwap:.2f}" if vwap else ""

        def sig(kind, text, key=None, cool=None, add_warn=True):
            k = key or kind
            if now_ts - st.setdefault("sigTs", {}).get(k, -1e9) < (cool if cool is not None else lc["short_cooldown_sec"]):
                return
            st["sigTs"][k] = now_ts
            self._event(now_ts, type="sig", side="short", sig=kind, code=code, name=t["name"] or q["name"], z=z, pct=round(pct, 2),
                        vwap=round(vwap, 2) if vwap else None)
            out.append(text + (warn if add_warn else ""))

        # 爆量漲不動（買盤竭盡）
        if burst is not None and burst >= lc["short_burst"] and pct > -1 and prev_z is not None and z <= prev_z \
                and q.get("h") and z <= q["h"] * 0.995:
            sig("爆量不漲", f"🧯 {label} 爆量漲不動：量能 {burst:.1f} 倍但沒創高（高 {q['h']:g}），現價 {z:g}（{pct:+.1f}%）{vw}，可找空點")
        # 大單倒貨
        if st.get("bigSellTs") == now_ts and below:
            sig("大單倒貨", f"🔻 {label} 大單倒貨：近 {lc['big_window_sec']} 秒大額成交以內盤為主，價在均價線下，現價 {z:g}（{pct:+.1f}%）{vw}")
        # 五檔賣壓
        bk = q.get("book") or {}
        asks = sum(sz or 0 for _, sz in bk.get("ask", []))
        bids = sum(sz or 0 for _, sz in bk.get("bid", []))
        if len(bk.get("ask", [])) >= 3 and bids > 0 and asks / bids >= lc["ask_bid_ratio"] and below:
            sig("五檔賣壓", f"📉 {label} 五檔賣壓：委賣 {asks:,.0f} 張是委買 {bids:,.0f} 張的 {asks / bids:.1f} 倍，現價 {z:g}（{pct:+.1f}%）{vw}")
        if vwap:
            # 反彈均價線不過
            band, go = lc["vwap_band_pct"] / 100, lc["vwap_go_pct"] / 100
            if z < vwap * (1 - band):
                st["vdDown"] = True
            if st.get("vdDown") and vwap * (1 - band) <= z <= vwap * (1 + band):
                st["vdTouch"] = True
            if z > vwap * (1 + 3 * band):
                st["vdDown"] = st["vdTouch"] = False
            if st.get("vdTouch") and z <= vwap * (1 - go):
                st["vdTouch"] = False
                sig("反彈不過", f"📐 {label} 反彈到均價線 {vwap:.2f} 過不去、再轉弱，現價 {z:g}（{pct:+.1f}%）", cool=lc["vwap_cooldown_sec"])
            # 午盤：大盤開高走低時，弱勢股反彈後再轉弱
            pm = int(lc["pm_start"][:2]) * 60 + int(lc["pm_start"][3:]) - 9 * 60
            if mins >= pm and pct < 0 and below and self.mkt()["fade"]:
                st["pmLow"] = min(st.get("pmLow") or z, z)
                if z >= st["pmLow"] * (1 + lc["pm_bounce_pct"] / 100):
                    st["pmPeak"] = max(st.get("pmPeak") or z, z)
                if st.get("pmPeak") and z <= st["pmPeak"] * (1 - lc["pm_turn_pct"] / 100) and ("pm", code) not in self.sent:
                    self.sent.add(("pm", code))
                    sig("午盤空點", f"🎯 {label} 午盤大盤開高走低，弱勢股反彈到 {st['pmPeak']:g} 後再轉弱，現價 {z:g}（{pct:+.1f}%）{vw}")
        # 急殺回補（已經到做空進場價之後）
        if ("entry", code) in self.sent and zs:
            hi3 = max(x[1] for x in zs)
            if z <= hi3 * (1 - lc["crash_pct"] / 100):
                sig("急殺回補", f"⚡ {label} 急殺：{lc['crash_sec'] // 60} 分鐘內從 {hi3:g} 跌到 {z:g}（-{(1 - z / hi3) * 100:.1f}%），可考慮先回補",
                    key="crash", cool=600, add_warn=False)
        return out


class Mis:
    HOME = ["https://mis.twse.com.tw/stock/index?lang=zhHant", "https://mis.twse.com.tw/stock/index.jsp"]
    API = ["https://mis.twse.com.tw/stock/api/getStockInfo.jsp"]

    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.ready, self.notes = False, []

    def _get(self, url, timeout=15):
        req = urllib.request.Request(url, headers=UA)
        try:
            with self.op.open(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as ex:  # 讓錯誤訊息帶上網址，除錯才知道哪一個網址壞了
            raise RuntimeError(f"HTTP {ex.code} {url.split('?')[0]}") from None

    def _warm(self):
        """先開首頁拿 cookie；首頁網址改過也沒關係，失敗只記錄，不中斷。"""
        for u in self.HOME:
            try:
                self._get(u)
                self.notes.append(f"cookie OK: {u}")
                break
            except Exception as ex:  # noqa: BLE001
                self.notes.append(f"cookie 失敗: {redact(ex)[:120]}")
        self.ready = True

    def fetch(self, exch):
        if not self.ready:
            self._warm()
        q = "?ex_ch=" + urllib.parse.quote("|".join(exch), safe="|_.") + f"&json=1&delay=0&_={int(time.time() * 1000)}"
        last = None
        for base in self.API:
            try:
                raw = self._get(base + q)
                return raw, json.loads(raw.decode("utf-8", "replace")).get("msgArray", [])
            except Exception as ex:  # noqa: BLE001
                last = ex
        raise last


ALERTS_URL = "https://playhere888-cat.github.io/gongbei/data/alerts.json"


def fetch_alerts():
    """到價提醒清單（網站 data/alerts.json，盤中可即時增刪）；抓不到回 None。"""
    try:
        req = urllib.request.Request(ALERTS_URL, headers=UA)
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        out = []
        for a in d.get("alerts") or []:
            if a.get("code") and a.get("kind") == "levels":
                out.append({"id": str(a.get("id") or f"{a['code']}-levels"), "code": str(a["code"]),
                            "kind": "levels", "name": a.get("name", "")})
            elif a.get("code") and a.get("price"):
                out.append({"id": str(a.get("id") or f"{a['code']}-{a['price']}-{a.get('dir', 'up')}"),
                            "code": str(a["code"]), "price": float(a["price"]),
                            "dir": a.get("dir", "up"), "name": a.get("name", "")})
        return out
    except Exception:  # noqa: BLE001
        return None


def levels_for(stock, cfg):
    """隔日關鍵價位（樞紐 R2/R1/P/S1/S2）＋做多進場條件（進場/停損/目標），與網站個股頁同公式。"""
    from .screen import tick, round_down
    h, l, c = stock.get("h") or [], stock.get("l") or [], stock.get("c") or []
    if len(c) < 6:
        return []
    hi, lo, cl = h[-1], l[-1], c[-1]
    P = (hi + lo + cl) / 3
    R1, S1 = 2 * P - lo, 2 * P - hi
    R2, S2 = P + (hi - lo), P - (hi - lo)
    amps = [(h[i] - l[i]) / c[i - 1] * 100 for i in range(max(1, len(c) - 5), len(c)) if c[i - 1]]
    amp5 = sum(amps) / len(amps) if amps else None
    p = cfg.get("price", {})
    entry = round(hi + tick(hi), 2)
    if p.get("stop_amp") and amp5:
        stop = round_down(entry * (1 - p["stop_amp"] * amp5 / 100))
        target = round_down(min(entry * (1 + p["target_amp"] * amp5 / 100), cl * 1.1))
    else:
        low_stop = round_down(lo - tick(lo))
        lo_b, hi_b = p.get("low_stop_band", [0.97, 0.98])
        stop = low_stop if entry * lo_b <= low_stop <= entry * hi_b else round_down(entry * (1 - p.get("stop_pct", 0.02)))
        swing = max(h[-6:])
        target = round_down(min(max(swing, entry * (1 + p.get("target_min_pct", 0.03))), entry * (1 + p.get("target_max_pct", 0.05))))
    lv = [("進場價", entry, "up"), ("目標價", target, "up"), ("停損價", stop, "down"),
          ("R1 第一壓力", round(R1, 2), "up"), ("R2 第二壓力", round(R2, 2), "up"),
          ("S1 第一支撐", round(S1, 2), "down"), ("S2 第二支撐", round(S2, 2), "down"),
          ("P 樞紐（站上）", round(P, 2), "up"), ("P 樞紐（跌破）", round(P, 2), "down")]
    return [{"label": n, "price": v, "dir": d} for n, v, d in lv if v and v > 0]


def read_picks(picks_path="docs/picks.json"):
    try:
        with open(picks_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load_targets(cfg, picks_path="docs/picks.json", d=None):
    lc = live_cfg(cfg)
    T = {}
    if d is None:
        d = read_picks(picks_path)
    for side, key in (("long", "picks"), ("short", "shorts")):
        for p in d.get(key, []):
            T[p["symbol"]] = {"name": p["name"], "side": side, "entry": p["entryPrice"], "stop": p["stopPrice"],
                              "target": p["targetPrice"], "ex": "tse" if p["market"] == "TWSE" else "otc",
                              "openMin": p.get("openMin"), "openMax": p.get("openMax")}
    for code in list(lc["watch"]) + [a.get("code") for a in lc["price_alerts"]]:
        T.setdefault(str(code), {"name": "", "side": None, "ex": None})
    return T


def attach_avg(T, days=5):
    """每檔近 N 日平均成交值（元），用來調整大單門檻。讀 data/snapshots，失敗就不調整。"""
    try:
        from . import store
        snaps = [store.load(d) for d in store.dates()[-days:]]
    except Exception:  # noqa: BLE001
        return
    for code, t in T.items():
        vals = [s["quotes"][code]["value"] for s in snaps if s and code in s.get("quotes", {}) and s["quotes"][code].get("value")]
        if vals:
            t["avgVal"] = sum(vals) / len(vals)


EVENTS_PATH = os.path.join("docs", "data", "live_events.json")


def write_events(mon, day, ts=None):
    try:
        os.makedirs(os.path.dirname(EVENTS_PATH), exist_ok=True)
        with open(EVENTS_PATH, "w", encoding="utf-8") as f:
            json.dump({"date": day, "events": mon.events, "quotes": mon.quotes,
                       "index": mon.index_block(ts or time.time())}, f, ensure_ascii=False, separators=(",", ":"))
    except OSError:
        pass


MIN_DIR = os.path.join("data", "minutes")


def save_minutes(mon, day, run=None, keep=120):
    """監控名單的 1 分 K 存 data/minutes/D.json.gz（{代號: [[HHMM, 開, 高, 低, 收, 累計量], ...]}），保留 keep 天。"""
    import gzip
    bars = {c: [[hm] + v for hm, v in sorted(st["bars"].items())] for c, st in mon.state.items() if st.get("bars")}
    for c, u in mon.ustate.items():   # 全市場：[HHMM, 收, 累計量]
        if u.get("bars") and c not in bars:
            bars[c] = [[hm, v[0], v[1]] for hm, v in sorted(u["bars"].items())]
    if not bars:
        return None
    try:
        os.makedirs(MIN_DIR, exist_ok=True)
        path = os.path.join(MIN_DIR, f"{day}.json.gz")
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(bars, f, separators=(",", ":"))
        for old in sorted(x for x in os.listdir(MIN_DIR) if x.endswith(".json.gz"))[:-keep]:
            os.remove(os.path.join(MIN_DIR, old))
        if run:
            run.note(f"1 分 K 已存：{len(bars)} 檔")
        return path
    except OSError as ex:
        if run:
            run.note(f"1 分 K 存檔失敗：{ex!r}"[:200])
        return None


FLOW_DIR = os.path.join("data", "flow")


def save_flow(mon, day, summary, pick_summary=None):
    """大單打入／盤中選股訊號與到收盤的結果存 data/flow/D.json（累積後用來評估訊號好不好）。"""
    try:
        os.makedirs(FLOW_DIR, exist_ok=True)
        with open(os.path.join(FLOW_DIR, f"{day}.json"), "w", encoding="utf-8") as f:
            json.dump({"date": day, "summary": summary, "pickSummary": pick_summary,
                       "events": [e for e in mon.events if e.get("type") in ("flow", "pick")]},
                      f, ensure_ascii=False, separators=(",", ":"))
    except OSError:
        pass


def _taifex_post(path, body, cfg):
    req = urllib.request.Request(f"https://mis.taifex.com.tw/futures/api/{path}",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=cfg.get("timeout", 30)) as r:
        obj = json.loads(r.read().decode("utf-8"))
    return obj.get("RtData") or {} if str(obj.get("RtCode")) == "0" else None


def fetch_fut_quote(cfg, sess="day"):
    """台指期近月即時報價（期交所 MIS API；sess=day 日盤／night 夜盤）。失敗回 None（下輪再試，不擋監控）。"""
    mt, suf = ("0", "-F") if sess == "day" else ("1", "-M")
    body = {"MarketType": mt, "SymbolType": "F", "KindID": "1", "CID": "TXF", "ExpireMonth": "",
            "RowSize": "全部", "PageNo": "", "SortColumn": "", "AscDesc": "A"}
    try:
        data = _taifex_post("getQuoteList", body, cfg)
        if data is None:
            return None
        near = next((x for x in data.get("QuoteList") or []
                     if re.fullmatch(r"TXF[A-Z]\d" + suf, x.get("SymbolID", ""))), None)
        if not near:
            return None
        return {"name": near.get("DispCName"), "sym": near.get("SymbolID"), "sess": sess,
                "last": num(near.get("CLastPrice")), "ref": num(near.get("CRefPrice")),
                "diff": num(near.get("CDiff")), "rate": num(near.get("CDiffRate")), "time": near.get("CTime"),
                "date": near.get("CDate"), "vol": int(num(near.get("CTotalVolume")) or 0)}
    except Exception:  # noqa: BLE001 即時報價失敗不擋監控
        return None


def seed_fut_ticks(cfg, sess="night"):
    """抓期交所現成的 1 分 K 當底（夜盤監控分段啟動時接續整晚走勢）。回 (ticks, 累計量)。"""
    q = fetch_fut_quote(cfg, sess)
    if not q or not q.get("sym"):
        return [], 0
    try:
        d = _taifex_post("getChartData1M", {"SymbolID": q["sym"]}, cfg) or {}
        ticks = [[t[0][:4], num(t[4]), int(num(t[5]) or 0)] for t in d.get("Ticks") or [] if len(t) >= 6 and num(t[4])]
        return ticks, q.get("vol") or 0
    except Exception:  # noqa: BLE001
        return [], 0


def _finish_run(run):
    run.write()
    print(f"\n=== {run.name}: {run.summary()} ===")
    return 1 if run.failed_critical() else 0


def refresh_close_index(mon, day, mis=None):
    """指數正式收盤約 13:33 才出（13:30 那筆還不是收盤）：夜盤啟動時向 MIS 再抓一次同一天的加權／櫃買指數蓋掉。"""
    try:
        _raw, arr = (mis or Mis()).fetch(["tse_t00.tw", "otc_o00.tw"])
    except Exception:  # noqa: BLE001
        return None
    out = []
    for m in arr or []:
        d = str(m.get("d") or "")
        if len(d) != 8 or f"{d[:4]}-{d[4:6]}-{d[6:]}" != day:
            continue
        q = parse_msg(m)
        if not q.get("z"):
            continue
        if m.get("c") == "t00":
            mon.index = q
        elif m.get("c") == "o00":
            mon.otc = q
        else:
            continue
        out.append(f"{m.get('c')} {q['z']}（{q.get('t', '')}）")
    return "、".join(out) or None


def run_futnight(cfg, args, sleep=time.sleep, now_fn=lambda: datetime.now(TZ), mis=None):
    """夜盤即時監控：15:00～05:00 每 30 秒抓台指期夜盤，寫即時檔供網站更新（不發 Discord）。"""
    run = Run("futnight")
    now = now_fn()
    end = night_end(now)
    if end is None:
        # 提早啟動（排程設在開盤前 5 分鐘）：等到下一個夜盤起點再開始，開盤即更新
        for hh in (15, 21, 3):
            nxt = now.replace(hour=hh, minute=0, second=0, microsecond=0)
            if now < nxt <= now + timedelta(minutes=35):
                run.note(f"提早啟動，等到 {hh:02d}:00 夜盤開盤")
                sleep(max(1.0, (nxt - now_fn()).total_seconds()))
                now = now_fn()
                end = night_end(now)
                break
    if end is None:
        run.note("不在夜盤時段（15:00～05:00），不啟動")
        return _finish_run(run)
    mon = Monitor({}, live_cfg(cfg))
    keep_day = _keep_day_session(mon, now)
    if keep_day:
        run.note(f"保留 {keep_day} 日盤的大單訊號、個股收盤價與指數（夜盤只更新台指期）")
        fixed = refresh_close_index(mon, keep_day, mis)
        if fixed:
            run.note(f"指數改用正式收盤：{fixed}")
    ticks, vol = seed_fut_ticks(cfg, "night")
    if ticks:
        mon.fut_ticks, mon._fut_vol = ticks, vol
        run.note(f"已接續夜盤分K {len(ticks)} 根")
    stats = {"polls": 0, "fail": 0}
    day = now.strftime("%Y-%m-%d")
    while now_fn() < end:
        t0 = now_fn()
        q = fetch_fut_quote(cfg, "night")
        if q:
            stats["polls"] += 1
            mon.feed_fut(q, t0.timestamp())
            if q.get("date") and len(q["date"]) == 8 and not keep_day:
                day = f"{q['date'][:4]}-{q['date'][4:6]}-{q['date'][6:]}"
            write_events(mon, keep_day or day, t0.timestamp())
        else:
            stats["fail"] += 1
        sleep(max(1.0, 30 - (now_fn() - t0).total_seconds()))
    write_events(mon, keep_day or day, now_fn().timestamp())
    run.note(f"夜盤監控結束：成功 {stats['polls']} 次、失敗 {stats['fail']} 次、分K {len(mon.fut_ticks)} 根")
    return _finish_run(run)


def _keep_day_session(mon, now):
    """夜盤會重寫 live_events.json：同一天（15:00 後的日盤收盤日；凌晨則是前一個日盤）的盤中大單／訊號、
    個股收盤價、加權／櫃買指數要留著，網站在晚上收盤快照進來前才不會退回前一天的資料。回傳保留的日期。"""
    try:
        with open(EVENTS_PATH, encoding="utf-8") as f:
            prev = json.load(f)
    except (OSError, ValueError):
        return None
    d = prev.get("date")
    day0 = (now - timedelta(hours=5)).date()          # 凌晨 03:00 那段算前一天
    if not d or d < (day0 - timedelta(days=4)).isoformat() or d > now.date().isoformat():
        return None
    if not (prev.get("events") or prev.get("quotes")):
        return None
    mon.events = list(prev.get("events") or [])
    mon.quotes = dict(prev.get("quotes") or {})
    ix = prev.get("index") or {}
    mon.index, mon.otc = ix.get("twse") or mon.index, ix.get("tpex") or mon.otc
    return d


def night_end(now):
    """夜盤監控的結束時間：15:00 後啟動→隔天 05:05；凌晨啟動→當天 05:05；白天啟動→None（不在夜盤時段）。"""
    if now.hour >= 15:
        return (now + timedelta(days=1)).replace(hour=5, minute=5, second=0, microsecond=0)
    if now.hour < 5 or (now.hour == 5 and now.minute < 5):
        return now.replace(hour=5, minute=5, second=0, microsecond=0)
    return None


def resolve_ex(T):
    """自訂代號不知道上市還上櫃：兩種都問，MIS 查不到的會回空。"""
    ex = []
    for code, t in T.items():
        for m in ([t["ex"]] if t.get("ex") else ["tse", "otc"]):
            ex.append(f"{m}_{code}.tw")
    return ex + ["tse_t00.tw", "otc_o00.tw"]   # 加權＋櫃買指數：大盤判斷＋網站即時顯示


def dc_send(text, stats, alerts=False):
    _url = os.environ.get("DISCORD_WEBHOOK_ALERTS") if alerts else None
    if not _url and not os.environ.get("DISCORD_WEBHOOK_URL"):
        stats["dc_skipped"] += 1
        return False
    try:
        output.post_discord(text, username="到價提醒" if alerts else "當沖即時監控", url=_url)
        stats["sent"] += 1
        return True
    except Exception as ex:  # noqa: BLE001
        stats["dc_fail"] += 1
        stats["last_dc_error"] = redact(repr(ex))[:200]
        return False


def hm(s, base):
    h, m = map(int, s.split(":"))
    return base.replace(hour=h, minute=m, second=0, microsecond=0)


class GapWatch:
    """開盤跳空：開盤後抓候選池的開盤價，漲 7%～9.5% 做空（主要）、跌 7%～9.5% 買進（參考）推播，13:20 提醒收盤出場。"""

    def __init__(self, gap, today):
        self.gap = gap if gap and gap.get("universe") else None
        self.opens, self.picked, self.done, self.reminded, self.today = {}, [], False, False, today
        self.pending = [u["symbol"] for u in (self.gap or {}).get("universe", [])]
        self.ex = {u["symbol"]: ("tse" if u["market"] == "TWSE" else "otc") for u in (self.gap or {}).get("universe", [])}

    def scan(self, mis, now):
        """抓還沒開盤價的；回傳新入選的單。"""
        from .screen import gap_picks
        if not self.gap or self.done:
            return []
        todo = [c for c in self.pending if c not in self.opens]
        for i in range(0, len(todo), 40):
            try:
                _raw, arr = mis.fetch([f"{self.ex[c]}_{c}.tw" for c in todo[i:i + 40]])
            except Exception:  # noqa: BLE001
                continue
            for m in arr or []:
                q = parse_msg(m)
                if q.get("code") and q.get("o"):
                    self.opens[q["code"]] = {"open": q["o"]}
        gl, gs = gap_picks(self.gap, self.opens)
        have, n, new = {p["symbol"] for p in self.picked}, self.gap["rules"]["max_per_side"], []
        for side, lst in (("long", gl), ("short", gs)):
            room = n - sum(p["side"] == side for p in self.picked)
            new += [p for p in lst if p["symbol"] not in have][:max(0, room)]
        self.picked += new
        if now.strftime("%H:%M") >= "09:02" or len(self.opens) >= len(self.pending):
            self.done = True
        return new

    @staticmethod
    def text(picks, late=False):
        S = [p for p in picks if p["side"] == "short"]
        L = [p for p in picks if p["side"] == "long"]
        row = lambda p: f"{p['symbol']} {p['name']} 開 {p['open']:g}（{p['gap']:+.2f}%，昨收 {p['prevClose']:g}）"
        out = ["🎯 開盤跳空選股" + ("（補充：較晚開出）" if late else "") + "（每檔 1 張，13:25～13:30 收盤集合競價出場）"]
        if S:
            out.append("🟩 做空（主要）：開盤漲 7%～9.5% → 開盤賣、收盤買回")
            out += ["　" + row(p) for p in S]
            out.append("　⚠️ 3 年回測每筆約 −0.6%（收盤常鎖漲停買不回），請控制部位")
        if L:
            out.append("🟥 參考：開盤跌 7%～9.5% → 開盤買、收盤賣（3 年回測每筆約 +1.5%～2%）")
            out += ["　" + row(p) for p in L]
        return "\n".join(out)


def run_live(cfg, args, sleep=time.sleep, now_fn=lambda: datetime.now(TZ), mis=None):
    run = Run("live")
    lc = live_cfg(cfg)
    stats = {"polls": 0, "fail": 0, "max_streak": 0, "alerts": 0, "sent": 0, "dc_fail": 0, "dc_skipped": 0, "last_error": None, "last_dc_error": None}
    run.stats = stats
    today = now_fn()
    if today.strftime("%Y-%m-%d") in cfg.get("skip_dates", []) or today.weekday() >= 5:
        run.note("今天不是交易日，不啟動即時監控")
        return finish(run, stats)
    start, opening, end = hm(lc["start"], today), hm(lc["open"], today), hm(lc["end"], today)
    if today >= end:  # 排程延遲或收盤後才手動執行：不要再送「啟動／結束」兩則空通知
        run.note(f"已過 {lc['end']} 收盤監控時間，不啟動")
        return finish(run, stats)
    with run.step("load_targets", critical=True) as st:
        picks = read_picks()
        T = load_targets(cfg, d=picks)
        attach_avg(T)
        _g = picks.get("gap") if picks.get("tradeDate") == today.strftime("%Y-%m-%d") else None
        if _g:   # 用現行規則（策略調整後，已產生的候選池也跟著用新規則）
            from .screen import gap_cfg
            _g = {**_g, "rules": {**_g.get("rules", {}), **{k: v for k, v in gap_cfg(cfg).items() if k not in ("enabled", "price_min", "value20_min")}}}
        gw = GapWatch(_g, today)
        st.info("開盤跳空候選池", len(gw.pending))
        st.info("大單門檻（萬元）", {c: round(Monitor(T, lc).thr(c, "big") / 1e4) for c in T})
        st.info("候選日期", picks.get("tradeDate"))
        st.info("監控檔數", len(T))
        stale = bool(picks) and picks.get("tradeDate") != today.strftime("%Y-%m-%d")
        if stale:
            st.warn(f"picks.json 是 {picks.get('tradeDate')} 的候選，不是今天的", "早上 screen 可能還沒跑完或失敗；看 debug-screen.html")
        st.info("名單", {c: (t["side"] or "自訂") for c, t in T.items()})
        if not T:
            st.warn("沒有候選可監控（強偏空歸零或無候選）", "仍啟動：只供應指數與全清單即時股價給網站，不發個股通知")
    if run.failed_critical():
        return finish(run, stats)
    mon, mis, exch = Monitor(T, lc), mis or Mis(), resolve_ex(T)
    # 網站即時股價：收錄清單（market.json 的股票）分批抓 MIS，約每分鐘更新一輪
    uni_chunks = []
    STOCKS = {}
    try:
        with open(os.path.join(os.path.dirname(EVENTS_PATH), "market.json"), encoding="utf-8") as f:
            _mk = json.load(f)
        STOCKS = {str(x.get("code")): x for x in (_mk.get("stocks") or [])}
        _codes = [f"{'tse' if s.get('mkt') == 'TWSE' else 'otc'}_{s['code']}.tw"
                  for s in (_mk.get("stocks") or []) if s.get("code") and s["code"] not in T]
        for s in _mk.get("stocks") or []:
            t5 = [x for x in (s.get("t") or [])[-5:] if x]
            mon.uinfo[s.get("code")] = {"name": s.get("name"), "x": s.get("x") or [], "dt": (s.get("e") or {}).get("dt", True),
                                        "dts": (s.get("e") or {}).get("dts", False),
                                        "avgVal": sum(t5) / len(t5) * 1e6 if t5 else None}   # t：成交值（百萬元）
        uni_chunks = [_codes[i:i + 40] for i in range(0, len(_codes), 40)]
    except Exception:  # noqa: BLE001  拿不到清單就只供應監控名單的即時價
        uni_chunks = []
    if now_fn() < start:
        # 台指期 08:45 開盤：等待期間先抓期貨分K寫即時檔，開盤立即更新
        fut_open = hm("08:45", today)
        run.note(f"等到 {lc['start']} 才開始個股監控；08:45 起先更新台指期")
        while now_fn() < start:
            if now_fn() >= fut_open:
                q = fetch_fut_quote(cfg, "day")
                if q:
                    mon.feed_fut(q, now_fn().timestamp())
                    write_events(mon, today.strftime("%Y-%m-%d"), now_fn().timestamp())
                sleep(30)
            else:
                sleep(max(1.0, min(30.0, (fut_open - now_fn()).total_seconds())))
    with run.step("mis_probe", critical=True) as st:
        try:
            raw, arr = mis.fetch(exch)
        except Exception as ex:  # noqa: BLE001
            st.info("連線過程", getattr(mis, "notes", []))
            die(st, f"連不上 MIS：{redact(repr(ex))[:300]}", "看「連線過程」知道是首頁還是 API 網址出錯；404=網址改了，403/連線逾時=被擋")
        run.save_raw("mis_probe", raw)
        st.info("連線過程", getattr(mis, "notes", []))
        st.info("回傳筆數", len(arr))
        st.info("第一筆（欄位）", arr[0] if arr else None)
        if not arr:
            die(st, "MIS 回傳空資料", "可能休市、被擋或代號格式錯；看 debug/raw/ 的原始回應")
        got = {m.get("c") for m in arr}
        missing = [c for c in T if c not in got]
        if missing:
            st.warn(f"這些代號 MIS 沒回資料：{missing}", "確認代號與上市／上櫃")
    if run.failed_critical():
        dc_send("⚠️ 即時監控啟動失敗：連不上 MIS，請看除錯報告 debug-live.html", stats)
        return finish(run, stats)
    dc_send(("⚠️ 注意：候選不是今天的（picks.json 日期 " + str(picks.get("tradeDate")) + "）\n" if stale else "") +
            f"📡 即時監控啟動：{len(T)} 檔（做多 {sum(1 for t in T.values() if t['side'] == 'long')}、做空 "
            f"{sum(1 for t in T.values() if t['side'] == 'short')}、自訂 {sum(1 for t in T.values() if not t['side'])}），"
            f"到 {lc['end']}。通知：接近進場／進場／停損／目標、漲跌幅 ±{'/'.join(map(str, lc['pct_steps']))}%、"
            f"{lc['big_window_sec']}秒大額成交與委買賣大單（門檻依各檔均量調整）；做多策略 09:05 後、做空訊號 09:15 後。" + ("；全市場大單打入（多／空）約每分鐘掃一次" + ("；09:30～12:30 盤中選股訊號（強勢貼近最高／弱勢貼近最低＋量增）" if lc["pick"] else "") + "。" if lc["flow"] and uni_chunks else ""), stats)
    last_report, quiet_polls, streak, alerted = now_fn(), 0, 0, False
    while now_fn() < end:
        t0 = now_fn()
        if t0 < opening:  # 09:00 前是試撮，價格不是成交價，不輪詢也不通知
            sleep(min(lc["poll_sec"], max(1.0, (opening - t0).total_seconds())))
            continue
        try:
            raw, arr = mis.fetch(exch)
        except Exception as ex:  # noqa: BLE001
            stats["fail"] += 1
            streak += 1
            stats["max_streak"] = max(stats["max_streak"], streak)
            stats["last_error"] = redact(repr(ex))[:300]
            mis.ready = False
            if streak >= lc["max_failures"]:
                if stats["polls"] == 0:
                    dc_send(f"⚠️ 即時監控：連續失敗 {streak} 次、從未成功，已停止，請看除錯報告", stats)
                    break
                if not alerted:
                    alerted = True
                    dc_send(f"⚠️ 即時監控：MIS 連續失敗 {streak} 次，持續重試中（{stats['last_error'][:120]}）", stats)
            arr = None
        if arr is not None:
            if alerted:
                dc_send(f"✅ 即時監控：MIS 恢復連線（中斷 {streak} 次）", stats)
            streak, alerted = 0, False
            stats["polls"] += 1
            ts = now_fn().timestamp()
            active = False
            for m in arr:
                if m.get("c") == "t00":
                    mon.index = parse_msg(m)
                    continue
                if m.get("c") == "o00":
                    mon.otc = parse_msg(m)
                    continue
                try:  # 單筆格式怪異只略過那一筆，不要整輪作廢
                    q = parse_msg(m)
                    texts = mon.feed(q, ts)
                except Exception as ex:  # noqa: BLE001
                    stats["last_error"] = redact(f"parse {m.get('c')}: {ex!r}")[:300]
                    continue
                active = active or q["v"] > 0
                for text in texts:
                    stats["alerts"] += 1
                    dc_send(text, stats, alerts=("到價" in text))
                    print("🔔", text)
            quiet_polls = 0 if active else quiet_polls + 1
            if quiet_polls * lc["poll_sec"] > 900 and now_fn() > opening + timedelta(minutes=15):
                run.note("開盤後 15 分鐘仍沒有任何成交量：可能休市，提早結束")
                break
            if gw.gap and not gw.done and now_fn() >= opening + timedelta(seconds=20):
                late = bool(gw.picked)
                new = gw.scan(mis, now_fn())
                for p in new:
                    T[p["symbol"]] = {"name": p["name"], "side": "gap", "ex": gw.ex[p["symbol"]]}
                    mon._event(ts, type="gap", code=p["symbol"], name=p["name"], side=p["side"], z=p["open"], pct=p["gap"])
                if new:
                    exch = resolve_ex(T)
                    stats["alerts"] += 1
                    dc_send(GapWatch.text(new, late), stats)
                elif gw.done and not gw.picked:
                    dc_send("🎯 開盤跳空選股：今天沒有開盤漲／跌 7%～9.5% 的股票，跳空單今天不做", stats)
            if gw.picked and not gw.reminded and now_fn() >= hm("13:20", today):
                gw.reminded = True
                rows = []
                for p in gw.picked:
                    z = (mon.state.get(p["symbol"]) or {}).get("z") or (mon.quotes.get(p["symbol"]) or {}).get("p")
                    r = ((z / p["open"] - 1) * 100 if p["side"] == "long" else (p["open"] / z - 1) * 100) if z else None
                    rows.append(f"{'空' if p['side'] == 'short' else '買'} {p['symbol']} {p['name']} 開 {p['open']:g} → 現 {z if z else '—'}" + (f"（{r:+.2f}%）" if r is not None else ""))
                dc_send("⏰ 開盤跳空部位：13:25～13:30 收盤集合競價出場（做多賣出／做空買回）\n" + "\n".join(rows), stats)
            if stats["polls"] % 2 == 1:   # 台指期約每 30 秒抓一次（網站即時圖用）
                mon.feed_fut(fetch_fut_quote(cfg), ts)
            if stats["polls"] % 4 == 3:   # 到價提醒清單約每分鐘同步一次（盤中新增即生效）
                _al = fetch_alerts()
                if _al is not None:
                    _new_ids = {_a["id"] for _a in _al}
                    _kept = []
                    for _a in lc["price_alerts"]:
                        _pid = _a.get("parent") or _a.get("id")
                        if _pid and _pid not in _new_ids:
                            mon.sent.discard(("pa", _a.get("id")))
                            if not _a.get("parent"):
                                dc_send(f"🔕 到價提醒已刪除：{_a['code']} {_a.get('name', '')} {_a.get('price', 0):g}，不再通知", stats, alerts=True)
                        else:
                            _kept.append(_a)
                    lc["price_alerts"] = _kept
                    _have = {_a.get("id") for _a in lc["price_alerts"]}
                    _parents = {_a.get("parent") for _a in lc["price_alerts"]}
                    for _a in _al:
                        if _a.get("kind") == "levels":
                            if _a["id"] in _parents:
                                continue
                            _stk = STOCKS.get(_a["code"]) or {}
                            _lvs = levels_for(_stk, cfg)
                            if not _lvs:
                                continue
                            for _lv in _lvs:
                                lc["price_alerts"].append({"id": f"{_a['id']}-{_lv['label']}", "parent": _a["id"],
                                                           "code": _a["code"], "name": _a.get("name", ""), **_lv})
                            if _a["code"] not in T:
                                T[_a["code"]] = {"name": _a.get("name", ""), "side": None, "ex": None}
                                exch = resolve_ex(T)
                            dc_send("🔔 關鍵價位提醒已啟用：" + _a["code"] + " " + _a.get("name", "") + "（" +
                                    "、".join(f"{_lv['label']} {_lv['price']:g}" for _lv in _lvs) + "）", stats, alerts=True)
                        elif _a["id"] not in _have:
                            lc["price_alerts"].append(_a)
                            _have.add(_a["id"])
                            if _a["code"] not in T:
                                T[_a["code"]] = {"name": _a.get("name", ""), "side": None, "ex": None}
                                exch = resolve_ex(T)
                            dc_send(f"🔔 到價提醒已啟用：{_a['code']} {_a.get('name', '')} {'突破' if _a['dir'] == 'up' else '跌破'} {_a['price']:g}", stats, alerts=True)
            if uni_chunks and stats["polls"] % 4 == 2:   # 全清單即時股價約每分鐘一輪＋大單打入掃描
                flows, ups = [], []
                for chunk in uni_chunks:
                    try:
                        _raw, _arr = mis.fetch(chunk)
                        for _m in _arr or []:
                            _q = parse_msg(_m)
                            f = mon.flow(_q, ts)
                            if f:
                                flows.append(f)
                            f = mon.pick(_q, ts)
                            if f:
                                ups.append(f)
                    except Exception:  # noqa: BLE001  單批失敗跳過，下一輪再抓
                        break
                if flows:   # 一輪合併成一則，避免洗版
                    flows.sort(key=lambda f: f[0])
                    stats["alerts"] += 1
                    stats["flows"] = stats.get("flows", 0) + len(flows)
                    text = ("💥 大單打入（盤中選股提示，未回測，只供參考）\n" + "\n".join(f[1] for f in flows[:lc["flow_max_lines"]])
                            + (f"\n…另 {len(flows) - lc['flow_max_lines']} 檔見網站" if len(flows) > lc["flow_max_lines"] else ""))
                    dc_send(text, stats)
                    print("🔔", text)
                if ups:
                    ups.sort(key=lambda f: f[0])
                    stats["alerts"] += 1
                    stats["picks"] = stats.get("picks", 0) + len(ups)
                    n = lc["pick_max_lines"]
                    text = ("📈 盤中選股訊號（強勢貼近最高／弱勢貼近最低＋量增，未回測，只供參考）\n" + "\n".join(f[1] for f in ups[:n])
                            + (f"\n…另 {len(ups) - n} 檔見網站" if len(ups) > n else ""))
                    dc_send(text, stats)
                    print("🔔", text)
            write_events(mon, today.strftime("%Y-%m-%d"), ts)   # 每輪更新即時指數檔，網站輪詢讀取
        if (now_fn() - last_report).total_seconds() > lc["report_every_min"] * 60:
            last_report = now_fn()
            write_report(run, stats)
            write_events(mon, today.strftime("%Y-%m-%d"))
        # 扣掉這輪花掉的時間；連續失敗時逐步拉長間隔（最多 4 倍），別一直敲被擋的伺服器
        backoff = min(4, 1 + streak // 5)
        sleep(max(1.0, lc["poll_sec"] * backoff - (now_fn() - t0).total_seconds()))
    try:
        fe, pe = mon.flow_eval(), mon.flow_eval("pick")
        for lab, ev in (("大單打入", fe), ("盤中選股", pe)):
            if ev["long"]["n"] or ev["short"]["n"]:
                msg = "、".join(f"{'多' if k == 'long' else '空'} {v['n']} 則 平均 {v['avg']:+.2f}% 勝率 {v['win']}%"
                               for k, v in ev.items() if v["n"])
                run.note(f"{lab}訊號到收盤（扣成本約 {lc['flow_cost_pct']}%）：{msg}")
                dc_send(f"📊 今日{lab}訊號結果（訊號價→收盤，扣成本約 {lc['flow_cost_pct']}%）：{msg}", stats)
        if any(ev[k]["n"] for ev in (fe, pe) for k in ("long", "short")):
            save_flow(mon, today.strftime("%Y-%m-%d"), fe, pe)
    except Exception as ex:  # noqa: BLE001
        run.note(f"大單訊號結算失敗：{ex!r}"[:200])
    write_events(mon, today.strftime("%Y-%m-%d"))
    try:  # 盤後檢討（暫定）：用盤中最後的開高低收先算，網站 13:35 就看得到；晚上收盤快照進來後換正式版
        from . import review
        quotes = {c: st["ohlc"] for c, st in mon.state.items() if st.get("ohlc")}
        d = read_picks()
        if quotes and d.get("tradeDate") == today.strftime("%Y-%m-%d"):
            rv = review.provisional(cfg, d, quotes)
            if rv:
                run.note(f"暫定盤後檢討：進場 {rv['sum']['trades']}/{rv['sum']['n']}，淨損益 {rv['sum']['net']:+,} 元（每檔 1 張）")
    except Exception as ex:  # noqa: BLE001
        run.note(f"暫定盤後檢討失敗：{ex!r}"[:200])
    save_minutes(mon, today.strftime("%Y-%m-%d"), run)
    nb, nw = sum(e["type"] == "big" for e in mon.events), sum(e["type"] == "wall" for e in mon.events)
    ns = sum(e["type"] == "sig" for e in mon.events)
    if mon.index is None:
        run.note("MIS 沒回加權指數（t00），大盤開低／開高走低判斷停用")
    dc_send(f"📴 即時監控結束：輪詢 {stats['polls']} 次、通知 {stats['alerts']} 則（大額成交 {nb}、委買賣大單 {nw}、策略訊號 {ns}）", stats)
    return finish(run, stats)


def write_report(run, stats):
    run.steps = [s for s in run.steps if s.name != "heartbeat"]  # 只留最新一筆，報告不會越長越長
    with run.step("heartbeat") as st:
        for k, v in stats.items():
            st.info(k, v)
    run.write()


def finish(run, stats):
    run.steps = [s for s in run.steps if s.name != "heartbeat"]
    with run.step("summary") as st:
        for k, v in stats.items():
            st.info(k, v)
        if stats["dc_fail"]:
            st.warn(f"Discord 有 {stats['dc_fail']} 則送失敗：{stats['last_dc_error']}", "確認 DISCORD_WEBHOOK_URL 是否有效（webhook 被刪除會回 404）")
        if stats["fail"]:
            st.warn(f"MIS 輪詢失敗 {stats['fail']} 次，最後一次：{stats['last_error']}", "偶發可忽略；一直失敗看 mis_probe 步驟")
    run.write()
    print(f"\n=== live: {run.summary()} ===")
    return 1 if run.failed_critical() else 0
