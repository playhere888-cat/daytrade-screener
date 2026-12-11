"""網頁輸出：K 線與條件查詢頁。

產生 docs/index.html（explore.html 為舊連結轉址）、docs/app.js、docs/data/market.json。
所有指標（均線、壓力支撐、條件篩選、進場條件試算）在瀏覽器計算，這裡只負責整理資料。
"""
import hashlib
import json
import os
from datetime import datetime

from . import store
from . import disposal, overview, review
from .extra import load_extra
from .debug import TZ, die
from .screen import LONG_DEFAULT, short_cfg


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def build_web(run, cfg, out_dir="docs"):
    with run.step("web") as st:
        wc = cfg.get("web", {})
        hist = wc.get("history_days", 130)
        umin = wc.get("universe_min_turnover", 100_000_000)
        ds = store.dates()[-hist:]
        pairs = [(d, s) for d in ds if (s := store.load(d))]
        if len(pairs) < len(ds):
            st.warn(f"{len(ds) - len(pairs)} 天快照讀不到（檔案壞了），K 線跳過那幾天", "看 data/snapshots 的檔案，必要時 backfill 補回")
        ds, snaps = [d for d, _ in pairs], [s for _, s in pairs]
        if len(ds) < 2:
            die(st, f"快照只有 {len(ds)} 天，畫不出 K 線", "先執行 backfill（days 建議 130，60MA 需要至少 60 天）")
        latest = snaps[-1]
        picks = _load(os.path.join(out_dir, "picks.json"), {}).get("picks", [])
        pick_codes = {p["symbol"] for p in picks}
        sectors = _load(os.path.join("data", "sectors.json"), {}).get("map", {})
        excl = _load(os.path.join("data", "exclusions.json"), {})
        inst = latest.get("inst") or {}
        ext = load_extra()
        disp = disposal.load()
        dmap = {}  # 每檔的處置／注意狀態
        for c, n in (disp.get("notice") or {}).items():
            dmap[c] = {"cons": n["cons"], "c10": n["c10"], "c30": n["c30"], "today": n["today"]}
        for r in disp.get("exited", []):
            dmap.setdefault(r["code"], {}).update(st="exited", end=r["end"])
        for r in disp.get("risk", []):
            dmap.setdefault(r["code"], {}).update(st="risk", second=r.get("second"))
        for r in disp.get("active", []):
            dmap.setdefault(r["code"], {}).update(st="in", start=r["start"], end=r["end"], min=r.get("minutes"), lv=r.get("level"),
                                                  left=r.get("daysLeft"))
        inst_snaps = []  # 由新到舊、連續有法人資料的快照（回補的快照沒有法人）
        for s in reversed(snaps):
            if not s.get("inst"):
                break
            inst_snaps.append(s["inst"])
        last5 = snaps[-5:]
        stocks = []
        for code, q in sorted(latest["quotes"].items()):
            vals = [s["quotes"][code]["value"] for s in last5 if code in s["quotes"]]
            st_ = dmap.get(code, {})
            if not ((vals and sum(vals) / len(vals) >= umin) or code in pick_codes or st_.get("st") or st_.get("today")):
                continue
            ser = {k: [] for k in "ohlcvt"}
            for s in snaps:
                r = s["quotes"].get(code)
                if r:
                    ser["o"].append(r.get("open")); ser["h"].append(r["high"]); ser["l"].append(r["low"])
                    ser["c"].append(r["close"]); ser["v"].append(round(r["volume"] / 1000)); ser["t"].append(round(r["value"] / 1e6))
                else:
                    for k in ser:
                        ser[k].append(None)
            ins = inst.get(code)
            e = dict(ext["stocks"].get(code, {}))
            for k, name in (("foreign", "f"), ("trust", "i")):
                seq = [s.get(code, {}).get(k, 0) / 1000 for s in inst_snaps]
                if seq:
                    e[name + "5"] = round(sum(seq[:5]))  # 近 5 日合計（張）
                    streak, sign = 0, (1 if seq[0] > 0 else -1 if seq[0] < 0 else 0)
                    while sign and streak < len(seq) and seq[streak] * sign > 0:
                        streak += 1
                    e[name + "Days"] = streak * sign  # 正＝連買天數、負＝連賣天數
            if code in dmap:
                e["disp"] = dmap[code]
            stocks.append({"e": e, "code": code, "name": q["name"], "mkt": q["market"], "sec": sectors.get(code, ""),
                           "x": [k for k, v in excl.items() if v and code in v],
                           "f": round(ins["foreign"] / 1000) if ins else None,
                           "i": round(ins["trust"] / 1000) if ins else None,
                           "pc": q.get("prev_close"), **ser})
        try:
            ov = build_overview(snaps, sectors, ext, dmap)
        except Exception as ex:  # noqa: BLE001  總覽失敗不影響其他頁
            st.warn(f"總覽計算失敗：{ex!r}"[:300])
            ov = None
        c = cfg["criteria"]
        doc = {"ov": ov, "outlook": _load(os.path.join("data", "outlook.json"), None),
               "updated": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "dataDate": latest["date"], "dates": ds,
               "universe_min_turnover": umin,
               "criteria": {k: c[k] for k in ("avg_days", "vol_ratio_min", "turnover_min", "amp5_min", "limit_down_pct", "max_picks")},
               "price": cfg["price"], "short": short_cfg(cfg),
               "disp": {k: disp.get(k, []) for k in ("active", "upcoming", "exited", "risk", "noticed")} if disp else None,
               "dispDate": disp.get("td") if disp else None,
               "asof": {**ext.get("asof", {}), "inst": latest["date"] if inst else None, "instDays": len(inst_snaps)}, "long": {**LONG_DEFAULT, **cfg.get("long", {})}, "stocks": stocks}
        os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
        with open(os.path.join(out_dir, "data", "market.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
        try:  # 盤後檢討：候選對照當日開高低收（失敗不影響其他頁）
            rv = review.build(cfg, out_dir)
            st.info("盤後檢討", [d["date"] for d in rv["days"][:5]])
        except Exception as ex:  # noqa: BLE001
            st.warn(f"盤後檢討產生失敗：{ex!r}"[:300])
        with open(os.path.join(out_dir, "app.js"), "w", encoding="utf-8") as f:
            f.write(APP_JS)
        # 首頁與查詢頁合併成同一個網頁 index.html；explore.html 只是舊連結的轉址頁。
        # app.js 加上內容雜湊當版本號：程式一改網址就變，手機／Discord 內建瀏覽器不會一直用舊的快取。
        # 這一步失敗時不會走到這裡，index.html 保留 output.write_outputs 寫的純表格版。
        ver = hashlib.sha1(APP_JS.encode("utf-8")).hexdigest()[:10]
        page = EXPLORE_HTML.replace('src="app.js"', f'src="app.js?v={ver}"')
        with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(page)
        with open(os.path.join(out_dir, "explore.html"), "w", encoding="utf-8") as f:   # 舊連結：轉到首頁（保留 #分頁）
            f.write('<!DOCTYPE html><meta charset="utf-8"><title>轉址中…</title>'
                    '<script>location.replace("index.html" + location.hash)</script><a href="index.html">前往首頁</a>')
        lwc_src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "lwc.js")
        lwc_dst = os.path.join(out_dir, "lwc.js")
        if os.path.exists(lwc_src) and os.path.abspath(lwc_src) != os.path.abspath(lwc_dst):
            with open(lwc_src, encoding="utf-8") as fsrc:
                lwc_text = fsrc.read()
            with open(lwc_dst, "w", encoding="utf-8") as fdst:
                fdst.write(lwc_text)
        with open(os.path.join(out_dir, "icon.svg"), "w", encoding="utf-8") as f:
            f.write(ICON_SVG)
        with open(os.path.join(out_dir, "manifest.webmanifest"), "w", encoding="utf-8") as f:
            json.dump({"name": "公杯會", "short_name": "公杯會", "start_url": "./", "display": "standalone",
                       "background_color": "#f5f2eb", "theme_color": "#c81e23",
                       "icons": [{"src": "icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                                 {"src": "data:image/png;base64," + ICON512_B64, "sizes": "512x512", "type": "image/png", "purpose": "any"}]},
                      f, ensure_ascii=False)
        size = os.path.getsize(os.path.join(out_dir, "data", "market.json"))
        st.info("K線資料", f"{len(stocks)} 檔 × {len(ds)} 天（{ds[0]}～{ds[-1]}），{size / 1e6:.1f} MB")
        if len(ds) < 60:
            st.warn(f"只有 {len(ds)} 天歷史，60MA 會是空的", "執行 backfill，days 填 130")


def limit_ups(snaps, i, top=10):
    """第 i 天的漲停股（普通股、成交值 5000 萬以上）依成交值排序：量比、連板、開盤即漲停、外資／投信（張）。"""
    from .screen import round_down
    stock = lambda c: len(c) == 4 and c.isdigit() and not c.startswith("00")
    s, inst, out = snaps[i], snaps[i].get("inst") or {}, []
    for c, q in s["quotes"].items():
        pc = q.get("prev_close")
        if not (stock(c) and pc and q.get("close") and q.get("value", 0) >= 5e7) or (q["close"] / pc - 1) * 100 < 9.4:
            continue
        vols = [snaps[j]["quotes"][c]["volume"] for j in range(max(0, i - 5), i) if c in snaps[j]["quotes"]]
        streak = 1
        for j in range(i - 1, max(-1, i - 10), -1):
            h = snaps[j]["quotes"].get(c)
            if h and h.get("prev_close") and (h["close"] / h["prev_close"] - 1) * 100 >= 9.4:
                streak += 1
            else:
                break
        r = inst.get(c) or {}
        out.append({"c": c, "n": q.get("name", c), "close": q["close"], "chg": round((q["close"] / pc - 1) * 100, 2),
                    "val": round(q["value"] / 1e8, 2), "ratio": round(q["volume"] / (sum(vols) / len(vols)), 2) if vols and sum(vols) else None,
                    "streak": streak, "open": q.get("open", 0) >= round_down(pc * 1.1),
                    "f": round(r["foreign"] / 1000) if "foreign" in r else None, "t": round(r["trust"] / 1000) if "trust" in r else None})
    out.sort(key=lambda x: -x["val"])
    return (out if top is None else out[:top]), len(out)


def limit_up_view(snaps):
    """總覽「漲停前 10 檔」：今天名單、昨天名單今天表現、近 20 日統計（隔日開盤、開→收、再漲停比例）。"""
    if len(snaps) < 3:
        return None
    all_lu, n = limit_ups(snaps, len(snaps) - 1, top=None)
    today = all_lu[:10]
    nxt = []
    for i in range(max(0, len(snaps) - 21), len(snaps) - 1):
        lst, _ = limit_ups(snaps, i)
        Q = snaps[i + 1]["quotes"]
        res = []
        for x in lst:
            q = Q.get(x["c"]) or {}
            if q.get("open") and q.get("close"):
                res.append({"c": x["c"], "n": x["n"], "gap": round((q["open"] / x["close"] - 1) * 100, 2),
                            "oc": round((q["close"] / q["open"] - 1) * 100, 2), "chg": round((q["close"] / x["close"] - 1) * 100, 2),
                            "hi": round((q["high"] / q["open"] - 1) * 100, 2)})
        nxt.append({"d": snaps[i + 1]["date"], "from": snaps[i]["date"], "rows": res})
    flat = [r for d in nxt for r in d["rows"]]
    avg = lambda k: round(sum(r[k] for r in flat) / len(flat), 2) if flat else None
    stats = {"days": len(nxt), "n": len(flat), "gap": avg("gap"), "oc": avg("oc"), "chg": avg("chg"), "hi": avg("hi"),
             "again": round(sum(r["chg"] >= 9.4 for r in flat) / len(flat) * 100) if flat else None,
             "ocWin": round(sum(r["oc"] > 0 for r in flat) / len(flat) * 100) if flat else None}
    return {"date": snaps[-1]["date"], "total": n, "top": today, "all": all_lu, "prev": nxt[-1] if nxt else None, "stats": stats}


def build_overview(snaps, sectors, ext, dmap):
    """總覽頁：大盤（data/overview.json）＋由快照算的市場寬度、族群資金；法人頁的買賣超排行。"""
    raw = overview.load()
    idx = {mk: [[d] + v for d, v in sorted((raw.get("idx") or {}).get(mk, {}).items())] for mk in ("TWSE", "TPEX")}
    ins = {mk: [dict(v, dt=d) for d, v in sorted((raw.get("insti") or {}).get(mk, {}).items())][-5:] for mk in ("TWSE", "TPEX")}
    stock = lambda c: len(c) == 4 and c.isdigit() and not c.startswith("00")  # 只算普通股（排除 ETF、權證）
    # 市場寬度：每天站在月線（20MA）上的股票比例
    closes = {}
    for i, s in enumerate(snaps):
        for c, q in s["quotes"].items():
            if stock(c) and q.get("close"):
                closes.setdefault(c, {})[i] = q["close"]
    breadth = []
    for i in range(19, len(snaps)):
        up = n = 0
        for ser in closes.values():
            w = [ser.get(j) for j in range(i - 19, i + 1)]
            if None in w:
                continue
            n += 1
            up += w[-1] > sum(w) / 20
        if n:
            breadth.append([snaps[i]["date"], round(up / n * 100, 1)])
    breadth = breadth[-60:]
    # 族群：今日漲跌（成交值加權）、漲跌家數、外資＋投信買賣超金額（今日與近 5 日）
    last = snaps[-1]
    inst_days = [s.get("inst") or {} for s in snaps[-5:] if s.get("inst")]
    sec = {}
    for c, q in last["quotes"].items():
        name = sectors.get(c)
        if not (stock(c) and name and q.get("prev_close") and q.get("close")):
            continue
        g = sec.setdefault(name, {"n": 0, "up": 0, "dn": 0, "w": 0.0, "wc": 0.0, "f1": 0.0, "f5": 0.0})
        chg = (q["close"] / q["prev_close"] - 1) * 100
        g["n"] += 1; g["up"] += chg > 0; g["dn"] += chg < 0
        g["w"] += q["value"]; g["wc"] += q["value"] * chg
        for k, day in enumerate(inst_days):
            r = day.get(c)
            if r:
                amt = (r.get("foreign", 0) + r.get("trust", 0)) * q["close"] / 1e8
                g["f5"] += amt
                if k == len(inst_days) - 1:
                    g["f1"] += amt
    sectors_out = sorted(({"s": k, "n": g["n"], "up": g["up"], "dn": g["dn"], "chg": round(g["wc"] / g["w"], 2) if g["w"] else 0,
                           "val": round(g["w"] / 1e8, 1), "f1": round(g["f1"], 1), "f5": round(g["f5"], 1)}
                          for k, g in sec.items() if g["n"] >= 3), key=lambda x: -x["f5"])
    # 法人頁：最新一日個股三大法人買賣超前 10（張；金額用當天收盤價估）
    ir = raw.get("instRank") or {}
    rank = None
    if ir.get("rows"):
        px = next((s["quotes"] for s in reversed(snaps) if s["date"] == ir["date"]), last["quotes"])
        rows = []
        for c, (name, mk, f, i, d) in ir["rows"].items():
            close = (px.get(c) or last["quotes"].get(c) or {}).get("close")
            rows.append((c, name, mk, close, {"f": f, "i": i, "d": d, "t": f + i + d}))
        rank = {"date": ir["date"]}
        for k in "fidt":
            srt = sorted((r for r in rows if r[4][k]), key=lambda r: -r[4][k])
            fmt = lambda r: [r[0], r[1], r[2], r[4][k], round(r[4][k] * r[3] / 1e5, 2) if r[3] else None]
            rank[k] = {"buy": [fmt(r) for r in srt[:10] if r[4][k] > 0], "sell": [fmt(r) for r in srt[::-1][:10] if r[4][k] < 0]}
    # 漲跌家數（含漲停／跌停）與盤後排行（普通股）
    cnt, rk = {}, []
    for c, q in last["quotes"].items():
        if not (stock(c) and q.get("prev_close") and q.get("close")):
            continue
        chg = (q["close"] / q["prev_close"] - 1) * 100
        k = cnt.setdefault(q.get("market") or "", [0, 0, 0, 0, 0])  # 漲、跌、平、漲停、跌停
        k[0 if chg > 0 else 1 if chg < 0 else 2] += 1
        k[3] += chg >= 9.4
        k[4] += chg <= -9.4
        rk.append([c, q.get("name", c), round(q["close"], 2), round(chg, 2), round(q["value"] / 1e8, 2)])
    liquid = [r for r in rk if r[4] >= 0.3]  # 漲跌幅排行只看成交 3000 萬以上
    ranking = {"date": last["date"], "val": sorted(rk, key=lambda r: -r[4])[:5],
               "up": sorted(liquid, key=lambda r: -r[3])[:5], "dn": sorted(liquid, key=lambda r: r[3])[:5]}
    # 除權息預告：附收盤價、現金殖利率、成交值（排序用）
    exr = []
    for x in raw.get("exr") or []:
        q = last["quotes"].get(x["code"]) or {}
        cl = q.get("close")
        exr.append(dict(x, close=cl, y=round(x["cash"] / cl * 100, 2) if x.get("cash") and cl else None,
                        val=round((q.get("value") or 0) / 1e8, 2)))
    return {"idx": idx, "insti": ins, "margin": raw.get("margin"), "fut": raw.get("fut"), "breadth": breadth, "sectors": sectors_out, "instRank": rank,
            "cnt": cnt, "rank": ranking, "exr": exr, "lu": limit_up_view(snaps), "mgHist": sorted((raw.get("mgHist") or {}).items()),
            "oi": sorted((raw.get("oi") or {}).items()), "pcr": sorted((raw.get("pcr") or {}).items()),
            "secDays": len(inst_days), "tdcc": ext.get("asof", {}).get("tdcc"), "tdccPrev": ext.get("asof", {}).get("tdccPrev")}


ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" fill="#f5f2eb"/><rect x="154" y="31" width="328" height="287" fill="#c81e23"/><rect x="31" y="338" width="113" height="143" fill="#193ca0"/><rect x="430" y="410" width="51" height="71" fill="#f0c828"/><rect x="143" y="31" width="21" height="450" fill="#141414"/><rect x="31" y="154" width="133" height="20" fill="#141414"/><rect x="31" y="318" width="451" height="20" fill="#141414"/><rect x="420" y="338" width="20" height="143" fill="#141414"/><rect x="420" y="399" width="61" height="20" fill="#141414"/></svg>'
ICON512_B64 = "iVBORw0KGgoAAAANSUhEUgAAAgAAAAIACAIAAAB7GkOtAAAKJUlEQVR42u3VsQ1AUBiFUUNoNBqNIQxrHLtoRKJnB+Ldx7k5E4j/fc2xrwD8UOMTAAgAAAIAgAAAIAAACAAAAgCAAAAgAAAIAAACAIAAACAAAAgAAAIAgAAAIAAACAAAAgCAAAAgAAAIAAACAIAAAAgAAAIAgAAAIAAACAAAAgCAAPCO9saWfgCqIwAIAAiAAAiAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAgAIAACIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIAAgAAKAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAgAIAACIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIACAACAAgAAgAIAAIAAgAAKAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAiAQwIBEAABAARAAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQABEAAEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABAARAAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQABEAAEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABcEsgAAIgAIAACIAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAACQEoLWkOSQQAAEQAEAABEAAAAEQAAEABEAABAAQAAEQAEAABEAAAAEQAAEABEAABAAQAAEQAEAABEAAAAEwAQAEwAQAEAATAEAATAAAATABAATABAAQABMAEAABMAEAARAAEwAQAAEwAQABSAsAUU11SCAAAiAAgAAIgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgACAAAgAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAAAiAAgAAIgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgAAAAoAAAAKAAAACgACAAAgAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAAAiAAbgkEQAAEABAAARAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAEAABEAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEABAAARAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAEAABAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAC3BAIgAAIACIAnVQAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQAAAAUAAAAFAAAABQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAABEAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAQAAQAEAAEABAABAAEQAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAABEAABAAQg9bUyM7NrAmBmJgACYGYmAAJgZiYAAmBmJgACYGYmAAJgZiYAAmBmJgACYGYmAAJgZiYAAmBmJgACYGYmAAJgZiYAAmBmJgACYGYmAAJgZiYAAmBmJgACYGYmAGZmJgBmZvabAHTTzLMyfyPIF/sKFyQAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAACAAIgAAgACAAAoAAgAAIAAIAAiAACAAIgAAgACAAAoAAgAAIgAD4g0EABEAA/MEgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgAAiAAAiAAIAAOB8BEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAAB8F4LAAiAACAAIAACgACAAAgAAgACIAAIAAiAACAAIAACgACAAAgAAgACIAAC4A8GARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAAB8AogAM5HAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABAABAAEQAAQABEAAEAAQAAFAAEAABAABAAEQAAQAYgJQcAKAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAiAACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACgACAAAgAAgACIAAIAFQVgG0ZSxEABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAQABEAAEAAQAAFAAEAABAABAAEQAAQABEAAEAAQAAFAAEAABAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAABAAEQAAEQABAAAUAAQAAEAAEAARAABAAEQAAQABAAAUAAQAAEAAEAARAABAAEQAAEQABAAARAAAQABEAABEAAQAAEQAAEAARAAARAAEAABEAAPAEIgAAIgACAAAiAAAgACIAACIAAgAAIgAAIAAiAAAiAAIAACIAACAAIgAAIgACAAAgAAHUSAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAAEAAABAEAAABAAAAQAAAEAQAAAEAAABAAAAQBAAAAQAAABAEAAABAAAAQAAAEA4BNOqNQzQohQlRkAAAAASUVORK5CYII="

EXPLORE_HTML = r'''<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>公杯會</title>
<meta name="apple-mobile-web-app-title" content="公杯會">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#c81e23">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" type="image/svg+xml" href="icon.svg">
<link rel="apple-touch-icon" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAIAAACyr5FlAAAB9klEQVR42u3dsQmAMABFwQyRxsbGxiEc1nGyi40I9i6QQiRiTO7zFjC5ShDDeWxStuAIBIfgEByCQ3AIDsEhOASH4KiumFsaJxUMDsEhOAQHHHDAAQcccMABBxxwwAEHHHDAITgEh+CAAw444IADDjjggAMOOOCAAw44BIfgEBxwwAEHHHDAAQcccMABBxxwwAGH4BAcgsONwgEHHHDAAQcccMABBxxwwAEHHHCoPI5Y01wnHHDAAQcccMABBxxwwAEHHHDA4SWY4BAcggMOOOCAAw444IADDjjggAMOOOAQHIJDcMABBxxwwAEHHHDAAQcccMABBxyCQ3AIDjjggAMOOOCAAw444IADDjjggAMOOASH4BAccMABBxxwwAEHHHDAAQcccMABh+AQHIIDDjjggAMOOOCAAw444ICj9t94WdnBYXAYHAaHwWFwWJs4hmX9pAcP01tvHxEccMABBxxwwCE44IADDjjggAMOOOCAAw444IADDjjggAMOOOCAAw444IADDjjggAMOOOCAAw44msXh0wTBAQcccMABBxxwwAEHHHD8DMee5vvBAQcccMAhOOCAAw444IADDjjggAMOOOCAAw444IADDsEBBxxwwAEHHHDAAQcccMABBxxwwFEMh7oNDsEhOASH4BAcgkNwCA413wWqoCkzvSm8AAAAAABJRU5ErkJggg==">
<script>try{var _t=localStorage.getItem("dt_theme");if(_t==="light"||_t==="dark")document.documentElement.setAttribute("data-theme",_t);}catch(e){}</script>
<style>
:root{--bg:#f6f7f9;--card:#fff;--fg:#1c1e21;--mute:#6b7280;--line:#8883;--grid:#8883;--up:#e03131;--down:#2b8a3e;--accent:#1c7ed6;--en:#1971c2}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#111318;--card:#1a1d24;--fg:#e8eaee;--mute:#9aa0aa;--accent:#4dabf7;--up:#ff6b6b;--down:#51cf66;--en:#4dabf7;color-scheme:dark}}
:root[data-theme=dark]{--bg:#111318;--card:#1a1d24;--fg:#e8eaee;--mute:#9aa0aa;--accent:#4dabf7;--up:#ff6b6b;--down:#51cf66;--en:#4dabf7;color-scheme:dark}
:root[data-theme=light]{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,"Noto Sans TC",sans-serif}
#app{max-width:980px;margin:0 auto;padding:14px 12px calc(120px + env(safe-area-inset-bottom))}
.bnav{position:fixed;left:0;right:0;bottom:0;z-index:9;display:flex;justify-content:space-around;background:var(--card);border-top:1px solid var(--line);
  padding-bottom:env(safe-area-inset-bottom);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px)}
.bnav button{flex:1;position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;min-height:58px;border:0;background:none;
  color:var(--mute);font-size:11px;padding:6px 0}
.bnav button.on{color:var(--accent);font-weight:600}.bnav .ico{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.bnav button.on .ico{stroke-width:2.5}.bnav .dot{position:absolute;top:5px;left:calc(50% + 6px);font-style:normal;font-size:10px;line-height:15px;min-width:15px;
  padding:0 3px;border-radius:8px;background:var(--up);color:#fff}
.ov{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin:12px 0}
.ovh{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}.ovh h3{margin:0!important;font-size:1.05rem}
.ov h4{color:var(--accent);font-size:.9rem;margin:14px 0 6px}.ov p{margin:6px 0}.ov mark{background:#ffe06655;color:inherit;font-weight:600;padding:0 2px}
.ov .big{font-size:1.05rem}.pill.ok{background:#2b8a3e22;color:var(--down)}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:10px 0}.tile{border:1px solid var(--line);border-radius:12px;padding:8px 10px}.tile .tv{font-size:1.25rem;font-weight:700}
.spark{width:100%;height:70px}.spark polyline{fill:none;stroke:var(--accent);stroke-width:2}.spark circle{fill:var(--fg)}.sx{display:flex;justify-content:space-between}
.olchart{width:100%;height:260px;display:block}.chart{width:100%;display:block}.tvchart{width:100%;height:280px}
.biasbar{position:relative;height:10px;border-radius:5px;margin:10px 0 4px;background:linear-gradient(90deg,var(--down),var(--line) 50%,var(--up))}
.biasbar i{position:absolute;top:-4px;width:4px;height:18px;border-radius:2px;background:var(--fg);transform:translateX(-2px)}
.biaslab{display:flex;justify-content:space-between;font-size:12px;color:var(--mute)}
.irow{display:flex;align-items:center;gap:10px;margin:10px 0 4px}.irow .iv{margin-left:auto;font-size:1.1rem}
.mbars{display:inline-flex;align-items:flex-end;gap:4px;height:28px}.mbars i{width:9px;border-radius:4px}.mbars i.up{background:var(--up)}.mbars i.down{background:var(--down)}
.kvr{display:flex;justify-content:space-between;margin:4px 0}
.secr{display:grid;grid-template-columns:1fr auto auto 90px;gap:8px;align-items:center;padding:6px 0;border-bottom:1px dashed var(--line);cursor:pointer}.secr .sv{text-align:right}
.lr{display:flex;align-items:center;gap:8px;padding:5px 0;flex-wrap:wrap}.lr>:nth-child(2){margin-left:auto}.cl{cursor:pointer}
.btn.wide{display:block;width:100%;margin:8px 0;padding:8px}
.go{display:flex;justify-content:space-between;align-items:center;padding:10px 4px;border-bottom:1px solid var(--line);cursor:pointer}
.src{font-size:11px;color:var(--mute);line-height:1.5;margin:4px 0 0}.src a{color:var(--mute)}
.seg2{display:flex;background:var(--line);border-radius:10px;padding:3px;gap:3px;margin:6px 0}.seg2 button{flex:1;border:0;background:none;padding:7px 0;border-radius:8px;font-size:14px;color:var(--fg)}
.seg2 button.on{background:var(--card);color:var(--accent);font-weight:600;box-shadow:0 1px 2px #0002}.instp h2{font-size:1.1rem;margin:4px 0 8px}
table.irk{width:100%;border-collapse:collapse;background:var(--card);border-radius:10px;font-size:12px}table.irk th{font-weight:400;color:var(--mute);text-align:right;padding:6px}
table.irk td{padding:6px;border-top:1px solid var(--line);text-align:right;white-space:nowrap}table.irk td:nth-child(2),table.irk th:nth-child(2){text-align:left;white-space:normal}
table.irk tr.clk{cursor:pointer}
.chip.btn.on{background:var(--accent);color:#fff;border-color:var(--accent)}#pickerTop{scroll-margin-top:12px}.rule .rl{flex:1 1 auto;font-size:13px;font-weight:600}.grp .rule{margin:6px 0;background:var(--bg)}
.ptitle{font-size:1.15rem!important;font-weight:700;margin:2px 0 10px!important}
.lvc{width:100%;height:auto;display:block;margin:4px 0 10px}.lvc .gl{stroke:var(--line);stroke-width:.6}.lvc .bl{stroke:var(--mute);stroke-width:.8}
.lvc .ax{fill:var(--mute);font-size:10px}.lvc .pl{fill:none;stroke:#4c6fbf;stroke-width:1.6;stroke-linejoin:round}.lvc .vu{fill:var(--up)}.lvc .vd{fill:var(--down)}
.chd{margin:12px 0 0}.chd b{font-size:1.05rem;color:var(--accent)}.chv{font-size:1.15rem;font-weight:700;margin:2px 0}
.search.big{font-size:16px;padding:12px 14px;border-radius:12px}.search-page h2{font-size:1.1rem;margin:4px 0 8px}
.srow{display:flex;justify-content:space-between;align-items:center;gap:8px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:9px 12px;margin:6px 0;cursor:pointer}
.srow .sr{text-align:right;white-space:nowrap}.small{font-size:12px}.sh{display:flex;justify-content:space-between;align-items:center}
.lnk{border:0;background:none;color:var(--accent);font-size:13px}.btn.watch.on{color:#f59f00;border-color:#f59f00}
h1{font-size:1.25rem;margin:4px 0}h3{font-size:.95rem;margin:0 0 6px}
.meta,.note{color:var(--mute);font-size:13px}.note{margin:8px 0}.warn{background:#faad1422;padding:6px 10px;border-radius:8px;font-size:13px}
.card{background:var(--card);border-radius:12px;padding:12px;margin:10px 0;border:1px solid var(--line);cursor:pointer}
.row1{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.nums{display:flex;flex-wrap:wrap;gap:6px 16px;margin:6px 0}.sub{color:var(--mute);font-size:13px}
.tag{font-size:11px;color:var(--mute)}.up{color:var(--up)}.down{color:var(--down)}.en{color:var(--en);font-weight:600}.lq{display:block;font-size:11.5px;font-weight:600;margin-top:2px;white-space:nowrap}.lq:empty{display:none}.stk .tag{white-space:nowrap}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.notes2{display:grid;grid-template-columns:1fr 1fr;gap:2px 10px;margin-top:6px}.notes2 .note{margin:2px 0}
.brd{margin:2px 0 10px}.brd .bh{display:flex;justify-content:space-between;font-size:13px;margin-bottom:3px}
.sbar{display:flex;height:12px;border-radius:6px;overflow:hidden;background:var(--line)}.sbar i{display:block;height:100%}
.sbar .u{background:var(--up)}.sbar .f{background:#adb5bd}.sbar .d{background:var(--down)}
.hb{display:grid;grid-template-columns:minmax(92px,auto) 1fr auto;gap:8px;align-items:center;padding:5px 0;cursor:pointer}
.hb .tr{height:10px;border-radius:5px;background:var(--line);overflow:hidden}.hb .tr i{display:block;height:100%;border-radius:5px;background:var(--accent)}
.hb .tr i.up{background:var(--up)}.hb .tr i.down{background:var(--down)}.hb .nm{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.seg{display:flex;gap:6px;margin:6px 0 8px}.seg button{flex:1}
.tile .spark{width:100%;height:30px;margin-top:4px}
.bk{padding:8px 0;border-bottom:1px dashed var(--line);cursor:pointer}.bk:last-child{border-bottom:0}
.bk .bt{display:flex;align-items:center;gap:6px;flex-wrap:wrap}.bk .bt .r{margin-left:auto}
.bk .one{font-size:13px;color:var(--mute);margin:3px 0 4px}
.ic{display:inline-flex;align-items:center;gap:3px;font-size:12px;padding:2px 8px;border-radius:999px;background:#8881;border:1px solid var(--line)}
.ic.up{color:var(--up);border-color:#e0313155;background:#e031310d}.ic.down{color:var(--down);border-color:#2b8a3e55;background:#2b8a3e0d}
.ic.warn{color:#e67700;border-color:#e6770066;background:#e677000d}
.exd{margin:8px 0 2px;font-weight:600;font-size:13px}.exr{display:flex;gap:6px;flex-wrap:wrap}
.exi{font-size:12px;padding:3px 8px;border-radius:8px;border:1px solid var(--line);cursor:pointer}.exi.star{border-color:#e67700;background:#e677000f}
.oib{width:100%;height:auto;display:block;margin:4px 0 6px}.oib .ax{fill:var(--mute);font-size:10px}.oib .z{stroke:var(--mute);stroke-width:.8}
.oib .u{fill:var(--up)}.oib .d{fill:var(--down)}
.chip{font-size:12px;padding:3px 9px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
.chip.btn{font-size:13px;padding:5px 11px}.chip.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.btn{padding:7px 11px;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:8px;font-size:14px}
.badge{display:inline-block;font-size:11px;margin-left:6px;padding:1px 6px;border-radius:6px;background:#f0883e33;color:#d9480f;font-weight:400}
.badge.bad,.pill.bad{background:#e0313126;color:var(--up)}.badge.warn{background:#fab00526;color:#b7791f}.badge.ok,.pill.ok{background:#2b8a3e22;color:var(--down)}
.pill{display:inline-block;font-size:12px;padding:1px 8px;border-radius:999px;background:#f0883e33;color:#d9480f;margin-right:6px}.card.flat{cursor:default}.badge.pick{background:#1c7ed633;color:var(--accent)}
.search{width:100%;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--fg);font-size:15px;margin-bottom:6px}
.rules{display:flex;flex-direction:column;gap:6px;margin:8px 0}
.rule{display:flex;flex-wrap:wrap;gap:6px;align-items:center;background:var(--card);padding:8px;border-radius:10px;border:1px solid var(--line)}
.rule select,.rule input,.bar select{padding:6px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg);font-size:14px;max-width:100%}
.rule input{width:90px}.unit{color:var(--mute);font-size:13px}.x{margin-left:auto;border:0;background:none;color:var(--mute);font-size:16px}
.bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0}.btn.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.picker{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:8px 10px;margin:8px 0}
.pk-head{display:flex;align-items:center;padding:4px 2px 8px}
.grp{border:1px solid var(--line);border-radius:10px;margin:6px 0;background:var(--bg)}
.grp summary{list-style:none;cursor:pointer;padding:9px 30px 9px 12px;display:flex;flex-direction:column;gap:2px;position:relative}
.grp summary::-webkit-details-marker{display:none}.grp summary::after{content:"▾";position:absolute;right:12px;top:12px;color:var(--mute)}.grp[open] summary::after{content:"▴"}
.grp[open] summary{border-bottom:1px solid var(--line)}.grp .chips{padding:8px 10px}
.gname{font-weight:600;font-size:14px}.gsub{font-size:12px;color:var(--mute)}.btn.wide{width:100%;margin-top:6px}
.wrap{overflow-x:auto}.tbl{width:100%;border-collapse:collapse;background:var(--card);font-size:12px}
.tbl th,.tbl td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}.tbl th:first-child,.tbl td:first-child{text-align:left}
.tbl tr{cursor:pointer}
.tbl.picks th,.tbl.picks td{padding:6px 5px;vertical-align:top}.tbl.picks th:nth-child(2),.tbl.picks td:nth-child(2){text-align:left;white-space:normal;min-width:132px}.tbl.picks td{padding:6px 4px}
.tbl.picks .tag{font-size:11px;margin-top:2px}.tbl.picks td.en{font-weight:700}
#app h3{margin:12px 0 6px}
.rv h4{margin:10px 0 4px;font-size:14px}.rvt td,.rvt th{white-space:normal}.rvt td:first-child{min-width:0}.rvsum{display:grid;grid-template-columns:repeat(auto-fit,minmax(78px,1fr));gap:6px;margin:6px 0}
.rvsum>div{background:var(--bg);border-radius:8px;padding:6px 8px;text-align:center}.rvsum b{font-size:15px}
.overlay{position:fixed;inset:0;background:var(--bg);overflow:auto;z-index:10;padding:10px 12px 60px;-webkit-overflow-scrolling:touch}
.overlay .top{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:6px}
.info{font-size:12px;color:var(--mute);min-height:34px;margin:4px 0}
#chart{width:100%;height:340px;display:block;background:var(--card);border-radius:10px;touch-action:pan-y}
.detail{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:10px;margin-top:10px}
.blk{background:var(--card);border-radius:10px;padding:10px 12px}
.kv{width:100%;border-collapse:collapse;font-size:13px}.kv td{padding:4px 0;border-bottom:1px solid var(--line)}.kv td:last-child{text-align:right}
.detail>.note{grid-column:1/-1}
</style>
</head>
<body>
<div id="app">載入中…</div>
<script src="lwc.js"></script>
<script src="app.js"></script>
</body>
</html>
'''

APP_JS = r'''/* 當沖 K線與條件查詢。純前端：讀 data/market.json 與 picks.json，所有指標在瀏覽器計算。 */
(function (root) {
"use strict";

var MA_PERIODS = [5, 10, 20, 60, 120];
var MA_COLORS = {5: "#f08c00", 10: "#1c7ed6", 20: "#ae3ec9", 60: "#868e96", 120: "#e64980"};

// ---------- 基礎計算（可在 node 測試） ----------
function sma(a, n) {
  var out = new Array(a.length).fill(null), sum = 0;
  for (var i = 0; i < a.length; i++) {
    sum += a[i];
    if (i >= n) sum -= a[i - n];
    if (i >= n - 1) out[i] = sum / n;
  }
  return out;
}
function mean(a) { var s = 0; for (var i = 0; i < a.length; i++) s += a[i]; return s / a.length; }
function tick(p) { if (p < 10) return 0.01; if (p < 50) return 0.05; if (p < 100) return 0.1; if (p < 500) return 0.5; if (p < 1000) return 1; return 5; }
function r2(x) { return Math.round(x * 100) / 100; }
function roundDown(p) { var t = tick(p); return r2(Math.floor(p / t + 1e-9) * t); }
function roundUp(p) { var t = tick(p); return r2(Math.ceil(p / t - 1e-9) * t); }
function maxOf(a) { var m = -Infinity; for (var i = 0; i < a.length; i++) if (a[i] > m) m = a[i]; return m; }
function minOf(a) { var m = Infinity; for (var i = 0; i < a.length; i++) if (a[i] < m) m = a[i]; return m; }
function ema(a, n) {
  var out = new Array(a.length).fill(null), k = 2 / (n + 1), e = null;
  for (var i = 0; i < a.length; i++) { e = e == null ? a[i] : a[i] * k + e * (1 - k); out[i] = e; }
  return out;
}
// MACD(12,26,9)：DIF＝EMA12−EMA26、MACD(訊號線)＝DIF 的 EMA9、柱狀體＝DIF−MACD
function macd(c) {
  var e12 = ema(c, 12), e26 = ema(c, 26), dif = c.map(function (_, i) { return e12[i] - e26[i]; });
  var dea = ema(dif, 9);
  return {dif: dif, dea: dea, osc: dif.map(function (v, i) { return v - dea[i]; })};
}
// KD(9,3,3)：RSV＝(收−9日最低)/(9日最高−9日最低)×100；K、D 以 1/3 平滑，起始 50
function kd(p) {
  var K = [], D = [], k = 50, d = 50;
  for (var i = 0; i < p.c.length; i++) {
    var a = Math.max(0, i - 8), hi = maxOf(p.h.slice(a, i + 1)), lo = minOf(p.l.slice(a, i + 1));
    var rsv = hi > lo ? (p.c[i] - lo) / (hi - lo) * 100 : 50;
    k = k * 2 / 3 + rsv / 3; d = d * 2 / 3 + k / 3; K.push(k); D.push(d);
  }
  return {k: K, d: D};
}
// RSI(n)：Wilder 平滑
function rsi(c, n) {
  n = n || 14;
  if (c.length <= n) return null;
  var g = 0, l = 0, i;
  for (i = 1; i <= n; i++) { var x = c[i] - c[i - 1]; if (x > 0) g += x; else l -= x; }
  g /= n; l /= n;
  for (i = n + 1; i < c.length; i++) { var y = c[i] - c[i - 1]; g = (g * (n - 1) + Math.max(y, 0)) / n; l = (l * (n - 1) + Math.max(-y, 0)) / n; }
  if (g === 0 && l === 0) return 50;   // 全平盤：中性，不要誤判成過熱 100
  return l === 0 ? 100 : 100 - 100 / (1 + g / l);
}
function std(a) { var m = mean(a), s = 0; for (var i = 0; i < a.length; i++) s += (a[i] - m) * (a[i] - m); return Math.sqrt(s / a.length); }

function prep(s, dates, dispOn) {
  var idx = [], i;
  for (i = 0; i < s.c.length; i++) if (s.c[i] != null && s.h[i] != null && s.l[i] != null) idx.push(i);
  var g = function (a) { return idx.map(function (j) { return a[j]; }); };
  var p = {code: s.code, name: s.name, mkt: s.mkt, sec: s.sec || "", x: s.x || [], e: s.e || {}, f: s.f == null ? null : s.f,
           i: s.i == null ? null : s.i, pc: s.pc == null ? null : s.pc, dates: g(dates),
           h: g(s.h), l: g(s.l), c: g(s.c), v: g(s.v).map(function (v) { return v || 0; }),
           t: g(s.t).map(function (v) { return v || 0; })};
  p.o = idx.map(function (j) { return s.o[j] == null ? s.c[j] : s.o[j]; });
  p.dispOn = !!dispOn;
  p.ma = {};
  MA_PERIODS.forEach(function (n) { p.ma[n] = sma(p.c, n); });
  return p;
}

// 前 D 日平均振幅%（不含最新一天）：plan 與 metrics 共用同一套，至少 3 個振幅才算（資料太少不硬湊）
function amp5Of(p, D) {
  var L = p.c.length - 1, amp = [];
  for (var j = Math.max(1, L - D); j < L; j++) if (p.c[j - 1] > 0) amp.push((p.h[j] - p.l[j]) / p.c[j - 1] * 100);
  return amp.length >= 3 ? mean(amp) : null;
}

// 進場條件試算：與 Python dt/screen.py 的 evaluate() 同一套公式。lc＝做多設定（open_gap）；
// 沒傳就退回全域 MARKET.long（瀏覽器），node 測試傳參數即可，不依賴全域。
function plan(p, pr, D, lc) {
  var n = p.c.length;
  if (n < 2) return null;
  var L = n - 1, hi = p.h[L], lo = p.l[L];
  var entry = r2(hi + tick(hi));
  var amp5 = amp5Of(p, D);
  var stop, target, swing = maxOf(p.h.slice(Math.max(0, n - (D + 1))));
  if (pr.stop_amp && amp5) {
    stop = roundDown(entry * (1 - pr.stop_amp * amp5 / 100));
    target = roundDown(Math.min(entry * (1 + pr.target_amp * amp5 / 100), p.c[L] * 1.1));
  } else {
    var lowStop = roundDown(lo - tick(lo)), band = pr.low_stop_band || [0.97, 0.98];
    stop = (entry * band[0] <= lowStop && lowStop <= entry * band[1]) ? lowStop : roundDown(entry * (1 - pr.stop_pct));
    target = roundDown(Math.min(Math.max(swing, entry * (1 + pr.target_min_pct)), entry * (1 + pr.target_max_pct)));
  }
  var g = ((lc || (typeof MARKET !== "undefined" && MARKET && MARKET.long) || {}).open_gap), c0 = p.c[L];
  var openMin = g ? roundUp(c0 * (1 + g[0] / 100)) : null, openMax = g ? roundDown(c0 * (1 + g[1] / 100)) : null;
  var valid = stop > 0 && stop < entry && entry < target;
  var rr = valid ? (target - entry) / (entry - stop) : null;
  return {entry: entry, stop: stop, target: target, rr: rr, swing: swing, amp5: amp5, openMin: openMin, openMax: openMax, ok: valid && rr >= pr.rr_min};
}

// 做空試算：進場＝昨低下方一檔；停損＝昨高上方一檔（+2%～+3% 內才用，否則 +2%）；目標＝前波低點，限制在 -3%～-5%
function planShort(p, sc, D) {
  var n = p.c.length;
  if (n < 2) return null;
  var L = n - 1, hi = p.h[L], lo = p.l[L];
  var entry = r2(lo - tick(lo));
  var highStop = roundUp(hi + tick(hi)), band = sc.high_stop_band || [1.02, 1.03];
  var stop = (entry * band[0] <= highStop && highStop <= entry * band[1]) ? highStop : roundUp(entry * (1 + sc.stop_pct));
  var swing = minOf(p.l.slice(Math.max(0, n - (D + 1))));
  var target = roundUp(Math.max(Math.min(swing, entry * (1 - sc.target_min_pct)), entry * (1 - sc.target_max_pct)));
  var valid = target > 0 && target < entry && entry < stop;
  var rr = valid ? (entry - target) / (stop - entry) : null;
  return {entry: entry, stop: stop, target: target, rr: rr, swing: swing, ok: valid && rr >= sc.rr_min};
}

function metrics(p, crit, pr, sc, lc) {
  var n = p.c.length;
  if (n < 2) return null;
  var L = n - 1, c = p.c[L], pc = p.pc != null ? p.pc : p.c[L - 1], D = crit.avg_days || 5, j;
  var m = {code: p.code, close: c, chg: pc ? (c - pc) / pc * 100 : null, turnover: p.t[L] / 100};
  m.volRatio = null;
  if (L >= D) {
    var pv = mean(p.v.slice(L - D, L));
    m.volRatio = pv > 0 ? p.v[L] / pv : null;
  }
  m.amp5 = amp5Of(p, D);
  MA_PERIODS.forEach(function (k) {
    var v = p.ma[k][L];
    m["ma" + k] = v; m["aboveMa" + k] = v != null ? c > v : null;
  });
  m.bull = (m.ma5 != null && m.ma10 != null && m.ma20 != null && m.ma60 != null) ? (m.ma5 > m.ma10 && m.ma10 > m.ma20 && m.ma20 > m.ma60) : null;
  m.high20 = maxOf(p.h.slice(Math.max(0, n - 20))); m.low20 = minOf(p.l.slice(Math.max(0, n - 20)));
  m.high60 = n >= 60 ? maxOf(p.h.slice(n - 60)) : null; m.low60 = n >= 60 ? minOf(p.l.slice(n - 60)) : null;
  m.distHigh20 = (c / m.high20 - 1) * 100;
  m.distHigh60 = m.high60 ? (c / m.high60 - 1) * 100 : null;
  m.breakout20 = n >= 21 ? c > maxOf(p.h.slice(n - 21, n - 1)) : null;
  // 平台整理：前 10 日（不含今天）收盤價的高低差；突破＝收盤站上前 10 日最高價（boxBreak 另要求高低差 ≤ 10%）
  if (n >= 11) {
    var bc = p.c.slice(n - 11, n - 1), bh = maxOf(p.h.slice(n - 11, n - 1));
    m.boxWidth = minOf(bc) > 0 ? (maxOf(bc) / minOf(bc) - 1) * 100 : null;
    m.boxAbove = c > bh;
    m.boxBreak = m.boxWidth != null && m.boxWidth <= 10 && m.boxAbove;
  } else { m.boxWidth = null; m.boxAbove = null; m.boxBreak = null; }
  var ret = function (k) { return n > k ? (c / p.c[L - k] - 1) * 100 : null; };
  m.ret5 = ret(5); m.ret20 = ret(20); m.ret60 = ret(60);
  m.bias20 = m.ma20 != null ? (c / m.ma20 - 1) * 100 : null;
  var u = 0;
  for (j = L; j > 0 && p.c[j] > p.c[j - 1]; j--) u++;
  m.upDays = u;
  m.limitDown = m.chg != null ? m.chg <= crit.limit_down_pct : false;  // 沒有昨收時視為未跌停（與 Python 篩選一致）
  m.excluded = p.x.length > 0;
  m.foreign = p.f; m.trust = p.i;
  m.mkt = p.mkt; m.sec = p.sec;
  var pl = plan(p, pr, D, lc);
  m.entry = pl.entry; m.stop = pl.stop; m.target = pl.target; m.rr = pl.rr; m.planOk = pl.ok;
  m.limGap = pl.entry > 0 ? (c * 1.1 / pl.entry - 1) * 100 : null;   // 進場價離隔天漲停的距離%（Python 要求 entry ≤ 漲停×0.98，即此值 ≥ 2.04）
  var rng = p.h[L] - p.l[L];
  m.closePos = rng > 0 ? (c - p.l[L]) / rng : null;
  m.bear = (m.ma5 != null && m.ma10 != null && m.ma20 != null && m.ma60 != null) ? (m.ma5 < m.ma10 && m.ma10 < m.ma20 && m.ma20 < m.ma60) : null;
  m.breakdown20 = n >= 21 ? c < minOf(p.l.slice(n - 21, n - 1)) : null;
  var ps = planShort(p, sc, D);
  m.sEntry = ps.entry; m.sStop = ps.stop; m.sTarget = ps.target; m.rrShort = ps.rr; m.planOkShort = ps.ok;
  // 價格／成交量／漲跌幅
  m.open = p.o[L]; m.high = p.h[L]; m.low = p.l[L];
  m.distLow60 = m.low60 ? (c / m.low60 - 1) * 100 : null;
  m.vol = p.v[L];
  m.avgVol5 = L >= 5 ? mean(p.v.slice(L - 5, L)) : null;
  var pv20 = L >= 20 ? mean(p.v.slice(L - 20, L)) : null;
  m.volRatio20 = pv20 ? p.v[L] / pv20 : null;
  var vu = 0;
  for (j = L; j > 0 && p.v[j] > p.v[j - 1]; j--) vu++;
  m.volUpDays = vu;
  m.gap = pc ? (p.o[L] - pc) / pc * 100 : null;
  m.amp = pc ? (p.h[L] - p.l[L]) / pc * 100 : null;
  var dd = 0;
  for (j = L; j > 0 && p.c[j] < p.c[j - 1]; j--) dd++;
  m.downDays = dd;
  m.limitUp = m.chg != null ? m.chg >= -crit.limit_down_pct : null;
  // 技術指標
  [5, 10, 60].forEach(function (k) { m["bias" + k] = m["ma" + k] != null ? (c / m["ma" + k] - 1) * 100 : null; });
  if (n >= 35) {
    var md = macd(p.c);
    m.macdDif = md.dif[L]; m.macdDea = md.dea[L]; m.macdOsc = md.osc[L];
    m.macdGold = md.osc[L] > 0 && md.osc[L - 1] <= 0; m.macdDead = md.osc[L] < 0 && md.osc[L - 1] >= 0;
    m.macdAbove0 = md.dif[L] > 0;
  }
  if (n >= 10) {
    var k9 = kd(p);
    m.k9 = k9.k[L]; m.d9 = k9.d[L];
    m.kdGold = k9.k[L] > k9.d[L] && k9.k[L - 1] <= k9.d[L - 1]; m.kdDead = k9.k[L] < k9.d[L] && k9.k[L - 1] >= k9.d[L - 1];
  }
  m.rsi14 = rsi(p.c, 14);
  if (n >= 20 && m.ma20) {
    var sd = std(p.c.slice(n - 20)), up = m.ma20 + 2 * sd, dn = m.ma20 - 2 * sd;
    m.bbPos = up > dn ? (c - dn) / (up - dn) : null; m.bbWidth = (up - dn) / m.ma20 * 100;
  }
  // 附加資料（基本資料／千張大戶／籌碼／基本面），沒有就是 null
  var e = p.e || {};
  ["cap", "dt", "dts", "big", "bigChg", "holders", "holdersChg", "f5", "i5", "fDays", "iDays", "mg", "mgChg", "ss", "ssChg", "msr",
   "pe", "pb", "dy", "eps", "rev", "revYoY", "revMoM", "revCumYoY"].forEach(function (k) { m[k] = e[k] == null ? null : e[k]; });
  m.turnoverRate = e.sh ? p.v[L] / e.sh * 100 : null;  // 週轉率＝成交張數／發行張數
  m.dtOk = m.dt == null ? true : m.dt;   // 可現股當沖；沒有附加資料時視為可以（與 Python 篩選一致）
  // 處置／注意（p.dispOn＝有處置追蹤資料；沒有記錄的股票就是 0 次／否）
  var ds = e.disp || {};
  if (p.dispOn || e.disp) {
    m.inDisp = ds.st === "in"; m.riskDisp = ds.st === "risk"; m.exitedDisp = ds.st === "exited";
    m.noticeToday = !!ds.today; m.noticeCons = ds.cons || 0; m.notice10 = ds.c10 || 0; m.notice30 = ds.c30 || 0;
    m.dispMin = ds.st === "in" ? ds.min : null;
  }
  m.disp = ds;
  return m;
}

// 壓力／支撐：近 look 根 K 線的轉折高低點（左右各 k 根都較低／較高），1.2% 內的合併成一個價位
// 隔日樞紐價位（收盤後用當日高低收計算）：P＝(高+低+收)/3，R1＝2P−低，S1＝2P−高，R2＝P+(高−低)，S2＝P−(高−低)
function pivots(p) {
  var n = p.c.length;
  if (!n) return null;
  var H = p.h[n - 1], L = p.l[n - 1], C = p.c[n - 1], P = (H + L + C) / 3;
  return {date: p.dates[n - 1], P: r2(P), R1: r2(2 * P - L), S1: r2(2 * P - H), R2: r2(P + (H - L)), S2: r2(P - (H - L))};
}
// 進場價之外最近的一個壓力（做多）／支撐（做空）：樞紐 R1/R2/S1/S2 與近 60 日轉折高低點一起比
function nearestLevel(pl, pv, lv, short) {
  if (!pl || !pl.entry) return null;
  var c = [];
  if (pv) c = short ? [["S1", pv.S1], ["S2", pv.S2]] : [["R1", pv.R1], ["R2", pv.R2]];
  (short ? lv.sup : lv.res).forEach(function (l) { c.push([short ? "支撐" : "壓力", l.price]); });
  c = c.filter(function (x) { return short ? x[1] < pl.entry * 0.995 : x[1] > pl.entry * 1.005; });
  c.sort(function (a, b) { return short ? b[1] - a[1] : a[1] - b[1]; });
  return c[0] || null;
}

function levels(p, look, k, tol) {
  look = look || 60; k = k || 3; tol = tol || 0.012;
  var n = p.c.length, c = p.c[n - 1], hi = [], lo = [], i, j;
  for (i = Math.max(k, n - look); i <= n - k - 1; i++) {
    var isH = true, isL = true;
    for (j = i - k; j <= i + k; j++) {
      if (j === i) continue;
      if (p.h[j] > p.h[i]) isH = false;
      if (p.l[j] < p.l[i]) isL = false;
    }
    if (isH) hi.push(p.h[i]);
    if (isL) lo.push(p.l[i]);
  }
  var cluster = function (arr) {
    arr = arr.slice().sort(function (a, b) { return a - b; });
    var out = [], g = null;
    arr.forEach(function (v) {
      if (g && v <= (g.sum / g.n) * (1 + tol)) { g.sum += v; g.n++; }
      else { g = {sum: v, n: 1}; out.push(g); }
    });
    return out.map(function (x) { return {price: r2(x.sum / x.n), n: x.n}; });
  };
  var res = cluster(hi).filter(function (l) { return l.price > c * 1.002; }).sort(function (a, b) { return a.price - b.price; }).slice(0, 3);
  var sup = cluster(lo).filter(function (l) { return l.price < c * 0.998; }).sort(function (a, b) { return b.price - a.price; }).slice(0, 3);
  return {res: res, sup: sup};
}

// ---------- 條件查詢 ----------
// g＝分類（新增條件面板依此分組）；src＝資料日期在 MARKET.asof 的哪個欄位
var GROUPS = [
  {g: "price", name: "價格", src: "k"},
  {g: "volume", name: "成交量", src: "k"},
  {g: "change", name: "漲跌幅", src: "k"},
  {g: "tech", name: "技術指標（均線／MACD／KD／乖離）", src: "k"},
  {g: "basic", name: "基本資料（股本／當沖）", src: "daytrade"},
  {g: "big", name: "千張大戶（集保股權分散）", src: "tdcc", note: "集保每週更新（週五資料）"},
  {g: "chip", name: "籌碼面（法人／資券）", src: "inst"},
  {g: "fund", name: "基本面（估值／營收／EPS）", src: "val"},
  {g: "disp", name: "處置／注意", src: "disp"},
  {g: "plan", name: "當沖試算", src: "k"}
];
var FIELDS = [
  {g: "price", k: "close", label: "收盤價", t: "num", u: "元"},
  {g: "price", k: "open", label: "開盤價", t: "num", u: "元"},
  {g: "price", k: "high", label: "最高價", t: "num", u: "元"},
  {g: "price", k: "low", label: "最低價", t: "num", u: "元"},
  {g: "price", k: "distHigh20", label: "距20日高點", t: "num", u: "%"},
  {g: "price", k: "distHigh60", label: "距60日高點", t: "num", u: "%"},
  {g: "price", k: "distLow60", label: "距60日低點", t: "num", u: "%"},
  {g: "price", k: "closePos", label: "收盤位置（0=最低、1=最高）", t: "num", u: ""},
  {g: "price", k: "breakout20", label: "突破前20日高點", t: "bool"},
  {g: "price", k: "boxWidth", label: "前10日收盤整理幅度（越小越像平台）", t: "num", u: "%"},
  {g: "price", k: "boxAbove", label: "收盤突破前10日高點", t: "bool"},
  {g: "price", k: "boxBreak", label: "突破平台整理區（整理幅度≤10%＋突破高點）", t: "bool"},
  {g: "price", k: "breakdown20", label: "跌破前20日低點", t: "bool"},
  {g: "volume", k: "vol", label: "成交量", t: "num", u: "張"},
  {g: "volume", k: "avgVol5", label: "前5日均量", t: "num", u: "張"},
  {g: "volume", k: "turnover", label: "成交金額", t: "num", u: "億"},
  {g: "volume", k: "volRatio", label: "量能倍數（對前5日均量）", t: "num", u: "倍"},
  {g: "volume", k: "volRatio20", label: "量能倍數（對前20日均量）", t: "num", u: "倍"},
  {g: "volume", k: "volUpDays", label: "連續量增天數", t: "num", u: "天"},
  {g: "volume", k: "turnoverRate", label: "週轉率", t: "num", u: "%"},
  {g: "change", k: "chg", label: "漲跌幅", t: "num", u: "%"},
  {g: "change", k: "gap", label: "開盤跳空", t: "num", u: "%"},
  {g: "change", k: "amp", label: "當日振幅", t: "num", u: "%"},
  {g: "change", k: "amp5", label: "前5日平均振幅", t: "num", u: "%"},
  {g: "change", k: "ret5", label: "5日漲幅", t: "num", u: "%"},
  {g: "change", k: "ret20", label: "20日漲幅", t: "num", u: "%"},
  {g: "change", k: "ret60", label: "60日漲幅", t: "num", u: "%"},
  {g: "change", k: "upDays", label: "連續上漲天數", t: "num", u: "天"},
  {g: "change", k: "downDays", label: "連續下跌天數", t: "num", u: "天"},
  {g: "change", k: "limitUp", label: "漲停", t: "bool"},
  {g: "change", k: "limitDown", label: "跌停", t: "bool"},
  {g: "tech", k: "aboveMa5", label: "收盤在5MA之上", t: "bool"},
  {g: "tech", k: "aboveMa10", label: "收盤在10MA之上", t: "bool"},
  {g: "tech", k: "aboveMa20", label: "收盤在20MA之上", t: "bool"},
  {g: "tech", k: "aboveMa60", label: "收盤在60MA之上", t: "bool"},
  {g: "tech", k: "bull", label: "多頭排列（5>10>20>60）", t: "bool"},
  {g: "tech", k: "bear", label: "空頭排列（5<10<20<60）", t: "bool"},
  {g: "tech", k: "bias5", label: "與5MA乖離", t: "num", u: "%"},
  {g: "tech", k: "bias10", label: "與10MA乖離", t: "num", u: "%"},
  {g: "tech", k: "bias20", label: "與20MA乖離", t: "num", u: "%"},
  {g: "tech", k: "bias60", label: "與60MA乖離", t: "num", u: "%"},
  {g: "tech", k: "macdGold", label: "MACD 黃金交叉（今日）", t: "bool"},
  {g: "tech", k: "macdDead", label: "MACD 死亡交叉（今日）", t: "bool"},
  {g: "tech", k: "macdAbove0", label: "DIF 在 0 軸之上", t: "bool"},
  {g: "tech", k: "macdDif", label: "MACD DIF", t: "num", u: ""},
  {g: "tech", k: "macdOsc", label: "MACD 柱狀體（DIF−MACD）", t: "num", u: ""},
  {g: "tech", k: "k9", label: "KD 的 K 值（9日）", t: "num", u: ""},
  {g: "tech", k: "d9", label: "KD 的 D 值（9日）", t: "num", u: ""},
  {g: "tech", k: "kdGold", label: "KD 黃金交叉（今日）", t: "bool"},
  {g: "tech", k: "kdDead", label: "KD 死亡交叉（今日）", t: "bool"},
  {g: "tech", k: "rsi14", label: "RSI（14日）", t: "num", u: ""},
  {g: "tech", k: "bbPos", label: "布林通道位置（0=下軌、1=上軌）", t: "num", u: ""},
  {g: "tech", k: "bbWidth", label: "布林通道寬度", t: "num", u: "%"},
  {g: "basic", k: "mkt", label: "市場", t: "select"},
  {g: "basic", k: "sec", label: "族群", t: "select"},
  {g: "basic", k: "cap", label: "股本", t: "num", u: "億"},
  {g: "basic", k: "dt", label: "可現股當沖", t: "bool"},
  {g: "basic", k: "dts", label: "暫停先賣後買當沖", t: "bool"},
  {g: "basic", k: "excluded", label: "處置／注意股", t: "bool"},
  {g: "big", k: "big", label: "千張大戶持股比例", t: "num", u: "%"},
  {g: "big", k: "bigChg", label: "千張大戶持股週增減", t: "num", u: "百分點"},
  {g: "big", k: "holders", label: "股東人數", t: "num", u: "人"},
  {g: "big", k: "holdersChg", label: "股東人數週增減", t: "num", u: "%"},
  {g: "chip", k: "foreign", label: "外資買賣超（最新日）", t: "num", u: "張"},
  {g: "chip", k: "trust", label: "投信買賣超（最新日）", t: "num", u: "張"},
  {g: "chip", k: "f5", label: "外資近5日買賣超", t: "num", u: "張"},
  {g: "chip", k: "i5", label: "投信近5日買賣超", t: "num", u: "張"},
  {g: "chip", k: "fDays", label: "外資連買天數（負＝連賣）", t: "num", u: "天"},
  {g: "chip", k: "iDays", label: "投信連買天數（負＝連賣）", t: "num", u: "天"},
  {g: "chip", k: "mg", label: "融資餘額", t: "num", u: "張"},
  {g: "chip", k: "mgChg", label: "融資增減", t: "num", u: "張"},
  {g: "chip", k: "ss", label: "融券餘額", t: "num", u: "張"},
  {g: "chip", k: "ssChg", label: "融券增減", t: "num", u: "張"},
  {g: "chip", k: "msr", label: "券資比", t: "num", u: "%"},
  {g: "fund", k: "pe", label: "本益比", t: "num", u: "倍"},
  {g: "fund", k: "pb", label: "股價淨值比", t: "num", u: "倍"},
  {g: "fund", k: "dy", label: "殖利率", t: "num", u: "%"},
  {g: "fund", k: "eps", label: "最近一季 EPS", t: "num", u: "元"},
  {g: "fund", k: "rev", label: "月營收", t: "num", u: "億"},
  {g: "fund", k: "revYoY", label: "月營收年增率", t: "num", u: "%"},
  {g: "fund", k: "revMoM", label: "月營收月增率", t: "num", u: "%"},
  {g: "fund", k: "revCumYoY", label: "累計營收年增率", t: "num", u: "%"},
  {g: "disp", k: "inDisp", label: "處置中（分盤撮合）", t: "bool"},
  {g: "disp", k: "riskDisp", label: "再被注意一次就處置（官方名單）", t: "bool"},
  {g: "disp", k: "noticeToday", label: "最近交易日被公布注意", t: "bool"},
  {g: "disp", k: "noticeCons", label: "連續注意天數", t: "num", u: "天"},
  {g: "disp", k: "notice10", label: "近10個交易日注意次數", t: "num", u: "次"},
  {g: "disp", k: "notice30", label: "近30個交易日注意次數", t: "num", u: "次"},
  {g: "disp", k: "exitedDisp", label: "近期剛出關（10天內）", t: "bool"},
  {g: "plan", k: "rr", label: "做多風報比（試算）", t: "num", u: ""},
  {g: "plan", k: "planOk", label: "做多試算達標（風報比）", t: "bool"},
  {g: "plan", k: "limGap", label: "進場離漲停距離", t: "num", u: "%"},
  {g: "plan", k: "dtOk", label: "可現股當沖（無資料視為可）", t: "bool"},
  {g: "plan", k: "rrShort", label: "做空風報比（試算）", t: "num", u: ""},
  {g: "plan", k: "planOkShort", label: "做空試算達標（風報比）", t: "bool"}
];
var FIELD_BY_KEY = {};
FIELDS.forEach(function (f) { FIELD_BY_KEY[f.k] = f; });

function matchRule(m, r) {
  var f = FIELD_BY_KEY[r.k], v = m[r.k];
  if (!f || v == null) return false;  // 沒有資料（例如附加資料還沒抓到）一律不符合
  if (f.t === "bool") return v === (r.val === true);
  if (f.t === "select") return r.op === "!=" ? v !== r.val : v === r.val;
  var a = Number(r.val), b = Number(r.val2);
  if (r.val === "" || r.val == null || !isFinite(a)) return false;   // 欄位清空/打錯：不要把 Number("")=0 當門檻
  if (r.op === ">=") return v >= a;
  if (r.op === "<=") return v <= a;
  if (r.op === "between") return r.val2 !== "" && r.val2 != null && isFinite(b) && v >= Math.min(a, b) && v <= Math.max(a, b);
  return false;
}
function matchAll(m, rules) { return rules.every(function (r) { return matchRule(m, r); }); }

function presets(crit, sc, lc) {
  sc = sc || {chg_max: -2, close_pos_max: 0.33};
  lc = lc || {chg_min: 2, close_pos_min: 0.67};
  return [
    {name: "今日候選規則", rules: [
      {k: "turnover", op: ">=", val: crit.turnover_min_yi}, {k: "volRatio", op: ">=", val: crit.vol_ratio_min},
      {k: "amp5", op: ">=", val: crit.amp5_min}, {k: "excluded", val: false}, {k: "dtOk", val: true}, {k: "limitDown", val: false},
      {k: "chg", op: ">=", val: lc.chg_min}, {k: "closePos", op: ">=", val: lc.close_pos_min},
      {k: "limGap", op: ">=", val: 2.04}, {k: "planOk", val: true}]},
    {name: "跌破支撐", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "volRatio", op: ">=", val: 2}, {k: "breakdown20", val: true}, {k: "excluded", val: false}]},
    {name: "空頭排列", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "bear", val: true}, {k: "aboveMa5", val: false}, {k: "excluded", val: false}]},
    {name: "外資投信同賣", rules: [
      {k: "foreign", op: "<=", val: -100}, {k: "trust", op: "<=", val: -100}, {k: "turnover", op: ">=", val: 1}, {k: "excluded", val: false}]},
    {name: "外資連買", rules: [
      {k: "fDays", op: ">=", val: 3}, {k: "turnover", op: ">=", val: 0.5}, {k: "excluded", val: false}]},
    {name: "突破平台整理", rules: [
      {k: "boxWidth", op: "<=", val: 10}, {k: "boxAbove", val: true}, {k: "volRatio", op: ">=", val: 1.5},
      {k: "turnover", op: ">=", val: 0.5}, {k: "excluded", val: false}]},
    {name: "爆量突破", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "volRatio", op: ">=", val: 2}, {k: "breakout20", val: true}, {k: "excluded", val: false}]},
    {name: "多頭排列", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "bull", val: true}, {k: "aboveMa5", val: true}, {k: "excluded", val: false}]},
    {name: "強勢連漲", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "upDays", op: ">=", val: 3}, {k: "ret5", op: ">=", val: 5}]},
    {name: "量縮整理", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "volRatio", op: "<=", val: 0.6}, {k: "amp5", op: "<=", val: 2.5}, {k: "aboveMa20", val: true}]},
    {name: "外資投信同買", rules: [
      {k: "foreign", op: ">=", val: 100}, {k: "trust", op: ">=", val: 100}, {k: "turnover", op: ">=", val: 1}, {k: "excluded", val: false}]},
    {name: "MACD翻多", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "macdGold", val: true}, {k: "aboveMa20", val: true}, {k: "excluded", val: false}]},
    {name: "KD低檔金叉", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "kdGold", val: true}, {k: "k9", op: "<=", val: 30}, {k: "excluded", val: false}]},
    {name: "大戶增持", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "bigChg", op: ">=", val: 0.5}, {k: "holdersChg", op: "<=", val: 0}, {k: "excluded", val: false}]},
    {name: "營收高成長", rules: [
      {k: "turnover", op: ">=", val: 1}, {k: "revYoY", op: ">=", val: 30}, {k: "revCumYoY", op: ">=", val: 20}, {k: "aboveMa20", val: true}]},
    {name: "低本益比高殖利率", rules: [
      {k: "turnover", op: ">=", val: 0.5}, {k: "pe", op: "between", val: 0, val2: 12}, {k: "dy", op: ">=", val: 5}]},
    {name: "當沖熱門", rules: [
      {k: "dt", val: true}, {k: "dts", val: false}, {k: "turnover", op: ">=", val: 5}, {k: "amp", op: ">=", val: 4}, {k: "excluded", val: false}]}
  ];
}

var DT = {sma: sma, tick: tick, roundDown: roundDown, roundUp: roundUp, prep: prep, plan: plan, planShort: planShort, metrics: metrics, amp5Of: amp5Of, levels: levels,
          FIELDS: FIELDS, GROUPS: GROUPS, FIELD_BY_KEY: FIELD_BY_KEY, macd: macd, kd: kd, rsi: rsi, ema: ema, matchRule: matchRule, matchAll: matchAll, presets: presets,
          MA_PERIODS: MA_PERIODS};
root.DT = DT;
if (typeof module !== "undefined" && module.exports) module.exports = DT;

// ====================== 以下為畫面（只在瀏覽器執行） ======================
if (typeof document === "undefined" || !document.getElementById("app")) return;

var MARKET = null, PICKS = null, LIVE = null, REVIEW = null, OPT = null, STOCKS = [], BY_CODE = {}, PICK_BY_CODE = {}, SHORT_BY_CODE = {};
var state = {tab: "picks", rules: [], sortKey: "turnover", sortDir: -1, text: "", picker: false, open: {}};

function h(tag, attrs) {
  var el = document.createElement(tag), i;
  for (var k in (attrs || {})) {
    var v = attrs[k];
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.indexOf("on") === 0) el[k] = v;
    else if (k === "value" || k === "selected" || k === "checked" || k === "disabled") el[k] = v;
    else el.setAttribute(k, v);
  }
  var add = function (ch) {
    if (ch == null || ch === false) return;
    if (Array.isArray(ch)) { ch.forEach(add); return; }
    el.appendChild(typeof ch === "object" ? ch : document.createTextNode(String(ch)));
  };
  for (i = 2; i < arguments.length; i++) add(arguments[i]);
  return el;
}
function f2(x) { return x == null ? "—" : Number(x).toFixed(2); }
function fp(x) { return x == null ? "—" : (x >= 0 ? "+" : "") + Number(x).toFixed(2) + "%"; }
function fi(x) { return x == null ? "—" : Math.round(x).toLocaleString(); }
function cls(x) { return x == null ? "" : x > 0 ? "up" : x < 0 ? "down" : ""; }
function mktName(m) { return m === "TWSE" ? "上市" : m === "TPEX" ? "上櫃" : m; }
function md(d) { return d ? d.slice(5).replace("-", "/") : "—"; }
// 處置／注意狀態標籤
function dispBadge(m) {
  var d = (m && m.disp) || {};
  if (d.st === "in") return h("span", {class: "badge bad"}, "處置中" + (d.min ? " " + d.min + "分盤" : "") + (d.lv === 2 ? "（二次）" : ""));
  if (d.st === "risk") return h("span", {class: "badge"}, "再注意就處置" + (d.second ? "（二次）" : ""));
  if (d.today) return h("span", {class: "badge warn"}, "注意" + (d.cons > 1 ? " 連" + d.cons : "") + "｜10日" + d.c10 + "次");
  if (d.st === "exited") return h("span", {class: "badge ok"}, md(d.end) + " 出關");
  return null;
}

function critOf() {
  var c = MARKET.criteria;
  return {avg_days: c.avg_days, limit_down_pct: c.limit_down_pct, vol_ratio_min: c.vol_ratio_min,
          amp5_min: c.amp5_min, turnover_min_yi: c.turnover_min / 1e8};
}

async function init() {
  var app = document.getElementById("app");
  try {
    var res = await Promise.all([fetch("data/market.json", {cache: "no-cache"}),
                                 fetch("picks.json", {cache: "no-cache"}).catch(function () { return null; }),
                                 fetch("data/live_events.json", {cache: "no-cache"}).catch(function () { return null; }),
                                 fetch("data/review.json", {cache: "no-cache"}).catch(function () { return null; }),
                                 fetch("data/optimize.json", {cache: "no-cache"}).catch(function () { return null; })]);
    if (!res[0].ok) throw new Error("data/market.json HTTP " + res[0].status);
    MARKET = await res[0].json();
    try { PICKS = res[1] && res[1].ok ? await res[1].json() : null; } catch (e) { PICKS = null; }   // picks 壞了只影響候選頁，不要拖垮全站
    try { LIVE = res[2] && res[2].ok ? await res[2].json() : null; } catch (e) { LIVE = null; }
    try { REVIEW = res[3] && res[3].ok ? await res[3].json() : null; } catch (e) { REVIEW = null; }
    try { OPT = res[4] && res[4].ok ? await res[4].json() : null; } catch (e) { OPT = null; }
  } catch (e) {
    app.textContent = "資料載入失敗：" + e.message + "。請到 GitHub Actions 執行 backfill 或 snapshot 產生資料。";
    return;
  }
  if (!MARKET || !Array.isArray(MARKET.stocks) || !Array.isArray(MARKET.dates) || !MARKET.criteria || !MARKET.price || !MARKET.short) {
    app.textContent = "資料格式不完整（market.json 缺少必要欄位）。請到 GitHub Actions 重新執行 snapshot 產生資料。";
    return;
  }
  if (PICKS) { PICKS.picks = Array.isArray(PICKS.picks) ? PICKS.picks : []; PICKS.shorts = Array.isArray(PICKS.shorts) ? PICKS.shorts : []; }
  var crit = critOf(), skipped = 0;
  MARKET.stocks.forEach(function (s) {
    try {   // 單檔資料壞了就跳過那一檔，不要讓全站停在「載入中…」
      var p = prep(s, MARKET.dates, !!MARKET.disp);
      if (p.c.length < 2) return;
      var m = metrics(p, crit, MARKET.price, MARKET.short, MARKET.long);
      STOCKS.push({p: p, m: m}); BY_CODE[p.code] = STOCKS[STOCKS.length - 1];
    } catch (e) { skipped++; if (window.console) console.warn("跳過一檔資料異常的股票", s && s.code, e); }
  });
  if (skipped && window.console) console.warn("共有 " + skipped + " 檔股票資料異常被跳過");
  if (PICKS && PICKS.picks) PICKS.picks.forEach(function (x) { PICK_BY_CODE[x.symbol] = x; });
  if (PICKS && PICKS.shorts) PICKS.shorts.forEach(function (x) { SHORT_BY_CODE[x.symbol] = x; });
  try { var saved = JSON.parse(localStorage.getItem("dt_rules2") || "null"); if (saved && saved.length) state.rules = saved; } catch (e) {}
  try { state.rules = state.rules.filter(function (r) { return FIELD_BY_KEY[r.k]; }); } catch (e) { state.rules = []; }
  var hs = (location.hash || "").replace("#", "");
  if (hs === "query" || hs === "disp" || hs === "search" || hs === "ov" || hs === "inst" || hs === "outlook") state.tab = hs;
  render();
  startLivePoll();
  window.addEventListener("resize", function () { if (overlay) redrawChart(); });
}

function render() {
  var app = document.getElementById("app");
  app.innerHTML = "";
  var view = {picks: renderPicks, ov: renderOverview, outlook: renderOutlook, inst: renderInst, query: renderQuery, search: renderSearch, disp: renderDisp}[state.tab] || renderPicks;
  app.appendChild(view());
  app.appendChild(bottomNav());
  app.appendChild(themeBar());
  app.appendChild(h("p", {class: "note"}, "僅依公開資料與固定規則計算，不是投資建議；進場價為「昨高上方一檔」，未使用今日試撮價。"));
  app.appendChild(sourceLine());
  if (LIVE && LIVE.index) applyLiveIndex(LIVE.index);
}

// 外觀：跟隨系統／淺色／深色（存在這台裝置）
function themeBar() {
  var cur = "auto";
  try { cur = localStorage.getItem("dt_theme") || "auto"; } catch (e) {}
  return h("div", {class: "seg2", style: "max-width:320px"}, [["auto", "跟隨系統"], ["light", "淺色"], ["dark", "深色"]].map(function (o) {
    return h("button", {class: o[0] === cur ? "on" : "", onclick: function () {
      try { if (o[0] === "auto") localStorage.removeItem("dt_theme"); else localStorage.setItem("dt_theme", o[0]); } catch (e) {}
      if (o[0] === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", o[0]);
      render();
    }}, o[1]);
  }));
}

// ---------- 盤中即時更新（指數＋台指期） ----------
// 來源：即時監控寫的 live_events.json（每 20 秒輪詢；檔案由 Actions 約每 2 分鐘推送；分頁在背景時不抓）。
// （證交所 MIS 不允許跨域，瀏覽器無法直連）
var liveTimer = null;

function liveAmount(s) {
  var q = LIVE && LIVE.quotes && LIVE.quotes[s.p.code];
  if (q && q.p != null && q.v) return q.p * q.v * 1000 / 1e8;
  return null;
}
function renderHot(boxEl) {
  var box = boxEl || document.getElementById("hot-list");
  if (!box) return;
  var live = STOCKS.some(function (s) { return liveAmount(s) != null; });
  var hot = STOCKS.slice().sort(function (a, b) {
    var va = liveAmount(a), vb = liveAmount(b);
    return (vb != null ? vb : (b.m.turnover || 0)) - (va != null ? va : (a.m.turnover || 0));
  }).slice(0, 10);
  box.innerHTML = "";
  hot.forEach(function (s) {
    var amt = liveAmount(s);
    box.appendChild(stockRow(s, amt != null ? "即時成交 " + f2(amt) + " 億" : "成交 " + f2(s.m.turnover) + " 億"));
  });
  if (live) box.appendChild(h("p", {class: "note"}, "盤中以即時成交金額排序（約每 2 分鐘更新）"));
}
function applyLiveQuotes(qs) {
  var lb = document.getElementById("live-breadth");
  if (lb) {
    var up = 0, dn = 0, lu = 0, ld = 0, t = "";
    Object.keys(qs).forEach(function (c) {
      var q = qs[c]; if (q.chg == null) return;
      if (q.chg > 0) up++; else if (q.chg < 0) dn++;
      if (q.chg >= 9.5) lu++; if (q.chg <= -9.5) ld++;
      if (q.t > t) t = q.t;
    });
    lb.textContent = "盤中即時（收錄清單）：上漲 " + up + "・下跌 " + dn + "・漲停 " + lu + "・跌停 " + ld + (t ? "（" + t + "）" : "");
  }
  document.querySelectorAll("[data-lq]").forEach(function (el) {
    var q = qs[el.getAttribute("data-lq")];
    if (!q || q.p == null) return;
    el.textContent = "即時 " + q.p + " " + (q.chg > 0 ? "+" : "") + q.chg + "%";
    el.className = "lq " + (q.chg > 0 ? "up" : q.chg < 0 ? "down" : "");
  });
  document.querySelectorAll("[data-lp]").forEach(function (el) {
    var q = qs[el.getAttribute("data-lp")];
    if (!q || q.p == null) return;
    el.textContent = q.p; el.className = q.chg > 0 ? "up" : q.chg < 0 ? "down" : "";
  });
  document.querySelectorAll("[data-lc]").forEach(function (el) {
    var q = qs[el.getAttribute("data-lc")];
    if (!q || q.p == null) return;
    el.textContent = (q.chg > 0 ? "+" : "") + q.chg + "%"; el.className = (q.chg > 0 ? "up" : q.chg < 0 ? "down" : "") + " small";
  });
  checkAlerts(qs);
}
function lqSpan(code) { return h("span", {"data-lq": code, class: "lq"}, ""); }
function startLivePoll() {
  if (liveTimer) return;
  var tick = function () {
    if (document.hidden) return;
    fetch("data/live_events.json", {cache: "no-cache"}).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { if (j) { LIVE = j; if (j.index) applyLiveIndex(j.index); if (j.quotes) applyLiveQuotes(j.quotes); } }).catch(function () {});
  };
  liveTimer = setInterval(tick, 20000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tick(); });
  tick();
}
function setLiveTile(k, z, y, t) {
  // 用指數自己的時間判斷收盤（夜盤監控仍會更新檔案時間，不能拿來當「即時」）
  t = t && t >= "13:33" ? "收盤" : "即時 " + (t || "");   // 指數正式收盤約 13:33 公布
  var chg = (z / y - 1) * 100, v = document.getElementById("lv-" + k + "-v"), s = document.getElementById("lv-" + k + "-s");
  if (v) v.textContent = k === "twse" ? fi(z) : f2(z);
  if (s) { s.textContent = (chg >= 0 ? "▲ " : "▼ ") + fp(chg) + "（" + t + "）"; s.className = "small " + cls(chg); }
  var hd = document.getElementById("lv-" + k + "-h");
  if (hd) { hd.textContent = fmt2c(z) + " " + (chg >= 0 ? "▲ " : "▼ ") + fmt2c(Math.abs(z - y)) + "（" + fp(chg) + "）"; hd.className = "chv " + cls(chg); }
  var ts = document.getElementById("lv-ts");
  if (ts) ts.textContent = t;
}
function applyLiveIndex(ix) {
  if (!ix) return;
  if (ix.twse && ix.twse.z) setLiveTile("twse", ix.twse.z, ix.twse.y, (ix.twse.t || ix.ts || "").slice(0, 5));
  if (ix.tpex && ix.tpex.z) setLiveTile("tpex", ix.tpex.z, ix.tpex.y, (ix.tpex.t || ix.ts || "").slice(0, 5));
  var f = ix.fut, v = document.getElementById("lv-fut-v"), box = document.getElementById("lv-fut-chart");
  if (f && v) {
    if (f.diff == null && f.last && f.ref) { f.diff = f.last - f.ref; f.rate = f.diff / f.ref * 100; }
    v.textContent = fi(f.last) + " " + (f.diff >= 0 ? "▲ " : "▼ ") + fi(Math.abs(f.diff)) + "（" + fp(f.rate) + "）";
    v.className = "chv " + cls(f.diff);
    var lab = document.getElementById("lv-fut-label");
    if (lab) lab.textContent = "台指期" + (f.sess === "night" ? "（夜盤）" : "（日盤）");
    var tm = document.getElementById("lv-fut-time");
    if (tm) tm.textContent = " 即時 " + (ix.ts || "");
    if (box && f.ticks && f.ticks.length) { box.innerHTML = ""; box.appendChild(futChartNode(f)); }
    var note = document.getElementById("lv-fut-note");
    if (note) note.textContent = "近月合約 " + (f.name || "") + "；即時更新 " + (ix.ts || "") + "（即時監控供應，約每 2 分鐘）。";
  }
}
// 頁面最下方的資料來源
function sourceLine() {
  var A = MARKET.asof || {}, parts = [["行情", MARKET.dataDate], ["法人", A.inst], ["融資", A.margin], ["本益比", A.val],
    ["營收", A.revenue], ["EPS", A.eps], ["千張大戶", A.tdcc], ["處置／注意", MARKET.dispDate]];
  var ov = MARKET.ov && MARKET.ov.idx && MARKET.ov.idx.TWSE;
  if (ov && ov.length) parts.splice(1, 0, ["大盤", ov[ov.length - 1][0]]);
  var link = function (t, u) { return h("a", {href: u, target: "_blank", rel: "noopener"}, t); };
  return h("p", {class: "src"}, "資料來源：", link("臺灣證券交易所", "https://www.twse.com.tw/"), "、",
    link("證券櫃檯買賣中心", "https://www.tpex.org.tw/"), "、", link("臺灣集中保管結算所", "https://www.tdcc.com.tw/"),
    "（公開資料）。資料日：" + parts.filter(function (x) { return x[1]; }).map(function (x) {
      return x[0] + " " + (x[1].length === 10 ? md(x[1]) : x[1]); }).join("、") + "。");
}

// ---------- 下方導覽列 ----------
var ICONS = {  // 線條圖示（24x24）
  picks: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01",
  ov: "M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z",
  inst: "M3 21h18M5 21v-9M10 21v-9M14 21v-9M19 21v-9M2 10l10-7 10 7z",
  query: "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6",
  search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.35-4.35",
  disp: "M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0zM12 9v4M12 17h.01",
  outlook: "M3 17l5-6 4 3 6-8M14 6h4v4"
};
function icon(name) {
  var ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "ico");
  path.setAttribute("d", ICONS[name]); svg.appendChild(path);
  return svg;
}
function goTab(t) {
  state.tab = t;
  try { history.replaceState(null, "", t === "picks" ? location.pathname : "#" + t); } catch (e) {}
  render(); window.scrollTo(0, 0);
  if (t === "search") setTimeout(function () { var el = document.getElementById("q"); if (el) el.focus(); }, 0);
}
function bottomNav() {
  // 紅點＝還沒看過的「新進處置」檔數；打開處置頁後就算看過，紅點消失，有新的股票進處置才會再亮
  var seen = lsGet("dt_disp_seen"), act = MARKET.disp ? (MARKET.disp.active || []).map(function (d) { return d.code + "@" + d.start; }) : [];
  if (state.tab === "disp") { lsSet("dt_disp_seen", act); seen = act; }
  var nd = act.filter(function (k) { return seen.indexOf(k) < 0; }).length;
  return h("nav", {class: "bnav"}, [["picks", "當沖"], ["outlook", "大盤預估"], ["query", "篩選"], ["search", "查詢"], ["inst", "法人"], ["disp", "處置"], ["ov", "盤後總覽"]].map(function (x) {
    var on = state.tab === x[0];
    return h("button", {class: on ? "on" : "", "aria-current": on ? "page" : null, onclick: function () { goTab(x[0]); }},
      icon(x[0]), h("span", {}, x[1]), x[0] === "disp" && nd ? h("i", {class: "dot"}, nd) : null);
  }));
}


// ---------- 總覽（大盤、資金、籌碼） ----------
function fmt1(x) { return x == null ? "—" : Number(x).toLocaleString(undefined, {minimumFractionDigits: 1, maximumFractionDigits: 1}); }
function sgn1(x, u) { return x == null ? "—" : (x > 0 ? "+" : "") + fmt1(x) + (u || ""); }
function ovCard(title, sub) {
  var c = h("section", {class: "ov"});
  c.appendChild(h("div", {class: "ovh"}, h("h3", {}, title), sub ? h("span", {class: "meta"}, sub) : null));
  return c;
}
function spark(vals, w, hgt) {
  var ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 " + w + " " + hgt); svg.setAttribute("class", "spark");
  var mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals), rg = (mx - mn) || 1;
  var pts = vals.map(function (v, i) { return [(i / Math.max(1, vals.length - 1)) * (w - 8) + 4, hgt - 4 - (v - mn) / rg * (hgt - 8)]; });
  var path = document.createElementNS(ns, "polyline");
  path.setAttribute("points", pts.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" "));
  svg.appendChild(path);
  var dot = document.createElementNS(ns, "circle"), lp = pts[pts.length - 1];
  dot.setAttribute("cx", lp[0]); dot.setAttribute("cy", lp[1]); dot.setAttribute("r", 3.5);
  svg.appendChild(dot);
  return svg;
}
function miniBars(vals) {  // 近 5 日小長條：紅＝買超、綠＝賣超
  var mx = Math.max.apply(null, vals.map(function (v) { return Math.abs(v); })) || 1;
  return h("span", {class: "mbars"}, vals.map(function (v) {
    return h("i", {class: v >= 0 ? "up" : "down", style: "height:" + Math.max(3, Math.abs(v) / mx * 26) + "px"});
  }));
}
function nameOf(c) { var s = BY_CODE[c]; return s ? s.p.name : c; }
function codeLink(c, extra) {
  return h("span", {class: "cl", onclick: function () { openDetail(c); }}, h("b", {}, nameOf(c)), " ", h("span", {class: "meta"}, c), extra ? " " : null, extra || null);
}

function fmt2c(x) { return x == null ? "—" : Number(x).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
// 線圖＋下方量柱（仿看盤軟體）：pts＝[{x 標籤, c 收盤, v 量, up 紅綠}]
function lineVolChart(pts, opt) {
  opt = opt || {};
  var ns = "http://www.w3.org/2000/svg", W = 360, H1 = 150, H2 = 60, GAP = 22, R = 52, L = 6, H = H1 + GAP + H2 + 4;
  var svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 " + W + " " + H); svg.setAttribute("class", "lvc");
  var el = function (tag, at, txt) { var e = document.createElementNS(ns, tag); for (var k in at) e.setAttribute(k, at[k]); if (txt != null) e.textContent = txt; svg.appendChild(e); return e; };
  var cs = pts.map(function (p) { return p.c; }), vs = pts.map(function (p) { return p.v || 0; });
  var mn = Math.min.apply(null, cs), mx = Math.max.apply(null, cs), pad = (mx - mn) * 0.08 || 1; mn -= pad; mx += pad;
  var vmx = Math.max.apply(null, vs) || 1, n = pts.length, pw = (W - R - L) / n;
  var X = function (i) { return L + pw * (i + 0.5); }, Y = function (v) { return 6 + (1 - (v - mn) / (mx - mn)) * (H1 - 12); };
  // 價格格線與右側刻度
  var step = niceStep((mx - mn) / 4);
  for (var t = Math.ceil(mn / step) * step; t <= mx; t += step) {
    el("line", {x1: L, x2: W - R + 4, y1: Y(t), y2: Y(t), class: "gl"});
    el("text", {x: W - R + 8, y: Y(t) + 4, class: "ax"}, opt.intY || step >= 1 ? Math.round(t).toLocaleString() : t.toFixed(2));
  }
  el("polyline", {points: pts.map(function (p, i) { return X(i).toFixed(1) + "," + Y(p.c).toFixed(1); }).join(" "), class: "pl"});
  // x 軸標籤
  var xn = opt.xn || 6, ev = Math.max(1, Math.floor(n / xn));
  el("line", {x1: L, x2: W - R + 4, y1: H1, y2: H1, class: "bl"});
  for (var i = 0; i < n; i += ev) {
    el("line", {x1: X(i), x2: X(i), y1: H1, y2: H1 + 4, class: "bl"});
    el("text", {x: X(i), y: H1 + 16, class: "ax", "text-anchor": i === 0 ? "start" : "middle"}, pts[i].x);
  }
  // 量柱
  var vb = H1 + GAP, vstep = niceStep(vmx / 3);
  for (var vt = vstep; vt <= vmx; vt += vstep) {
    var yy = vb + H2 - vt / vmx * H2;
    el("line", {x1: L, x2: W - R + 4, y1: yy, y2: yy, class: "gl"});
    el("text", {x: W - R + 8, y: yy + 4, class: "ax"}, Math.round(vt).toLocaleString());
  }
  pts.forEach(function (p, i) {
    var bh = (p.v || 0) / vmx * H2;
    el("rect", {x: X(i) - Math.max(0.6, pw * 0.35), y: vb + H2 - bh, width: Math.max(1.2, pw * 0.7), height: bh, class: p.up ? "vu" : "vd"});
  });
  el("line", {x1: L, x2: W - R + 4, y1: vb + H2, y2: vb + H2, class: "bl"});
  return svg;
}
function niceStep(x) {
  var p = Math.pow(10, Math.floor(Math.log10(x || 1))), f = x / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2.5 : f < 7.5 ? 5 : 10) * p;
}
function ovMarket(box, O) {
  var ix = O.idx.TWSE || [];
  if (ix.length < 2) { box.appendChild(h("p", {class: "note"}, "大盤資料還沒抓到（執行 extra 後會出現）。")); return; }
  var L = ix[ix.length - 1], d = L[0], close = L[1], chgPt = L[2], prev = close - chgPt, chg = chgPt / prev * 100;
  var v20 = ix.slice(-21, -1).map(function (r) { return r[3]; }), vavg = v20.reduce(function (a, b) { return a + b; }, 0) / (v20.length || 1);
  var c = ovCard("大盤", "資料到 " + md(d) + " 收盤");
  c.firstChild.appendChild(h("span", {class: "meta", id: "lv-ts"}));
  var tp = O.idx.TPEX || [], TL = tp[tp.length - 1];
  var tile = function (label, val, sub, sc, idv, ids) { return h("div", {class: "tile"}, h("div", {class: "meta"}, label),
    h("div", {class: "tv", id: idv || null}, val), h("div", {class: "small " + (sc || "meta"), id: ids || null}, sub)); };
  var grid = h("div", {class: "tiles"});
  grid.appendChild(tile("加權指數", fi(close), (chg >= 0 ? "▲ " : "▼ ") + fp(chg), cls(chg), "lv-twse-v", "lv-twse-s"));
  grid.appendChild(tile("上市成交值", fi(L[3]) + " 億", "平常的 " + (L[3] / vavg).toFixed(1) + " 倍（前20日均 " + fi(vavg) + " 億）"));
  if (TL) {
    var tv20 = tp.slice(-21, -1).map(function (r) { return r[3]; }), tavg = tv20.reduce(function (a, b) { return a + b; }, 0) / (tv20.length || 1);
    var tchg = TL[2] / (TL[1] - TL[2]) * 100;
    grid.appendChild(tile("櫃買指數", f2(TL[1]), (tchg >= 0 ? "▲ " : "▼ ") + fp(tchg), cls(tchg), "lv-tpex-v", "lv-tpex-s"));
    grid.appendChild(tile("上櫃成交值", fi(TL[3]) + " 億", "平常的 " + (TL[3] / tavg).toFixed(1) + " 倍"));
  }
  c.appendChild(grid);
  // 漲跌家數（普通股）
  var CN = O.cnt || {};
  [["TWSE", "上市"], ["TPEX", "上櫃"]].forEach(function (m) {
    var k = CN[m[0]];
    if (!k) return;
    var n = k[0] + k[1] + k[2] || 1;
    c.appendChild(h("div", {class: "brd"},
      h("div", {class: "bh"}, h("span", {}, h("b", {}, m[1] + "漲跌家數 "), O.rank && O.rank.date !== d ? h("span", {class: "meta small"}, md(O.rank.date)) : null),
        h("span", {}, h("b", {class: "up"}, "▲" + k[0]), h("span", {class: "meta", style: "cursor:pointer;text-decoration:underline",
          onclick: function () { state.ovLuAll = true; state.ovLu = "top"; render();
            var el = document.getElementById("lu-card"); if (el) el.scrollIntoView({behavior: "smooth"}); }}, "（漲停 " + k[3] + "）"), " ",
          h("span", {class: "meta"}, "平 " + k[2] + " "), h("b", {class: "down"}, "▼" + k[1]), h("span", {class: "meta"}, "（跌停 " + k[4] + "）"))),
      h("div", {class: "sbar"}, h("i", {class: "u", style: "width:" + (k[0] / n * 100) + "%"}), h("i", {class: "f", style: "width:" + (k[2] / n * 100) + "%"}),
        h("i", {class: "d", style: "width:" + (k[1] / n * 100) + "%"}))));
  });
  // 加權指數近三個月走勢＋成交值（紅＝上漲日、綠＝下跌日）
  var last = ix.slice(-60);
  c.appendChild(h("div", {class: "chd"}, h("b", {}, "加權指數"),
    h("div", {class: "chv " + cls(chg), id: "lv-twse-h"}, fmt2c(close) + " " + (chg >= 0 ? "▲ " : "▼ ") + fmt2c(Math.abs(chgPt)) + "（" + fp(chg) + "）")));
  c.appendChild(lineVolChart(last.map(function (r) { return {x: md(r[0]), c: r[1], v: r[3], up: r[2] >= 0}; }), {xn: 7}));
  // 櫃買指數近三個月走勢＋成交值
  if (TL) {
    var tlast = tp.slice(-60), tchgp = TL[2] / (TL[1] - TL[2]) * 100;
    c.appendChild(h("div", {class: "chd"}, h("b", {}, "櫃買指數"),
      h("div", {class: "chv " + cls(tchgp), id: "lv-tpex-h"}, fmt2c(TL[1]) + " " + (tchgp >= 0 ? "▲ " : "▼ ") + fmt2c(Math.abs(TL[2])) + "（" + fp(tchgp) + "）")));
    c.appendChild(lineVolChart(tlast.map(function (r) { return {x: md(r[0]), c: r[1], v: r[3], up: r[2] >= 0}; }), {xn: 7}));
  }
  c.appendChild(h("p", {class: "note"}, "盤中（09:00～13:30）指數數字會即時更新；台指期即時圖在大盤預估頁。"));
  box.appendChild(c);
}

function futChartNode(f) {
  if (!window.LightweightCharts) {
    var prevC = f.ref;
    return lineVolChart((f.ticks || []).map(function (t) {
      var up = t[1] >= prevC; prevC = t[1];
      return {x: t[0].slice(0, 2) + ":" + t[0].slice(2), c: t[1], v: t[2], up: up}; }), {xn: 5, intY: true});
  }
  var box = h("div", {class: "tvchart", style: "height:220px"});
  requestAnimationFrame(function () {
    tvKill("fut");
    var chart = LightweightCharts.createChart(box, tvOpts(220)); tvKeep("fut", chart);
    var area = chart.addAreaSeries({ lineColor: "#2563eb", topColor: "rgba(37,99,235,0.25)", bottomColor: "rgba(37,99,235,0.02)", lineWidth: 2 });
    var base = Math.floor(Date.now() / 86400000) * 86400;
    var data = (f.ticks || []).map(function (t) {
      var hh = +t[0].slice(0, 2), mm = +t[0].slice(2, 4);
      return { time: base + hh * 3600 + mm * 60, value: t[1] };
    });
    area.setData(data);
    if (f.ref) area.createPriceLine({ price: f.ref, color: "#868e96", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "昨收" });
    chart.timeScale().fitContent();
    window.__tvFut = { chart: chart, area: area };
  
  });
  return box;
}
function futCard() {
  var O = MARKET.ov || {}, F = O.fut || {};
  var fs = ["night", "day"].filter(function (k) { return F[k] && F[k].ticks && F[k].ticks.length; });
  fs.sort(function (a, b) { return (F[b].date + (b === "night" ? "1" : "0")).localeCompare(F[a].date + (a === "night" ? "1" : "0")); });
  var c = ovCard("台指期", "盤中即時更新（約每 20 秒～2 分鐘）");
  if (!fs.length && !(LIVE && LIVE.index && LIVE.index.fut)) {
    c.appendChild(h("p", {class: "note"}, "台指期資料還沒抓到（執行 extra 後會出現）。"));
    return c;
  }
  var f = fs.length ? F[fs[0]] : null;
  var head = h("div", {class: "chd", id: "lv-fut-head"});
  var chartBox = h("div", {id: "lv-fut-chart"});
  if (f) {
    var dt0 = new Date(+f.date.slice(0, 4), +f.date.slice(4, 6) - 1, +f.date.slice(6, 8));
    if (fs[0] === "night" && (f.time || "") < "150000") dt0.setDate(dt0.getDate() + 1);
    var ds = dt0.getFullYear() + "/" + ("0" + (dt0.getMonth() + 1)).slice(-2) + "/" + ("0" + dt0.getDate()).slice(-2),
        tm = (f.time || "").replace(/^(\d\d)(\d\d)(\d\d)$/, "$1:$2:$3");
    head.appendChild(h("b", {id: "lv-fut-label"}, "台指期" + (fs[0] === "night" ? "（夜盤）" : "（日盤）")));
    head.appendChild(h("span", {class: "meta", id: "lv-fut-time"}, " " + ds + " " + tm));
    head.appendChild(h("div", {class: "chv " + cls(f.diff), id: "lv-fut-v"}, fi(f.last) + " " + (f.diff >= 0 ? "▲ " : "▼ ") + fi(Math.abs(f.diff)) + "（" + fp(f.rate) + "）"));
    chartBox.appendChild(futChartNode(f));
    c.appendChild(head); c.appendChild(chartBox);
    c.appendChild(h("p", {class: "note", id: "lv-fut-note"}, "近月合約 " + f.name + "；日盤 08:45～13:45、夜盤 15:00～隔天 05:00，即時圖由即時監控供應（約每 2 分鐘更新）。"));
  } else {
    head.appendChild(h("b", {id: "lv-fut-label"}, "台指期（日盤）"));
    head.appendChild(h("div", {class: "chv", id: "lv-fut-v"}, "—"));
    c.appendChild(head); c.appendChild(chartBox);
    c.appendChild(h("p", {class: "note", id: "lv-fut-note"}, "盤中即時圖由即時監控供應。"));
  }
  return c;
}

function ovMoney(box, O) {
  var c = ovCard("市場資金流", ""), any = false;
  [["TWSE", "上市"], ["TPEX", "上櫃"]].forEach(function (m) {
    var a = (O.insti || {})[m[0]] || [];
    if (!a.length) return;
    any = true;
    var t = a[a.length - 1];
    if (m[0] === "TWSE") c.firstChild.appendChild(h("span", {class: "meta"}, "法人資料 " + md(t.dt)));
    c.appendChild(h("div", {class: "irow"}, h("b", {}, m[1]), miniBars(a.map(function (x) { return x.t; })), h("b", {class: "iv " + cls(t.t)}, sgn1(t.t, " 億"))));
    c.appendChild(h("div", {class: "chips"}, [["外資", t.f, "f"], ["投信", t.i, "i"], ["自營", t.d, "d"]].map(function (x) {
      return h("span", {class: "chip", style: "cursor:pointer", title: "看三大法人頁",
        onclick: function () { state.instWho = x[2]; goTab("inst"); }}, x[0] + " ", h("b", {class: cls(x[1])}, sgn1(x[1], " 億")), " ›"); })));
  });
  if (any) c.appendChild(h("p", {class: "note"}, "小圖是近 5 天的三大法人合計，最右邊是最新一天。"));
  var mg = O.margin || {};
  if (mg.TWSE || mg.TPEX) {
    c.appendChild(h("h4", {}, "融資融券"));
    var MH = O.mgHist || [], dlt = function (a, b, u) { return a == null || b == null ? "" : (a >= b ? "+" : "") + fi(a - b) + u; };
    var mtile = function (label, val, sub, sc, ser) {
      return h("div", {class: "tile"}, h("div", {class: "meta"}, label), h("div", {class: "tv"}, val), h("div", {class: "small " + (sc || "meta")}, sub),
        ser && ser.length > 2 ? spark(ser, 140, 30) : null);
    };
    var g = h("div", {class: "tiles"}), T = mg.TWSE, P = mg.TPEX;
    if (T && T.amt != null) g.appendChild(mtile("上市融資餘額", fmt1(T.amt) + " 億", sgn1(T.amt - T.amt0, " 億"), cls(T.amt - T.amt0), MH.map(function (r) { return r[1][0]; })));
    if (T && T.short != null) g.appendChild(mtile("上市融券", fi(T.short) + " 張", dlt(T.short, T.short0, " 張") + "・券資比 " + (T.short / T.lots * 100).toFixed(2) + "%",
      cls(T.short - T.short0), MH.filter(function (r) { return r[1][2] != null; }).map(function (r) { return r[1][2]; })));
    if (P) g.appendChild(mtile("上櫃融資", fi(P.lots) + " 張", dlt(P.lots, P.lots0, " 張"), cls(P.lots - P.lots0)));
    if (P && P.short) g.appendChild(mtile("上櫃融券", fi(P.short) + " 張", dlt(P.short, P.short0, " 張") + "・券資比 " + (P.short / P.lots * 100).toFixed(2) + "%", cls(P.short - P.short0)));
    c.appendChild(g);
    c.appendChild(h("p", {class: "note"}, "資料日 " + md((T || P).date) + "；小圖是上市近 " + MH.length + " 日。融資增加＝借錢買股的人變多；融券增加＝放空的人變多，券資比高時容易軋空。"));
  }
  if (any || mg.TWSE) box.appendChild(c);
}

function ovSectors(box, O) {
  var ss = O.sectors || [];
  if (!ss.length) return;
  var days = O.secDays || 1;
  var c = ovCard("資金族群流向", "外資＋投信買賣超" + (days > 1 ? "，近 " + days + " 日" : "，最新一日"));
  var row = function (x) {
    return h("div", {class: "secr", onclick: function () { state.rules = [{k: "sec", op: "=", val: x.s}]; saveRules(); goTab("query"); }},
      h("span", {class: "sn"}, x.s), h("span", {class: "small " + cls(x.chg)}, fp(x.chg)),
      h("span", {class: "small meta"}, x.up + "漲 " + x.dn + "跌"), h("b", {class: "sv " + cls(x.f5)}, sgn1(x.f5, " 億")));
  };
  c.appendChild(h("h4", {}, "買最多"));
  ss.filter(function (x) { return x.f5 > 0; }).slice(0, 5).forEach(function (x) { c.appendChild(row(x)); });
  c.appendChild(h("h4", {}, "賣最多"));
  ss.filter(function (x) { return x.f5 < 0; }).slice(-5).reverse().forEach(function (x) { c.appendChild(row(x)); });
  c.appendChild(h("p", {class: "note"}, "漲跌是成交值加權；點族群會帶到「篩選」並套用該產業。"));
  box.appendChild(c);
}

function ovTdcc(box, O) {
  var c = ovCard("大戶這一週", O.tdcc ? "集保週資料，資料到 " + md(O.tdcc) : "");
  var a = STOCKS.filter(function (s) { return s.p.e.bigChg != null; });
  if (!a.length) {
    c.appendChild(h("p", {class: "note"}, "千張大戶持股比例每週公布一次" + (O.tdcc ? "，目前只有 " + md(O.tdcc) + " 這一週" : "") + "；下一週資料進來後，這裡會列出增持／減持最多的股票。"));
    box.appendChild(c); return;
  }
  var show = function (title, arr) {
    c.appendChild(h("h4", {}, title));
    arr.forEach(function (s) {
      var e = s.p.e;
      c.appendChild(h("div", {class: "lr"}, codeLink(s.p.code, h("span", {class: "meta small"}, s.p.sec || "")),
        h("b", {class: cls(e.bigChg)}, fmt1(e.big - e.bigChg) + "% → " + fmt1(e.big) + "%")));
    });
    c.appendChild(h("button", {class: "btn wide", onclick: function () {
      arr.forEach(function (s) { if (!isWatched(s.p.code)) toggleWatch(s.p.code); }); this.textContent = "已加入追蹤 ✓";
    }}, "追蹤這 " + arr.length + " 檔"));
  };
  a.sort(function (x, y) { return y.p.e.bigChg - x.p.e.bigChg; });
  show("持股比例增加", a.slice(0, 5));
  show("持股比例減少", a.slice(-5).reverse());
  box.appendChild(c);
}

function ovPicks(box) {
  var nL = PICKS && PICKS.picks ? PICKS.picks.length : 0, nS = PICKS && PICKS.shorts ? PICKS.shorts.length : 0;
  var nd = MARKET.disp ? (MARKET.disp.active || []).length : 0, nr = MARKET.disp ? (MARKET.disp.risk || []).length : 0;
  var c = ovCard("那我該看哪幾檔？", "");
  var go = function (label, sub, t) { return h("div", {class: "go", onclick: function () { goTab(t); }}, h("div", {}, h("b", {}, label), h("div", {class: "meta small"}, sub)), h("span", {class: "meta"}, "›")); };
  c.appendChild(go("今日當沖候選", "做多 " + nL + " 檔" + (nS ? "・做空 " + nS + " 檔" : ""), "picks"));
  c.appendChild(go("處置／注意", "處置中 " + nd + " 檔、再注意就處置 " + nr + " 檔", "disp"));
  c.appendChild(go("自己篩選", "用條件找股票", "query"));
  box.appendChild(c);
}

// 盤中監控記下的大額成交／委買賣大單（只有監控名單：今日候選＋自訂）
function ovLive(box) {
  if (!LIVE || !LIVE.events || !LIVE.events.length) return;
  ovFlow(box, "pick");
  ovFlow(box);
  var evs = LIVE.events.filter(function (e) { return e.type !== "flow" && e.type !== "gap" && e.type !== "pick"; });
  if (!evs.length) return;
  var c = ovCard("盤中大單與訊號", md(LIVE.date) + "・監控名單");
  var by = {};
  evs.forEach(function (e) {
    var g = by[e.code] = by[e.code] || {code: e.code, name: e.name, n: 0, buy: 0, sell: 0, val: 0, walls: [], sigs: [], last: e};
    if (e.type === "big") { g.n++; g.val += e.val; g.buy += e.buy || 0; g.sell += e.sell || 0; }
    else if (e.type === "sig") g.sigs.push({k: e.sig, s: e.side});
    else g.walls.push(e);
    g.last = e;
  });
  var rows = Object.keys(by).map(function (k) { return by[k]; }).sort(function (a, b) { return b.val - a.val; });
  rows.forEach(function (g) {
    var lean = g.buy > g.sell * 1.3 ? ["外盤多", "up"] : g.sell > g.buy * 1.3 ? ["內盤多", "down"] : ["均衡", ""];
    var wb = g.walls.filter(function (w) { return w.side === "bid"; }).length, wa = g.walls.length - wb;
    c.appendChild(h("div", {class: "lr", onclick: BY_CODE[g.code] ? function () { openDetail(g.code); } : null},
      h("span", {class: "cl"}, h("b", {}, g.name || g.code), " ", h("span", {class: "meta"}, g.code)),
      h("span", {class: "small"}, g.n ? "大額成交 " + g.n + " 次・" + fmt1(g.val / 1e8) + " 億 " : "", g.n ? h("b", {class: lean[1]}, lean[0]) : null,
        g.walls.length ? h("span", {class: "meta"}, "　大掛單 買" + wb + "／賣" + wa) : null,
        g.sigs.length ? h("span", {}, g.sigs.map(function (k) { return h("span", {class: "ic " + (k.s === "short" ? "down" : "up"), style: "margin-left:4px"}, k.k); })) : null)));
  });
  c.appendChild(h("details", {class: "grp"}, h("summary", {}, h("span", {class: "gname"}, "逐筆紀錄（" + evs.length + "）")),
    h("div", {}, evs.slice().reverse().map(function (e) {
      return h("div", {class: "small lr"}, h("span", {class: "meta"}, e.t), h("span", {}, e.code + " " + e.name),
        e.type === "sig" ? h("span", {}, e.side === "short" ? "空 " : "多 ", h("b", {class: e.side === "short" ? "down" : "up"}, e.sig), " @" + e.z + (e.vwap ? "（均價 " + e.vwap + "）" : "") + (e.skip ? "・開盤不符，僅參考" : "")) :
        e.type === "big" ? h("span", {}, "成交 " + fmt1(e.val / 1e8) + " 億 ", h("b", {class: /均衡/.test(e.lean || "") ? "" : /偏買|外盤/.test(e.lean || "") ? "up" : /偏賣|內盤/.test(e.lean || "") ? "down" : ""}, e.lean))
          : h("span", {}, (e.side === "bid" ? "委買 " : "委賣 ") + fi(e.size) + " 張 @" + e.price, h("span", {class: "meta"}, "（" + fmt1(e.val / 1e8) + " 億）")),
        h("span", {class: cls(e.pct) + " small"}, fp(e.pct)));
    }))));
  c.appendChild(h("p", {class: "note"}, "門檻依各檔近5日均成交值調整（大額成交：60 秒內約均值 5%；大掛單：單一價位約均值 3%）。外盤／內盤是用成交價對委買賣價粗估（約 15 秒取樣一次），看不到是誰下單。盤中約每 30 分鐘、收盤後更新。"));
  box.appendChild(c);
}

// 全市場大單打入（盤中選股提示）：訊號價、收盤後到收盤的結果
function ovFlow(box, kind) {
  var isPick = kind === "pick";
  var F = LIVE.events.filter(function (e) { return e.type === (isPick ? "pick" : "flow"); });
  if (!F.length) return;
  var c = ovCard(isPick ? "📈 盤中選股訊號（全市場）" : "💥 大單打入（全市場）", md(LIVE.date) + "・" + F.length + " 則");
  var done = F.filter(function (e) { return e.ret != null; });
  if (done.length) {
    ["long", "short"].forEach(function (k) {
      var r = done.filter(function (e) { return e.side === k; });
      if (!r.length) return;
      var avg = r.reduce(function (a, e) { return a + e.ret; }, 0) / r.length, win = r.filter(function (e) { return e.ret > 0; }).length;
      c.appendChild(h("p", {}, (k === "long" ? "多方 " : "空方 ") + r.length + " 則：到收盤平均 ", h("b", {class: cls(avg)}, fp(avg)),
        "，勝率 " + Math.round(win / r.length * 100) + "%"));
    });
  }
  F.slice().reverse().forEach(function (e) {
    c.appendChild(h("div", {class: "small lr", onclick: BY_CODE[e.code] ? function () { openDetail(e.code); } : null},
      h("span", {class: "meta"}, e.t), h("span", {}, h("b", {class: e.side === "short" ? "down" : "up"}, e.side === "short" ? "空 " : "多 "), e.code + " " + e.name),
      h("span", {}, "@" + e.z + " ", h("span", {class: cls(e.pct)}, fp(e.pct)), h("span", {class: "meta"}, isPick ? " 量 " + fmt1(e.pace) + " 倍" : " " + fmt1(e.val / 1e8) + " 億")),
      e.ret != null ? h("span", {class: cls(e.ret)}, "收盤 " + fp(e.ret)) : null));
  });
  if (isPick) c.appendChild(h("p", {class: "note"}, "09:30～12:30 全市場收錄股約每分鐘掃一次：漲 3%～8%、貼近當日最高（0.5% 內）、在開盤價之上，且成交值進度 ≥ 近5日均量 × 已過時間 × 1.5 倍＝強；跌幅對稱、貼近最低、可當沖＝弱。每檔每天只報一次。尚未回測，收盤後的「到收盤報酬」已扣約 0.35% 成本，累積後再評估。"));
  else c.appendChild(h("p", {class: "note"}, "全市場收錄股約每分鐘掃一次：一分鐘內成交值 ≥ 近5日均成交值 5%（3000 萬～5 億），外盤成交、漲 1%～7.5%、在開盤價之上＝多；內盤、跌 1%～7.5%、在開盤價之下＝空。09:05～13:00，同一檔 30 分鐘內只報一次。尚未回測，收盤後的「到收盤報酬」已扣約 0.35% 成本，累積後再評估要不要用。"));
  box.appendChild(c);
}

// 盤後排行：成交值／漲幅／跌幅前 5（橫條）
function ovRank(box, O) {
  var R = O.rank;
  if (!R || !R.val || !R.val.length) return;
  var tab = state.ovRank || "val", c = ovCard("盤後排行", "資料到 " + md(R.date));
  var seg = h("div", {class: "seg"});
  [["val", "成交值"], ["up", "漲幅"], ["dn", "跌幅"]].forEach(function (t) {
    seg.appendChild(chip(t[1], tab === t[0], function () { state.ovRank = t[0]; render(); }));
  });
  c.appendChild(seg);
  var rows = R[tab] || [], mx = Math.max.apply(null, rows.map(function (r) { return tab === "val" ? r[4] : Math.abs(r[3]); })) || 1;
  rows.forEach(function (r, i) {
    var v = tab === "val" ? r[4] : Math.abs(r[3]);
    c.appendChild(h("div", {class: "hb", onclick: BY_CODE[r[0]] ? function () { openDetail(r[0]); } : null},
      h("span", {class: "nm"}, h("span", {class: "meta"}, (i + 1) + " "), h("b", {}, r[1]), h("span", {class: "meta small"}, " " + r[0])),
      h("span", {class: "tr"}, h("i", {class: tab === "val" ? "" : cls(r[3]), style: "width:" + Math.max(4, v / mx * 100) + "%"})),
      h("span", {class: "small"}, tab === "val" ? fmt1(r[4]) + " 億 " : "", h("b", {class: cls(r[3])}, fp(r[3])))));
  });
  if (tab !== "val") c.appendChild(h("p", {class: "note"}, "只列成交值 3000 萬以上的普通股。"));
  box.appendChild(c);
}

// 漲停前 10 檔（依成交值）：量能、連板、法人；昨天名單今天表現；近 20 日隔日統計
function ovLimitUp(box, O) {
  var L = O.lu;
  if (!L) return;
  var tab = state.ovLu || "top", showAll = !!state.ovLuAll, rows = showAll && L.all ? L.all : L.top;
  var c = ovCard(showAll ? "今日漲停全部 " + L.total + " 檔（依成交值）" : "漲停前 10 檔（依成交值）", "資料到 " + md(L.date));
  c.id = "lu-card";
  var sub = h("span", {class: "meta", style: "cursor:pointer;text-decoration:underline",
    onclick: function () { state.ovLuAll = !state.ovLuAll; state.ovLu = "top"; render(); }},
    "今日漲停 " + L.total + " 檔" + (showAll ? "（收合）" : "（點開看全部）"));
  c.firstChild.appendChild(sub);
  var seg = h("div", {class: "seg"});
  [["top", "今日漲停"], ["prev", "昨日漲停今天"]].forEach(function (t) {
    seg.appendChild(chip(t[1], tab === t[0], function () { state.ovLu = t[0]; render(); })); });
  c.appendChild(seg);
  var zh = function (v) { return v == null ? "—" : (v > 0 ? "+" : "") + fi(v); };
  if (tab === "top") {
    var t = h("table", {class: "tbl picks"}, h("tr", {}, h("th", {}, "股票"), h("th", {}, "成交"), h("th", {}, "量比"), h("th", {}, "外資"), h("th", {}, "投信")));
    rows.forEach(function (r) {
      t.appendChild(h("tr", {onclick: BY_CODE[r.c] ? function () { openDetail(r.c); } : null},
        h("td", {}, h("b", {}, r.c), " " + r.n, h("div", {class: "tag"}, (r.streak > 1 ? "連" + r.streak + "板" : "首板") + (r.open ? "・開盤即漲停" : ""))),
        h("td", {}, fmt1(r.val) + "億"), h("td", {}, r.ratio == null ? "—" : f2(r.ratio)),
        h("td", {class: cls(r.f || 0)}, zh(r.f)), h("td", {class: cls(r.t || 0)}, zh(r.t))));
    });
    c.appendChild(h("div", {class: "wrap"}, t));
    c.appendChild(h("p", {class: "note"}, "外資、投信為當日買賣超（張）；「—」＝當天法人資料未取得。"));
  } else if (L.prev) {
    var t2 = h("table", {class: "tbl picks"}, h("tr", {}, h("th", {}, "股票"), h("th", {}, "開盤"), h("th", {}, "開→收"), h("th", {}, "收盤")));
    L.prev.rows.forEach(function (r) {
      t2.appendChild(h("tr", {onclick: BY_CODE[r.c] ? function () { openDetail(r.c); } : null},
        h("td", {}, h("b", {}, r.c), " " + r.n), h("td", {class: cls(r.gap)}, fp(r.gap)), h("td", {class: cls(r.oc)}, fp(r.oc)), h("td", {class: cls(r.chg)}, fp(r.chg))));
    });
    c.appendChild(h("p", {class: "small"}, md(L.prev.from) + " 漲停前 10 檔，在 " + md(L.prev.d) + " 的表現："));
    c.appendChild(h("div", {class: "wrap"}, t2));
  }
  var S = L.stats;
  if (S && S.n) c.appendChild(h("p", {class: "small"}, "近 " + S.days + " 日統計（" + S.n + " 檔次）：隔天平均開盤 ", h("b", {class: cls(S.gap)}, fp(S.gap)),
    "，開盤到收盤 ", h("b", {class: cls(S.oc)}, fp(S.oc)), "（上漲機率 " + S.ocWin + "%），盤中最高比開盤多 " + fp(S.hi) + "，再漲停 " + S.again + "%。",
    h("br", {}), h("span", {class: "meta"}, "多半在開盤跳空就反映，盤中常拉回：漲停股隔天不追高，候選的開盤濾網也是這個原因。")));
  box.appendChild(c);
}

// 正負長條圖（期貨未平倉）
function pnBars(pts) {
  var ns = "http://www.w3.org/2000/svg", W = 340, H = 110, top = 6, bot = 18, n = pts.length;
  var svg = document.createElementNS(ns, "svg"); svg.setAttribute("viewBox", "0 0 " + W + " " + H); svg.setAttribute("class", "oib");
  var mx = Math.max.apply(null, pts.map(function (p) { return Math.abs(p.v); })) || 1;
  var allNeg = pts.every(function (p) { return p.v <= 0; }), allPos = pts.every(function (p) { return p.v >= 0; });
  var zy = allNeg ? top : allPos ? H - bot : top + (H - top - bot) / 2, sc = (allNeg || allPos ? H - top - bot : (H - top - bot) / 2) / mx;
  var bw = (W - 8) / n, mk = function (t, a) { var e = document.createElementNS(ns, t); for (var k in a) e.setAttribute(k, a[k]); svg.appendChild(e); return e; };
  pts.forEach(function (p, i) {
    var hh = Math.max(1, Math.abs(p.v) * sc), x = 4 + i * bw + bw * 0.15;
    mk("rect", {x: x.toFixed(1), y: (p.v >= 0 ? zy - hh : zy).toFixed(1), width: (bw * 0.7).toFixed(1), height: hh.toFixed(1), class: p.v >= 0 ? "u" : "d"});
    if (i === 0 || i === n - 1 || i === Math.floor(n / 2)) { var t = mk("text", {x: (x + bw * 0.35).toFixed(1), y: H - 4, class: "ax", "text-anchor": i === 0 ? "start" : i === n - 1 ? "end" : "middle"}); t.textContent = p.x; }
  });
  mk("line", {x1: 0, x2: W, y1: zy, y2: zy, class: "z"});
  return svg;
}

// 期貨籌碼：台指期三大法人未平倉＋選擇權 Put/Call 比
function ovFutOI(box, O) {
  var oi = (O.oi || []).filter(function (r) { return r[1][0] != null; });
  if (!oi.length) return;
  var L = oi[oi.length - 1], P = oi.length > 1 ? oi[oi.length - 2] : null, v = L[1];
  var c = ovCard("期貨籌碼", "台指期，資料到 " + md(L[0]));
  var chgF = P ? v[0] - P[1][0] : null;
  c.appendChild(h("div", {class: "chd"}, h("b", {}, "外資台指期未平倉（淨口數）"),
    h("div", {class: "chv " + cls(v[0])}, (v[0] >= 0 ? "淨多 " : "淨空 ") + fi(Math.abs(v[0])) + " 口",
      chgF != null ? h("span", {class: "small " + cls(chgF)}, "　較前日 " + (chgF >= 0 ? "+" : "") + fi(chgF)) : null)));
  c.appendChild(pnBars(oi.slice(-20).map(function (r) { return {x: md(r[0]), v: r[1][0]}; })));
  c.appendChild(h("div", {class: "chips"}, [["外資當日", v[1]], ["投信未平倉", v[2]], ["自營未平倉", v[4]]].map(function (x) {
    return h("span", {class: "chip"}, x[0] + " ", h("b", {class: cls(x[1])}, (x[1] > 0 ? "+" : "") + fi(x[1]) + " 口")); })));
  var pc = (O.pcr || []).filter(function (r) { return r[1][1] != null; });
  if (pc.length) {
    var pl = pc[pc.length - 1][1], pv = pc.length > 1 ? pc[pc.length - 2][1][1] : null;
    var g = h("div", {class: "tiles"});
    g.appendChild(h("div", {class: "tile"}, h("div", {class: "meta"}, "P/C 比（未平倉）"), h("div", {class: "tv " + (pl[1] >= 100 ? "up" : "down")}, f2(pl[1]) + "%"),
      h("div", {class: "small meta"}, pv != null ? "前日 " + f2(pv) + "%" : ""), pc.length > 2 ? spark(pc.slice(-20).map(function (r) { return r[1][1]; }), 140, 30) : null));
    g.appendChild(h("div", {class: "tile"}, h("div", {class: "meta"}, "P/C 比（成交量）"), h("div", {class: "tv"}, f2(pl[0]) + "%"),
      h("div", {class: "small meta"}, "資料到 " + md(pc[pc.length - 1][0]))));
    c.appendChild(g);
  }
  c.appendChild(h("p", {class: "note"}, "紅＝淨多單、綠＝淨空單（近 20 日）。外資淨空單變多通常代表看壞後市或避險增加。P/C 未平倉比一般解讀：高於 100% 偏多、低於 100% 偏空，只是參考。"));
  box.appendChild(c);
}

// 除權息提醒：之後幾個交易日；今日候選／追蹤中的股票標 ★ 排前面
function ovExr(box, O) {
  var ex = O.exr || [];
  if (!ex.length) return;
  var star = function (code) { return !!(PICK_BY_CODE[code] || SHORT_BY_CODE[code] || isWatched(code)); };
  var byD = {}, ds = [];
  ex.forEach(function (x) { if (!byD[x.d]) { byD[x.d] = []; ds.push(x.d); } byD[x.d].push(x); });
  var c = ovCard("除權息提醒", "最近 " + Math.min(3, ds.length) + " 個除權息日");
  var item = function (x) {
    var t = (x.k || "息") + (x.cash ? " " + (+x.cash.toFixed(2)) + " 元" : "") + (x.stk ? " 配股" : "") + (x.y ? "（" + x.y.toFixed(1) + "%）" : "");
    return h("span", {class: "exi" + (star(x.code) ? " star" : ""), onclick: BY_CODE[x.code] ? function () { openDetail(x.code); } : null},
      star(x.code) ? "★ " : "💰 ", h("b", {}, x.name), " " + t);
  };
  ds.slice(0, 3).forEach(function (d) {
    var a = byD[d].slice().sort(function (p, q) { return (star(q.code) - star(p.code)) || (q.val - p.val); });
    c.appendChild(h("div", {class: "exd"}, md(d) + "（" + "日一二三四五六"[new Date(d + "T00:00:00").getDay()] + "）・" + a.length + " 檔"));
    c.appendChild(h("div", {class: "exr"}, a.slice(0, 10).map(item)));
    if (a.length > 10) c.appendChild(h("details", {class: "grp"}, h("summary", {}, h("span", {class: "gname"}, "其他 " + (a.length - 10) + " 檔")),
      h("div", {class: "exr", style: "padding:8px"}, a.slice(10).map(item))));
  });
  c.appendChild(h("p", {class: "note"}, "★＝今日候選或你追蹤的股票。除權息當天的開盤參考價會先扣掉股利，漲跌幅、停損停利要用新的參考價算。括號是現金殖利率。"));
  box.appendChild(c);
}

// 一句話看懂：把指標轉成圖示標籤＋一句話（總覽候選、個股頁共用）
function exrOf(code) {
  var ex = (MARKET.ov && MARKET.ov.exr) || [];
  for (var i = 0; i < ex.length; i++) if (ex[i].code === code) return ex[i];
  return null;
}
function briefOf(m) {
  var t = [], add = function (ic, txt, c) { t.push({ic: ic, t: txt, c: c || ""}); };
  if (!m) return t;
  if (m.inDisp) add("⛔", "處置中", "warn"); else if (m.riskDisp) add("⚠️", "再注意就處置", "warn"); else if (m.noticeToday) add("⚠️", "今日注意股", "warn");
  var x = exrOf(m.code);
  if (x) add("💰", md(x.d) + " 除" + (x.k || "息") + (x.cash ? " " + (+x.cash.toFixed(2)) + " 元" : ""), "warn");
  if (m.volRatio != null && m.volRatio >= 2) add("🔊", "爆量 " + m.volRatio.toFixed(1) + " 倍", "up");
  else if (m.volRatio != null && m.volRatio < 0.7) add("🔈", "量縮 " + m.volRatio.toFixed(2) + " 倍", "");
  if (m.limitUp) add("🚀", "漲停", "up");
  else if (m.boxBreak) add("🚀", "突破平台整理（" + m.boxWidth.toFixed(0) + "%）", "up");
  else if (m.breakout20) add("🚀", "突破 20 日高", "up");
  if (m.breakdown20) add("🕳️", "跌破 20 日低", "down");
  if (m.bull) add("📈", "均線多頭排列", "up"); else if (m.bear) add("📉", "均線空頭排列", "down");
  else if (m.aboveMa20 === true) add("📈", "站上月線", "up"); else if (m.aboveMa20 === false) add("📉", "在月線下", "down");
  if (m.fDays) add("🏦", "外資連" + (m.fDays > 0 ? "買 " : "賣 ") + Math.abs(m.fDays) + " 天", m.fDays > 0 ? "up" : "down");
  if (m.iDays) add("🏦", "投信連" + (m.iDays > 0 ? "買 " : "賣 ") + Math.abs(m.iDays) + " 天", m.iDays > 0 ? "up" : "down");
  if (m.rsi14 != null && m.rsi14 >= 80) add("🔥", "RSI " + Math.round(m.rsi14) + " 過熱", "warn");
  else if (m.rsi14 != null && m.rsi14 <= 20) add("🧊", "RSI " + Math.round(m.rsi14) + " 超賣", "");
  if (m.kdGold) add("✨", "KD 黃金交叉", "up"); else if (m.kdDead) add("💀", "KD 死亡交叉", "down");
  if (m.bigChg != null && Math.abs(m.bigChg) >= 0.3) add("🐳", "大戶" + (m.bigChg > 0 ? "加碼 +" : "減碼 ") + fmt1(m.bigChg) + "%", m.bigChg > 0 ? "up" : "down");
  if (m.bias20 != null && m.bias20 >= 15) add("📏", "離月線 +" + m.bias20.toFixed(0) + "% 偏高", "warn");
  return t;
}
function briefLine(m, tags) {
  var w = [];
  if (m.chg != null) w.push((m.chg >= 0 ? "收漲 " : "收跌 ") + Math.abs(m.chg).toFixed(1) + "%");
  tags.filter(function (x) { return x.ic !== "💰" && x.ic !== "⛔" && x.ic !== "⚠️"; }).slice(0, 3).forEach(function (x) { w.push(x.t); });
  var warn = tags.filter(function (x) { return x.c === "warn"; }).map(function (x) { return x.t; });
  return w.join("、") + "。" + (warn.length ? "留意：" + warn.join("、") + "。" : "");
}
function briefTags(tags) { return h("div", {class: "chips"}, tags.map(function (x) { return h("span", {class: "ic " + x.c}, x.ic + " " + x.t); })); }

function renderOverview() {
  var box = h("section", {class: "ovp"}), O = MARKET.ov;
  if (!O) { box.appendChild(h("p", {class: "note"}, "盤後總覽資料還沒產生。")); return box; }
  ovMarket(box, O);
  ovLive(box);
  ovRank(box, O);
  ovLimitUp(box, O);
  ovMoney(box, O);
  ovFutOI(box, O);
  ovExr(box, O);
  ovSectors(box, O);
  ovTdcc(box, O);
  ovPicks(box);
  box.appendChild(h("p", {class: "note"}, "為規則式整理，非投資建議。"));
  return box;
}

// ---------- 大盤預估（美股隔夜＋斐波那契＋波浪） ----------
function olPct(x) { return x == null ? "—" : (x > 0 ? "+" : "") + Number(x).toFixed(2) + "%"; }
function olCls(x) { return x == null ? "" : x > 0 ? "up" : x < 0 ? "down" : ""; }
function renderOutlook() {
  var box = h("section", {class: "ovp"}), O = MARKET.outlook;
  box.appendChild(h("h2", {class: "ptitle"}, "大盤預估"));
  if (!O) { box.appendChild(h("p", {class: "note"}, "大盤預估資料還沒產生（等下一次 screen/extra 執行後出現）。")); return box; }
  var b = O.bias || {};
  var c1 = ovCard("綜合偏向：" + (b.label || "—") + "（" + (b.score > 0 ? "+" : "") + b.score + "）",
    "加權收 " + fmt1(O.taiex.close) + "（" + olPct(O.taiex.chg) + "）");
  var bar = h("div", {class: "biasbar"});
  var pct = Math.max(0, Math.min(100, (b.score + 100) / 2));
  bar.appendChild(h("i", {style: "left:" + pct + "%"}));
  c1.appendChild(bar);
  c1.appendChild(h("div", {class: "biaslab"}, h("span", {}, "偏空"), h("span", {}, "中性"), h("span", {}, "偏多")));
  c1.appendChild(h("div", {class: "notes2"}, (b.notes || []).map(function (n) { return h("div", {class: "note"}, "・" + n); })));
  box.appendChild(c1);
  box.appendChild(futCard());
  // 美股隔夜
  var usDate = ""; Object.keys(O.us || {}).forEach(function (k) { if (O.us[k].date > usDate) usDate = O.us[k].date; });
  var c2 = ovCard("美股隔夜", "Yahoo Finance 日收盤" + (usDate ? "・美東 " + usDate + " 收盤（台灣時間隔日凌晨）" : ""));
  var t = h("table", {class: "irk"}, h("tr", {}, h("th", {}, "指數"), h("th", {}, "收盤"), h("th", {}, "隔夜"), h("th", {}, "5日")));
  [["^SOX", "費半"], ["^NDQ", "Nasdaq"], ["^SPX", "S&P 500"], ["TSM.US", "台積電ADR"], ["^VIX", "VIX"]].forEach(function (s) {
    var u = (O.us || {})[s[0]];
    if (!u) return;
    t.appendChild(h("tr", {}, h("td", {}, s[1]), h("td", {}, fmt1(u.close)),
      h("td", {class: s[0] === "^VIX" ? olCls(-u.chg) : olCls(u.chg)}, olPct(u.chg)),
      h("td", {class: s[0] === "^VIX" ? olCls(-u.chg5) : olCls(u.chg5)}, olPct(u.chg5))));
  });
  c2.appendChild(h("div", {class: "wrap"}, t));
  if (O.night_chg != null) c2.appendChild(h("p", {class: "note"}, "台指夜盤 " + olPct(O.night_chg) + "（夜盤收盤後更新）"));
  c2.appendChild(h("p", {class: "note"}, "近兩年統計：費半單日跌逾 2% 時，台股隔日平均 −1.55%、81% 收跌；S&P 跌逾 2% 時平均 −2.82%。"));
  box.appendChild(c2);
  // 選擇權策略建議
  var op = O.options;
  if (op) {
    var c5 = ovCard("選擇權策略建議", "依綜合偏向＋波浪＋斐波那契共振；TXO 台指選擇權");
    (op.context || []).forEach(function (s) { c5.appendChild(h("p", {class: "note"}, "・" + s)); });
    (op.plans || []).forEach(function (p) {
      c5.appendChild(h("h4", {}, p.name));
      var lc = h("div", {class: "chips"});
      (p.legs || []).forEach(function (l) {
        lc.appendChild(h("span", {class: "chip"}, (l.side === "buy" ? "買 " : "賣 ") + Math.round(l.strike) + (l.cp === "P" ? " Put" : " Call") + (l.premium != null ? "（" + l.premium + "點）" : "")));
      });
      c5.appendChild(lc);
      c5.appendChild(h("canvas", {class: "chart", "data-payoff": JSON.stringify({legs: p.legs || []})}));
      var st = h("div", {class: "chips"});
      if (p.payoff) {
        st.appendChild(h("span", {class: "chip"}, "最大獲利 " + p.payoff.max_profit + " 點"));
        st.appendChild(h("span", {class: "chip"}, "最大損失 " + Math.abs(p.payoff.max_loss) + " 點"));
        if (p.payoff.breakeven) st.appendChild(h("span", {class: "chip"}, "損益兩平 " + fmt1(p.payoff.breakeven)));
        st.appendChild(h("span", {class: "chip"}, "淨權利金 " + p.payoff.net_premium + " 點"));
      } else {
        var ks = (p.legs || []).map(function (l) { return l.strike; });
        var buyLeg = (p.legs || []).filter(function (l) { return l.side === "buy"; })[0];
        if (ks.length >= 2) st.appendChild(h("span", {class: "chip"}, "最大獲利：價差寬 " + Math.round(Math.max.apply(null, ks) - Math.min.apply(null, ks)) + " 點（扣權利金）"));
        st.appendChild(h("span", {class: "chip"}, "最大損失：" + p.max_loss));
        if (buyLeg) st.appendChild(h("span", {class: "chip"}, "損益兩平≈" + fmt1(buyLeg.strike) + "（未計權利金）"));
        st.appendChild(h("span", {class: "chip"}, "損益圖未計權利金"));
      }
      c5.appendChild(st);
      c5.appendChild(h("p", {class: "note"}, p.why));
      (p.profit || []).forEach(function (s) { c5.appendChild(h("p", {class: "note"}, "・" + s)); });
      c5.appendChild(h("p", {class: "note"}, h("b", {}, "失效點："), p.invalid));
    });
    c5.appendChild(h("p", {class: "note"}, op.note || ""));
    box.appendChild(c5);
  }
  // 波浪預測（獨立卡：圖＋浪表＋下一浪目標＋多尺度一致性）
  var c3 = ovCard("波浪預測", "加權指數日收盤；自動判讀僅供參考");
  var cv = h("div", {class: "tvchart"});
  c3.appendChild(cv);
  c3.appendChild(h("p", {class: "note"}, O.state || ""));
  var imp = O.wave && O.wave.impulse;
  if (imp) {
    var wt = h("table", {class: "irk"}, h("tr", {}, h("th", {}, "浪"), h("th", {}, "日期"), h("th", {}, "點位")));
    imp.points.forEach(function (p) { wt.appendChild(h("tr", {}, h("td", {}, p.label === "0" ? "起點" : "第" + p.label + "浪"), h("td", {}, p.date), h("td", {}, fmt1(p.price)))); });
    var corr = O.wave.correction;
    if (corr) {
      wt.appendChild(h("tr", {}, h("td", {}, "A"), h("td", {}, corr.a_end.date), h("td", {}, fmt1(corr.a_end.price))));
      if (corr.b_end) wt.appendChild(h("tr", {}, h("td", {}, "B（回檔 " + Math.round(corr.b_end.retr * 100) + "%）"), h("td", {}, corr.b_end.date), h("td", {}, fmt1(corr.b_end.price))));
      if (corr.c_end) wt.appendChild(h("tr", {}, h("td", {}, "C"), h("td", {}, corr.c_end.date), h("td", {}, fmt1(corr.c_end.price))));
    }
    c3.appendChild(h("div", {class: "wrap"}, wt));
    var num = function (t, c) { return h("b", {style: "color:" + c}, t); };
    var scoreCls = imp.score >= 0.7 ? "#2b8a3e" : imp.score >= 0.5 ? "#f08c00" : "#e03131";
    c3.appendChild(h("p", {class: "note"}, "比率：第2浪回檔 ", num(Math.round(imp.ratios.w2_retr * 100) + "%", "#1c7ed6"),
      "、第3浪＝第1浪×", num(imp.ratios.w3_w1, "#9775fa"), "、第4浪回檔 ", num(Math.round(imp.ratios.w4_retr * 100) + "%", "#20bfa5"),
      "、第5浪＝第1浪×", num(imp.ratios.w5_w1, "#f08c00"), "（貼合度 ", num(imp.score, scoreCls), "）"));
  }
  var wf = O.wave_forecast;
  if (wf && wf.backtest) {
    c3.appendChild(h("p", {class: "note"}, "歷史回測：C 波目標命中率 " + (wf.backtest.hit == null ? "樣本不足" : wf.backtest.hit + "%（n=" + wf.backtest.n + "）") + "；圖中河流＝MA20/60/120 趨勢帶"));
  }
  if (wf) {
    c3.appendChild(h("h4", {}, "下一浪預測（多尺度 " + (wf.agree || "") + "）"));
    (wf.lines || []).forEach(function (s) { c3.appendChild(h("p", {class: "note"}, "・" + s)); });
    if ((wf.targets || []).length) {
      var tt = h("table", {class: "irk"}, h("tr", {}, h("th", {}, "波浪目標"), h("th", {}, "價位"), h("th", {}, "距現價")));
      wf.targets.forEach(function (t) {
        tt.appendChild(h("tr", {}, h("td", {}, t.label), h("td", {}, fmt1(t.price)),
          h("td", {class: olCls(t.price - O.taiex.close)}, olPct((t.price / O.taiex.close - 1) * 100))));
      });
      c3.appendChild(h("div", {class: "wrap"}, tt));
    }
    if ((wf.scales || []).length) {
      c3.appendChild(h("p", {class: "note"}, "各尺度：" + wf.scales.map(function (s) {
        return s.found ? Math.round(s.pct * 100) + "% " + (s.up ? "上升" : "下降") + "・" + s.state : Math.round(s.pct * 100) + "% 無合格五波";
      }).join("；")));
    }
  }
  box.appendChild(c3);
  // 斐波那契數列（獨立卡：共振區階梯圖＋回測可信度）
  var ff = O.fib_forecast;
  var c4 = ovCard("斐波那契數列", "三錨點回檔共振區：重疊處支撐壓力較強");
  var fibCv = h("div", {class: "tvchart", id: "fibcv"});
  c4.appendChild(fibCv);

  if (ff && (ff.zones || []).length) {
    var supZ = ff.zones.filter(function (z) { return z.mid < O.taiex.close; }).pop();
    var resZ = ff.zones.filter(function (z) { return z.mid > O.taiex.close; })[0];
    var chips = h("div", {class: "chips", style: "flex-wrap:nowrap;white-space:nowrap;font-size:12px"});
    if (resZ) chips.appendChild(h("span", {class: "chip"}, "壓力 " + fmt1(resZ.mid) + "（" + olPct(resZ.dist) + "）"));
    if (supZ) chips.appendChild(h("span", {class: "chip"}, "支撐 " + fmt1(supZ.mid) + "（" + olPct(supZ.dist) + "）" + (supZ.strong ? " ★強共振" : "")));
    c4.appendChild(chips);
    (ff.ladder || []).forEach(function (s) { c4.appendChild(h("p", {class: "note"}, "・" + s)); });
  }
  if (ff && (ff.backtest || []).length) {
    c4.appendChild(h("p", {class: "note"}, "歷史回測（" + (O.backtest_days || "") + "）：回檔位支撐反彈率 " + ff.backtest.map(function (b) {
      return (b.ratio * 100).toFixed(1) + "%：" + (b.bounce == null ? "樣本不足" : b.bounce + "%（n=" + b.n + "）");
    }).join("、")));
  }
  box.appendChild(c4);
  // 順序：美股隔夜 → 斐波 → 波浪 → 選擇權
  box.appendChild(c4);
  box.appendChild(c3);
  if (typeof c5 !== "undefined" && c5) box.appendChild(c5);
  box.appendChild(h("p", {class: "note"}, "波浪為程式自動數浪（多尺度 zigzag＋規則檢查），可能與人工判讀不同；斐波那契與波浪是機率工具不是預言，請搭配停損紀律。"));
  requestAnimationFrame(function () { drawOutlookTV(cv, O); drawFibTV(fibCv, O); drawPayoffs(O); });
  return box;
}

function tvOpts(hgt) {
  return { height: hgt || 280, layout: { background: { color: "transparent" }, textColor: "#6b7280", fontSize: 11 },
    grid: { vertLines: { color: "rgba(128,128,128,0.10)" }, horzLines: { color: "rgba(128,128,128,0.10)" } },
    rightPriceScale: { borderColor: "rgba(128,128,128,0.25)" }, timeScale: { borderColor: "rgba(128,128,128,0.25)", timeVisible: true },
    crosshair: { mode: 0 }, handleScroll: { vertTouchDrag: false } };
}
function maOf(arr, n) { var out = []; for (var i = 0; i < arr.length; i++) { if (i < n - 1) continue; var s = 0; for (var j = i - n + 1; j <= i; j++) s += arr[j]; out.push(s / n); } return out; }


function zigzagIdx(closes, pct) {
  var piv = [], hi = 0, lo = 0, dir = 0;
  for (var i = 1; i < closes.length; i++) {
    if (closes[i] > closes[hi]) hi = i;
    if (closes[i] < closes[lo]) lo = i;
    if (dir <= 0 && closes[i] >= closes[lo] * (1 + pct)) { piv.push(lo); dir = 1; hi = i; }
    else if (dir >= 0 && closes[i] <= closes[hi] * (1 - pct)) { piv.push(hi); dir = -1; lo = i; }
  }
  piv.push(dir >= 0 ? hi : lo);
  return piv.filter(function (v, i, a) { return i === 0 || v !== a[i - 1]; });
}
function fitLine(pts) {
  var n = pts.length; if (n < 2) return null;
  var sx = 0, sy = 0, sxx = 0, sxy = 0;
  pts.forEach(function (p) { sx += p[0]; sy += p[1]; sxx += p[0] * p[0]; sxy += p[0] * p[1]; });
  var d = n * sxx - sx * sx; if (!d) return null;
  var m = (n * sxy - sx * sy) / d, b = (sy - m * sx) / n;
  return {m: m, b: b};
}
function autoTrend(closes) {
  var piv = zigzagIdx(closes, 0.04);
  var highs = [], lows = [];
  piv.forEach(function (idx, k) {
    var isHigh = (k === 0) ? closes[piv[1]] < closes[idx] : closes[idx] > closes[piv[k - 1]];
    (isHigh ? highs : lows).push([idx, closes[idx]]);
  });
  var up = fitLine(highs.slice(-3)), dn = fitLine(lows.slice(-3));
  var res = {up: up, dn: dn, highs: highs, lows: lows, triangle: null};
  if (up && dn && up.m < 0 && dn.m > 0) {
    var apexX = (dn.b - up.b) / (up.m - dn.m);
    var last = closes.length - 1;
    if (apexX > last) {
      var height = Math.abs((up.m * highs[highs.length - 1][0] + up.b) - (dn.m * lows[lows.length - 1][0] + dn.b));
      res.triangle = {apexIn: Math.round(apexX - last), height: Math.round(height), upTarget: Math.round(closes[last] + height), dnTarget: Math.round(closes[last] - height)};
    }
  }
  return res;
}
function bollinger(closes, n, k) {
  var mid = [], up = [], dn = [];
  for (var i = 0; i < closes.length; i++) {
    if (i < n - 1) { mid.push(null); up.push(null); dn.push(null); continue; }
    var s2 = 0, j;
    for (j = i - n + 1; j <= i; j++) s2 += closes[j];
    var mean = s2 / n, v = 0;
    for (j = i - n + 1; j <= i; j++) v += (closes[j] - mean) * (closes[j] - mean);
    var sd = Math.sqrt(v / n);
    mid.push(mean); up.push(mean + k * sd); dn.push(mean - k * sd);
  }
  return {mid: mid, up: up, dn: dn};
}
function tvDrawing(chart, series, box, key) {   // 趨勢線／BBAND 按鈕（自動畫，不提供手繪）
  var oldBar = box.parentNode.querySelector(".tvdraw-bar-" + key);
  if (oldBar) oldBar.remove();
  var bar = h("div", {class: "chips tvdraw-bar-" + key, style: "margin-top:6px"});
  var autoState = {trend: true, bb: false, series: []};
  var infoLine = h("p", {class: "note", style: "width:100%"});
  var clearAuto = function () { autoState.series.forEach(function (x) { try { chart.removeSeries(x); } catch (e) {} }); autoState.series = []; };
  var trendBtn = h("button", {class: "chip btn on", onclick: function () {
    autoState.trend = !autoState.trend;
    trendBtn.classList.toggle("on", autoState.trend);
    clearAuto();
    if (!autoState.trend) { infoLine.textContent = ""; if (autoState.bb) drawBB(); return; }
    var D = window.__tvData && window.__tvData[key];
    if (!D) return;
    var at = autoTrend(D.closes), last = D.closes.length - 1, ext = Math.min(20, Math.round(last * 0.05));
    var mk = function (fit, color, pts) {
      if (!fit || !pts.length) return;
      var s2 = chart.addLineSeries({ color: color, lineWidth: 3, lineStyle: 0, priceLineVisible: false, lastValueVisible: false });
      var x0 = pts[0][0], data = [];
      for (var i = x0; i <= last; i++) data.push({ time: D.dates[i], value: Math.round((fit.m * i + fit.b) * 10) / 10 });
      var seg = chart.addLineSeries({ color: color, lineWidth: 4, lineStyle: 0, priceLineVisible: false, lastValueVisible: false });
      seg.setData(pts.map(function (p) { return { time: D.dates[p[0]], value: Math.round(p[1] * 10) / 10 }; }).concat([{ time: D.dates[last], value: Math.round((fit.m * last + fit.b) * 10) / 10 }]));
      autoState.series.push(seg);
      s2.setData(data);
      s2.setMarkers(pts.map(function (p) { return { time: D.dates[p[0]], position: color === "#e03131" ? "aboveBar" : "belowBar", color: color, shape: "circle", size: 1 }; }));
      autoState.series.push(s2);
    };
    mk(at.up, "#e03131", at.highs.slice(-4));
    mk(at.dn, "#2b8a3e", at.lows.slice(-4));
    if (at.triangle) {
      var futDates = [], d0 = new Date(D.dates[last] + "T00:00:00");
      while (futDates.length < at.triangle.apexIn) { d0.setDate(d0.getDate() + 1); if (d0.getDay() !== 0 && d0.getDay() !== 6) futDates.push(d0.toISOString().slice(0, 10)); }
      var apexT = futDates[futDates.length - 1], apexV = Math.round((at.up.m * (last + at.triangle.apexIn) + at.up.b) * 10) / 10;
      var extLine = function (fit, pts, color) {
        var s3 = chart.addLineSeries({ color: color, lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false });
        s3.setData([{ time: D.dates[last], value: Math.round((fit.m * last + fit.b) * 10) / 10 }, { time: apexT, value: apexV }]);
        autoState.series.push(s3);
      };
      extLine(at.up, at.highs, "#e03131");
      extLine(at.dn, at.lows, "#2b8a3e");
      var tgt = chart.addLineSeries({ color: "#9775fa", lineWidth: 1, lineStyle: 2, priceLineVisible: true, lastValueVisible: true, title: "突破目標" });
      tgt.setData([{ time: apexT, value: at.triangle.upTarget }]);
      autoState.series.push(tgt);
      var tgt2 = chart.addLineSeries({ color: "#9775fa", lineWidth: 1, lineStyle: 2, priceLineVisible: true, lastValueVisible: true, title: "跌破目標" });
      tgt2.setData([{ time: apexT, value: at.triangle.dnTarget }]);
      autoState.series.push(tgt2);
    }
    var msgs = [];
    if (at.up) msgs.push("上緣壓力線（近3個高點）");
    if (at.dn) msgs.push("下緣支撐線（近3個低點）");
    if (at.triangle) msgs.push("三角收斂：約 " + at.triangle.apexIn + " 個交易日後收斂至尖端；突破上看 " + at.triangle.upTarget.toLocaleString() + "、跌破下看 " + at.triangle.dnTarget.toLocaleString());
    infoLine.textContent = msgs.join("；");
    if (autoState.bb) drawBB();
  }}, "趨勢線");
  var drawBB = function () {
    var D = window.__tvData && window.__tvData[key];
    if (!D) return;
    var bb = bollinger(D.closes, 20, 2);
    [["up", "#f08c00"], ["dn", "#f08c00"], ["mid", "#868e96"]].forEach(function (cfg) {
      var s2 = chart.addLineSeries({ color: cfg[1], lineWidth: 1, lineStyle: cfg[0] === "mid" ? 2 : 0, priceLineVisible: false, lastValueVisible: false });
      var data = [];
      bb[cfg[0]].forEach(function (v, i) { if (v != null) data.push({ time: D.dates[i], value: Math.round(v * 10) / 10 }); });
      s2.setData(data); autoState.series.push(s2);
    });
  };
  var bbBtn = h("button", {class: "chip btn", onclick: function () {
    autoState.bb = !autoState.bb;
    bbBtn.classList.toggle("on", autoState.bb);
    clearAuto();
    if (autoState.trend) trendBtn.onclick();
    else if (autoState.bb) drawBB();
  }}, "BBAND");
  bar.appendChild(trendBtn);
  bar.appendChild(bbBtn);

  bar.appendChild(infoLine);
  box.parentNode.insertBefore(bar, box.nextSibling);
  setTimeout(function () { autoState.trend = false; trendBtn.onclick(); }, 80);
}
function tvKill(key) { if (window.__tvCharts && window.__tvCharts[key]) { try { window.__tvCharts[key].remove(); } catch (e) {} delete window.__tvCharts[key]; } }
function tvKeep(key, chart) { window.__tvCharts = window.__tvCharts || {}; window.__tvCharts[key] = chart; }
function drawOutlookTV(box, O) {
  if (!box) return;
  tvKill("wave");
  if (!window.LightweightCharts) { var cv = document.createElement("canvas"); cv.className = "olchart"; box.appendChild(cv); drawOutlook(cv, O); return; }
  var dates = (O.series && O.series.dates) || [], closes = (O.series && O.series.closes) || [];
  if (!dates.length) return;
  var chart = LightweightCharts.createChart(box, tvOpts(280)); tvKeep("wave", chart);
  var price = chart.addLineSeries({ color: "#2563eb", lineWidth: 2, priceLineVisible: true, lastValueVisible: true });
  price.setData(dates.map(function (d, i) { return { time: d, value: closes[i] }; }));
  [[20, "#4287f5"], [60, "#20bfa5"], [120, "#9775fa"]].forEach(function (mn) {
    var ma = maOf(closes, mn[0]);
    var s2 = chart.addLineSeries({ color: mn[1], lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
    s2.setData(ma.map(function (v, i) { return { time: dates[i + mn[0] - 1], value: Math.round(v * 10) / 10 }; }));
  });
  var markers = [], imp = O.wave && O.wave.impulse, corr = O.wave && O.wave.correction;
  if (imp) {
    var ls = chart.addLineSeries({ color: "#e03131", lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    ls.setData(imp.points.map(function (p) { return { time: p.date, value: p.price }; }));
    imp.points.forEach(function (p) { markers.push({ time: p.date, position: "aboveBar", color: "#1c7ed6", shape: "circle", text: p.label }); });
  }
  if (corr) {
    var pts = [{ time: imp.points[5].date, value: imp.points[5].price }, { time: corr.a_end.date, value: corr.a_end.price }];
    if (corr.b_end) pts.push({ time: corr.b_end.date, value: corr.b_end.price });
    if (corr.c_end) pts.push({ time: corr.c_end.date, value: corr.c_end.price });
    var cs = chart.addLineSeries({ color: "#f08c00", lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    cs.setData(pts);
    markers.push({ time: corr.a_end.date, position: "belowBar", color: "#f08c00", shape: "circle", text: "A" });
    if (corr.b_end) markers.push({ time: corr.b_end.date, position: "aboveBar", color: "#f08c00", shape: "circle", text: "B" });
    if (corr.c_end) markers.push({ time: corr.c_end.date, position: "belowBar", color: "#f08c00", shape: "circle", text: "C" });
  }
  markers.sort(function (a, b) { return a.time < b.time ? -1 : 1; });
  price.setMarkers(markers);
  chart.timeScale().fitContent();
  window.__tvData = window.__tvData || {}; window.__tvData.wave = {dates: dates, closes: closes};
  tvDrawing(chart, price, box, "wave");
}
function drawFibTV(box, O) {
  if (!box) return;
  tvKill("fib");
  if (!window.LightweightCharts) { var cv = document.createElement("canvas"); cv.className = "chart"; box.appendChild(cv); drawFibLadder(cv, O); return; }
  var dates = (O.series && O.series.dates) || [], closes = (O.series && O.series.closes) || [];
  if (!dates.length) return;
  box.innerHTML = "";
  var chart = LightweightCharts.createChart(box, tvOpts(280)); tvKeep("fib", chart);
  var price = chart.addLineSeries({ color: "#2563eb", lineWidth: 2, priceLineVisible: true, lastValueVisible: true });
  price.setData(dates.map(function (d, i) { return { time: d, value: closes[i] }; }));
  var colors = { "0.236": "#e03131", "0.382": "#f08c00", "0.500": "#2b8a3e", "0.618": "#0ca678", "0.786": "#1c7ed6" };
  var cur = O.taiex.close, ff = O.fib_forecast || {}, showAll = !!state.fibAll;
  ((O.fib || {}).retr || []).forEach(function (r) {
    var key = r.ratio.toFixed(3);
    if (!showAll && key !== "0.382" && key !== "0.500") return;
    price.createPriceLine({ price: r.price, color: colors[key] || "#888", lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: key });
  });
  var zones = (ff.zones || []).slice().sort(function (a, b) { return Math.abs(a.mid - cur) - Math.abs(b.mid - cur); });
  var picked = zones;
  if (!showAll) {
    var below = zones.filter(function (z) { return z.mid < cur; })[0];
    var above = zones.filter(function (z) { return z.mid >= cur; })[0];
    picked = [below, above].filter(Boolean);
  }
  picked.forEach(function (z) {
    var sup = z.mid < cur;
    price.createPriceLine({ price: z.mid, color: sup ? "#2b8a3e" : "#e03131", lineWidth: 2, lineStyle: 2, axisLabelVisible: true, title: (sup ? "支撐 " : "壓力 ") + Math.round(z.mid).toLocaleString() + (z.n >= 2 ? "★" : "") });
  });
  chart.timeScale().fitContent();
  window.__tvFib = { chart: chart, price: price };
  try { chart.timeScale().setVisibleRange({ from: dates[Math.max(0, dates.length - 500)], to: dates[dates.length - 1] }); } catch (e) {}
  window.__tvData = window.__tvData || {}; window.__tvData.fib = {dates: dates, closes: closes};
  tvDrawing(chart, price, box, "fib");
}
function drawOutlook(cv, O) {
  var oscActive = (typeof OSC_DEFS !== "undefined" && S.show) ? OSC_DEFS.filter(function (od) { return S.show.osc && S.show.osc[od.key]; }) : [];
  cv.style.height = (340 + oscActive.length * 62) + "px";
  var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  if (!W || !H) return;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
  var g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  var fg = css("--fg", "#222"), mute = css("--mute", "#888"), grid = css("--grid", "#8884"),
      up = css("--up", "#e03131"), down = css("--down", "#2b8a3e"), acc = css("--accent", "#1c7ed6");
  var dates = O.series.dates, closes = O.series.closes, n = closes.length;
  var lo = Math.min.apply(null, closes), hi = Math.max.apply(null, closes);
  ((O.fib || {}).retr || []).forEach(function (r) { if (r.price > lo && r.price < hi) {} });
  var pad = (hi - lo) * 0.05 || 100; lo -= pad; hi += pad;
  var padL = 6, padR = 82, padT = 10, padB = 20;
  var x = function (i) { return padL + i / (n - 1) * (W - padL - padR); };
  var y = function (v) { return padT + (hi - v) / (hi - lo) * (H - padT - padB); };
  g.font = "11px system-ui, sans-serif"; g.textBaseline = "middle";
  // 斐波那契線
  ((O.fib || {}).retr || []).forEach(function (r) {
    if (r.price < lo || r.price > hi) return;
    var yy = Math.round(y(r.price)) + 0.5;
    g.strokeStyle = acc; g.globalAlpha = 0.45; g.setLineDash([4, 3]);
    g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke();
    g.setLineDash([]); g.globalAlpha = 1; g.fillStyle = acc; g.textAlign = "right";
    g.fillText((r.ratio * 100).toFixed(1) + "% " + Math.round(r.price), W - 2, yy);
  });
  // 價格軸（避開斐波那契標籤，避免重疊）
  g.fillStyle = mute;
  var fibYs = ((O.fib || {}).retr || []).filter(function (r) { return r.price >= lo && r.price <= hi; }).map(function (r) { return y(r.price); });
  for (var i = 0; i <= 4; i++) {
    var v = lo + (hi - lo) * i / 4, yy = y(v);
    if (fibYs.some(function (fy) { return Math.abs(fy - yy) < 12; })) continue;
    g.fillText(Math.round(v), W - padR + 4, yy);
  }
  // 河流圖：MA20/60/120 帶狀填色（趨勢河流）
  var ma = function (p) { var out = [], s = 0; for (var i = 0; i < n; i++) { s += closes[i]; if (i >= p) s -= closes[i - p]; out.push(i >= p - 1 ? s / p : null); } return out; };
  var band = function (a, b, color) {
    g.fillStyle = color; g.beginPath(); var started = false;
    for (var i = 0; i < n; i++) { if (a[i] == null || b[i] == null) continue; if (!started) { g.moveTo(x(i), y(a[i])); started = true; } else g.lineTo(x(i), y(a[i])); }
    for (var j = n - 1; j >= 0; j--) { if (a[j] == null || b[j] == null) continue; g.lineTo(x(j), y(b[j])); }
    g.closePath(); g.fill();
  };
  var m20 = ma(20), m60 = ma(60), m120 = ma(120);
  band(m60, m120, "rgba(32,191,165,0.20)");
  band(m20, m60, "rgba(66,135,245,0.22)");
  [["#4287f5", m20], ["#20bfa5", m60], ["#9775fa", m120]].forEach(function (pr) {
    g.strokeStyle = pr[0]; g.lineWidth = 1.2; g.beginPath(); var st = false;
    pr[1].forEach(function (v, i) { if (v == null) return; if (!st) { g.moveTo(x(i), y(v)); st = true; } else g.lineTo(x(i), y(v)); });
    g.stroke();
  });
  // 收盤線
  g.strokeStyle = "#2563eb"; g.lineWidth = 2; g.beginPath();
  closes.forEach(function (c, i) { if (i === 0) g.moveTo(x(i), y(c)); else g.lineTo(x(i), y(c)); });
  g.stroke();
  // 波浪折線（推動紅、修正橘）
  var seg = function (pts, color) {
    if (!pts || pts.length < 2) return;
    g.strokeStyle = color; g.lineWidth = 2.4; g.beginPath(); var st = false;
    pts.forEach(function (p) { var idx = dates.indexOf(p.date); if (idx < 0) return; if (!st) { g.moveTo(x(idx), y(p.price)); st = true; } else g.lineTo(x(idx), y(p.price)); });
    g.stroke();
  };
  var _imp = O.wave && O.wave.impulse, _corr = O.wave && O.wave.correction;
  if (_imp) seg(_imp.points, "#e03131");
  if (_corr) seg([_imp ? _imp.points[5] : null, _corr.a_end, _corr.b_end, _corr.c_end].filter(Boolean), "#f08c00");
  // 波浪標籤
  var imp = O.wave && O.wave.impulse, corr = O.wave && O.wave.correction;
  var marks = [];
  if (imp) imp.points.forEach(function (p) { marks.push([p.date, p.price, p.label]); });
  if (corr) {
    marks.push([corr.a_end.date, corr.a_end.price, "A"]);
    if (corr.b_end) marks.push([corr.b_end.date, corr.b_end.price, "B"]);
    if (corr.c_end) marks.push([corr.c_end.date, corr.c_end.price, "C"]);
  }
  g.textAlign = "center";
  var placedL = [];
  marks.forEach(function (m, mi) {
    var idx = dates.indexOf(m[0]);
    if (idx < 0) return;
    var xx = x(idx), yy = y(m[1]);
    g.fillStyle = up; g.beginPath(); g.arc(xx, yy, 3.5, 0, 7); g.fill();
    g.font = "bold 12px system-ui, sans-serif";
    var tw = g.measureText(m[2]).width + 8;
    xx = Math.min(Math.max(xx, tw / 2 + 2), W - padR - tw / 2 - 2);
    var cands = [[xx, yy - 17], [xx, yy + 17], [xx - 18, yy - 17], [xx + 18, yy + 17], [xx - 18, yy + 17], [xx + 18, yy - 17], [xx, yy - 34], [xx, yy + 34], [xx - 30, yy], [xx + 30, yy], [xx - 30, yy - 30], [xx + 30, yy + 30]];
    var pick = cands[0];
    for (var ci = 0; ci < cands.length; ci++) {
      var cx = Math.min(Math.max(cands[ci][0], tw / 2 + 2), W - padR - tw / 2 - 2), cy = Math.min(Math.max(cands[ci][1], 10), H - padB - 4);
      var hit = placedL.some(function (q) { return Math.abs(q[0] - cx) < (q[2] + tw) / 2 + 3 && Math.abs(q[1] - cy) < 17; });
      pick = [cx, cy];
      if (!hit) break;
    }
    placedL.push([pick[0], pick[1], tw]);
    g.fillStyle = "rgba(255,255,255,0.92)"; g.fillRect(pick[0] - tw / 2, pick[1] - 8, tw, 16);
    g.strokeStyle = "#1c7ed6"; g.lineWidth = 0.8; g.strokeRect(pick[0] - tw / 2, pick[1] - 8, tw, 16);
    g.fillStyle = "#1c7ed6"; g.fillText(m[2], pick[0], pick[1]);
    g.font = "11px system-ui, sans-serif";
  });
  // 日期軸
  g.fillStyle = mute;
  for (var j = 0; j < 4; j++) { var k = Math.round((n - 1) * j / 3); g.fillText((dates[k] || "").slice(2), Math.min(Math.max(x(k), 26), W - padR - 24), H - padB / 2 + 2); }
}
function drawFibLadder(cv, O) {
  if (!cv) return;
  var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = 260;
  if (!W) return;
  cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); cv.style.height = H + "px";
  var g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  var cur = O.taiex.close, ff = O.fib_forecast || {};
  var closes = (O.series && O.series.closes) || [];
  var view = closes.slice(-140), n = view.length;
  var retr = ((O.fib || {}).retr || []);
  var zones = (ff.zones || []);
  var lo = Math.min.apply(null, view.concat(retr.map(function (r) { return r.price; })).concat([cur]));
  var hi = Math.max.apply(null, view.concat(retr.map(function (r) { return r.price; })).concat([cur]));
  var pad = (hi - lo) * 0.04 || 100; lo -= pad; hi += pad;
  var padL = 6, padR = 118, padT = 12, padB = 16;
  var x = function (i) { return padL + i / (n - 1) * (W - padL - padR); };
  var y = function (v) { return padT + (hi - v) / (hi - lo) * (H - padT - padB); };
  g.font = "11px system-ui, sans-serif"; g.textBaseline = "middle";
  // 共振區色帶：壓力紅、支撐綠
  zones.forEach(function (z) {
    var sup = z.mid < cur;
    g.fillStyle = sup ? "rgba(43,138,62,0.13)" : "rgba(224,49,49,0.11)";
    g.fillRect(padL, y(z.hi), W - padL - padR, Math.max(y(z.lo) - y(z.hi), 3));
  });
  // 價格軸
  g.fillStyle = "rgba(128,128,128,0.9)"; g.textAlign = "left";
  var fibYs2 = retr.map(function (r) { return y(r.price); });
  for (var i = 0; i <= 4; i++) { var v = lo + (hi - lo) * i / 4, vy = y(v); if (fibYs2.some(function (fy) { return Math.abs(fy - vy) < 13; })) continue; g.fillText(Math.round(v).toLocaleString(), W - padR + 52, vy); }
  // 走勢線
  g.strokeStyle = "#2563eb"; g.lineWidth = 1.8; g.beginPath();
  view.forEach(function (c, i) { if (i === 0) g.moveTo(x(i), y(c)); else g.lineTo(x(i), y(c)); });
  g.stroke();
  // 斐波那契線（TV 風格：每條不同顏色＋右側標籤）
  var colors = {"0.236": "#e03131", "0.382": "#f08c00", "0.500": "#2b8a3e", "0.618": "#0ca678", "0.786": "#1c7ed6"};
  retr.forEach(function (r) {
    if (r.price < lo || r.price > hi) return;
    var key = r.ratio.toFixed(3), col = colors[key] || "#888";
    var yy = y(r.price);
    g.strokeStyle = col; g.lineWidth = 1.4; g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke();
    g.fillStyle = col; g.textAlign = "left";
    var ly2 = Math.abs(yy - y(cur)) < 15 ? yy + 15 : yy;
    g.fillText(key + " (" + Math.round(r.price).toLocaleString() + ")", W - padR + 4, ly2);
  });
  // 現價標籤
  var cy = y(cur);
  g.strokeStyle = "#2563eb"; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(padL, cy); g.lineTo(W - padR, cy); g.stroke(); g.setLineDash([]);
  g.fillStyle = "#2563eb"; g.fillRect(W - padR + 2, cy - 9, 48, 18);
  g.fillStyle = "#fff"; g.textAlign = "center"; g.font = "bold 11px system-ui, sans-serif";
  g.fillText(Math.round(cur).toLocaleString(), W - padR + 26, cy);
}
function drawPayoffs(O) {
  document.querySelectorAll("canvas[data-payoff]").forEach(function (cv) {
    var plan = JSON.parse(cv.getAttribute("data-payoff"));
    var legs = plan.legs || []; if (!legs.length) return;
    var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = 165;
    if (!W) return;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); cv.style.height = H + "px";
    var g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    var spot = O.taiex.close, lo = spot * 0.88, hi = spot * 1.12;
    var pay = function (s) {
      var v = 0;
      legs.forEach(function (l) {
        var iv = l.cp === "P" ? Math.max(l.strike - s, 0) : Math.max(s - l.strike, 0);
        var prem = l.premium || 0;
        v += l.side === "buy" ? iv - prem : prem - iv;
      });
      return v;
    };
    var vals = [], mn = 1e18, mx = -1e18;
    for (var i = 0; i <= 100; i++) { var s = lo + (hi - lo) * i / 100, v = pay(s); vals.push([s, v]); mn = Math.min(mn, v); mx = Math.max(mx, v); }
    var pad = (mx - mn) * 0.15 || 10; mn -= pad; mx += pad;
    var padL = 6, padR = 6, padT = 16, padB = 40;
    var x = function (s) { return padL + (s - lo) / (hi - lo) * (W - padL - padR); };
    var y = function (v) { return padT + (mx - v) / (mx - mn) * (H - padT - padB); };
    g.font = "10px system-ui, sans-serif"; g.textBaseline = "middle";
    g.strokeStyle = "rgba(128,128,128,0.5)"; g.lineWidth = 1;
    g.beginPath(); g.moveTo(padL, y(0)); g.lineTo(W - padR, y(0)); g.stroke();
    g.beginPath();
    vals.forEach(function (p, i) { if (i === 0) g.moveTo(x(p[0]), y(p[1])); else g.lineTo(x(p[0]), y(p[1])); });
    g.strokeStyle = "#2563eb"; g.lineWidth = 2; g.stroke();
    g.lineTo(x(hi), y(0)); g.lineTo(x(lo), y(0)); g.closePath();
    g.fillStyle = "rgba(37,99,235,0.12)"; g.fill();
    var marks = [{s: spot, label: "現價", color: "#2563eb"}];
    legs.forEach(function (l) { marks.push({s: l.strike, label: (l.side === "buy" ? "買" : "賣") + Math.round(l.strike), color: l.side === "buy" ? "#2b8a3e" : "#e03131"}); });
    marks.sort(function (a, b) { return a.s - b.s; });
    var placed = [];
    marks.forEach(function (m) {
      if (m.s < lo || m.s > hi) return;
      var mx = x(m.s), tw = g.measureText(m.label).width + 6, row = 0;
      while (placed.some(function (q) { return q.row === row && Math.abs(q.x - mx) < (q.w + tw) / 2 + 12; })) row++;
      placed.push({x: mx, w: tw, row: row});
      g.strokeStyle = m.color; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(mx, padT); g.lineTo(mx, H - padB); g.stroke(); g.setLineDash([]);
      g.fillStyle = m.color; g.textAlign = "center"; g.fillText(m.label, mx, H - padB + 8 + row * 11);
    });
    g.fillStyle = "#2b8a3e"; g.textAlign = "left"; g.fillText("獲利區", padL + 2, padT - 6);
    g.fillStyle = "#e03131"; g.textAlign = "right"; g.fillText("虧損區", W - padR - 2, padT - 6);
  });
}

// ---------- 法人買賣超 ----------
function renderInst() {
  var box = h("section", {class: "instp"}), R = MARKET.ov && MARKET.ov.instRank;
  box.appendChild(h("h2", {class: "ptitle"}, "三大法人買賣超"));
  if (!R) { box.appendChild(h("p", {class: "note"}, "個股法人資料還沒抓到（執行 extra 後會出現）。")); return box; }
  var who = state.instWho || "f", names = {f: "外資", i: "投信", d: "自營商", t: "三大合計"};
  box.appendChild(h("div", {class: "seg2"}, ["f", "i", "d", "t"].map(function (k) {
    return h("button", {class: k === who ? "on" : "", onclick: function () { state.instWho = k; render(); }}, names[k]);
  })));
  box.appendChild(h("p", {class: "meta"}, "資料日 " + R.date + "（上市＋上櫃普通股，單位：張；金額以收盤價估算）"));
  var streak = {f: "fDays", i: "iDays"}[who];
  var table = function (title, rows, dir) {
    box.appendChild(h("h3", {}, names[who] + title + " 前 " + rows.length + " 名"));
    if (!rows.length) { box.appendChild(h("p", {class: "note"}, "沒有資料。")); return; }
    var t = h("table", {class: "irk"}, h("tr", {}, h("th", {}, "#"), h("th", {}, "股票"), h("th", {}, "張數"), h("th", {}, "金額(億)"), streak ? h("th", {}, "連續") : null));
    rows.forEach(function (r, n) {
      var s = BY_CODE[r[0]], days = s && streak ? s.p.e[streak] : null;
      t.appendChild(h("tr", {class: s ? "clk" : "", onclick: s ? function () { openDetail(r[0]); } : null},
        h("td", {class: "meta"}, n + 1),
        h("td", {}, h("b", {}, r[0]), " " + r[1], h("div", {class: "tag"}, mktName(r[2]) + (s && s.p.sec ? "　" + s.p.sec : ""))),
        h("td", {class: dir > 0 ? "up" : "down"}, (r[3] > 0 ? "+" : "") + fi(r[3])),
        h("td", {class: dir > 0 ? "up" : "down"}, r[4] == null ? "—" : (r[4] > 0 ? "+" : "") + r[4].toFixed(2)),
        streak ? h("td", {class: "meta"}, days ? (days > 0 ? "連買 " + days : "連賣 " + -days) + " 日" : "—") : null));
    });
    box.appendChild(t);
  };
  table("買超", R[who].buy, 1);
  table("賣超", R[who].sell, -1);
  box.appendChild(h("p", {class: "note"}, "外資不含外資自營商；自營商含自行買賣與避險。「連續」只算成交額較大的股票，天數依已累積的資料計算。點股票看 K 線。"));
  return box;
}

// ---------- 查詢個股 ----------
function lsGet(k) { try { var v = JSON.parse(localStorage.getItem(k) || "[]"); return Array.isArray(v) ? v : []; } catch (e) { return []; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
function addRecent(code) { lsSet("dt_recent", [code].concat(lsGet("dt_recent").filter(function (c) { return c !== code; })).slice(0, 12)); }
function isWatched(code) { return lsGet("dt_watch").indexOf(code) >= 0; }
function toggleWatch(code) {
  var w = lsGet("dt_watch");
  lsSet("dt_watch", w.indexOf(code) >= 0 ? w.filter(function (c) { return c !== code; }) : w.concat([code]));
}
function alertMuted(code) { return lsGet("dt_alert_mute").indexOf(code) >= 0; }
function toggleMute(code) { var m = lsGet("dt_alert_mute"); lsSet("dt_alert_mute", m.indexOf(code) >= 0 ? m.filter(function (c) { return c !== code; }) : m.concat([code])); }
function levelsJS(s) {
  var p = s && s.p; if (!p || !p.c || p.c.length < 6) return [];
  var L = p.c.length - 1, hi = p.h[L], lo = p.l[L], cl = p.c[L], P = (hi + lo + cl) / 3, lv = [];
  var pl = plan(p, MARKET.price || {}, 5, MARKET.long);
  if (pl) { lv.push(["進場價", pl.entry, "up"], ["目標價", pl.target, "up"], ["停損價", pl.stop, "down"]); }
  lv.push(["R1 第一壓力", r2(2 * P - lo), "up"], ["R2 第二壓力", r2(P + hi - lo), "up"],
    ["S1 第一支撐", r2(2 * P - hi), "down"], ["S2 第二支撐", r2(P - (hi - lo)), "down"],
    ["P 樞紐（站上）", r2(P), "up"], ["P 樞紐（跌破）", r2(P), "down"]);
  return lv;
}
function alertBanner(msg) {
  var b = document.getElementById("alert-banner");
  if (!b) { b = h("div", {id: "alert-banner", style: "position:fixed;left:10px;right:10px;top:calc(env(safe-area-inset-top) + 8px);z-index:99;display:flex;flex-direction:column;gap:6px"}); document.body.appendChild(b); }
  var item = h("div", {style: "background:#1971c2;color:#fff;border-radius:12px;padding:10px 12px;font-size:14px;box-shadow:0 4px 14px rgba(0,0,0,.25)", onclick: function () { item.remove(); }}, msg);
  b.appendChild(item);
  setTimeout(function () { item.remove(); }, 2000);
  try { if (window.Notification && Notification.permission === "granted") new Notification("公杯會到價提醒", {body: msg}); } catch (e) {}
  try { if (navigator.vibrate) navigator.vibrate(200); } catch (e) {}
}
function checkAlerts(qs) {
  var today = new Date().toISOString().slice(0, 10), fired = {};
  try { fired = JSON.parse(localStorage.getItem("dt_alert_fired") || "{}"); } catch (e) {}
  if (fired.date !== today) fired = {date: today, keys: []};
  var changed = false;
  lsGet("dt_watch").forEach(function (code) {
    var q = qs[code], s = BY_CODE[code];
    if (!q || q.p == null || !s) return;
    levelsJS(s).forEach(function (lv) {
      var key = code + "|" + lv[0];
      if (fired.keys.indexOf(key) >= 0) return;
      if ((lv[2] === "up" && q.p >= lv[1]) || (lv[2] === "down" && q.p <= lv[1])) {
        fired.keys.push(key); changed = true;
        alertBanner("🔔 " + code + " " + s.p.name + " 到價 " + lv[0].replace(/（.*）/, "") + " " + (lv[2] === "up" ? "突破" : "跌破") + " " + lv[1] + "，現價 " + q.p);
      }
    });
  });
  if (changed) { try { localStorage.setItem("dt_alert_fired", JSON.stringify(fired)); } catch (e) {} }
}
function syncAlertsDC() {
  var arr = lsGet("dt_watch").filter(function (c) { return BY_CODE[c]; }).map(function (c) { return {code: c, kind: "levels", name: BY_CODE[c].p.name}; });
  var txt = "同步到價提醒：" + JSON.stringify({alerts: arr});
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(txt).then(function () { alertBanner("已複製同步指令，貼到 Muse 對話給大拇哥即可同步 DC 通知"); }, function () { alertBanner(txt); });
  else alertBanner(txt);
}

function stockRow(s, extra) {
  var m = s.m, p = s.p, pk = PICK_BY_CODE[p.code] || SHORT_BY_CODE[p.code];
  return h("div", {class: "srow", onclick: function () { openDetail(p.code); }},
    h("div", {class: "sl"}, h("div", {}, h("b", {}, p.code), " " + p.name, pk ? h("span", {class: "badge pick"}, PICK_BY_CODE[p.code] ? "候選" : "空方候選") : null, dispBadge(m)),
      h("div", {class: "tag"}, (p.sec || "") + "　" + mktName(p.mkt) + (extra ? "　" + extra : ""))),
    h("div", {class: "sr"}, (function () {
      var q = LIVE && LIVE.quotes && LIVE.quotes[p.code];
      var px = q && q.p != null ? q.p : f2(m.close), cg = q && q.p != null ? q.chg : m.chg;
      return [h("b", {class: cls(cg), "data-lp": p.code}, px), h("div", {class: cls(cg) + " small", "data-lc": p.code}, q && q.p != null ? ((cg > 0 ? "+" : "") + cg + "%") : fp(cg))];
    })()));
}
function searchHits(t) {
  t = t.trim().toLowerCase();
  if (!t) return [];
  var hits = STOCKS.filter(function (s) { return s.p.code.indexOf(t) === 0 || s.p.name.toLowerCase().indexOf(t) >= 0; });
  hits.sort(function (a, b) {
    var ra = a.p.code === t ? 0 : a.p.code.indexOf(t) === 0 ? 1 : a.p.name.toLowerCase().indexOf(t) === 0 ? 2 : 3;
    var rb = b.p.code === t ? 0 : b.p.code.indexOf(t) === 0 ? 1 : b.p.name.toLowerCase().indexOf(t) === 0 ? 2 : 3;
    return ra - rb || (b.m.turnover || 0) - (a.m.turnover || 0);
  });
  return hits.slice(0, 30);
}
function renderSearch() {
  var box = h("section", {class: "search-page"});
  var results = h("div", {});
  var draw = function () {
    results.innerHTML = "";
    var t = state.q || "";
    if (t.trim()) {
      var hits = searchHits(t);
      results.appendChild(h("h3", {}, "搜尋建議"));
      if (!hits.length) results.appendChild(h("p", {class: "note"}, "找不到符合的個股。這裡只收錄近5日均成交額≥" + (MARKET.universe_min_turnover / 1e8) + "億、今日候選與處置／注意相關的股票。"));
      hits.forEach(function (s) { results.appendChild(stockRow(s)); });
      return;
    }
    var rec = lsGet("dt_recent").filter(function (c) { return BY_CODE[c]; });
    results.appendChild(h("div", {class: "sh"}, h("h3", {}, "最近查詢"), rec.length ? h("button", {class: "lnk", onclick: function () { lsSet("dt_recent", []); draw(); }}, "清除") : null));
    if (!rec.length) results.appendChild(h("p", {class: "note"}, "還沒有查詢紀錄"));
    else results.appendChild(h("div", {class: "chips"}, rec.map(function (c) {
      return h("button", {class: "chip btn", onclick: function () { openDetail(c); }}, c + " " + BY_CODE[c].p.name); })));
    var w = lsGet("dt_watch").filter(function (c) { return BY_CODE[c]; });
    results.appendChild(h("div", {class: "sh"}, h("h3", {}, "你的追蹤"), w.length ? h("button", {class: "lnk", onclick: syncAlertsDC}, "同步 DC") : null));
    if (!w.length) results.appendChild(h("p", {class: "note"}, "在個股頁按「☆ 追蹤」加入；追蹤中的股票會依關鍵價位到價通知，取消追蹤即停止。"));
    w.forEach(function (c) { results.appendChild(stockRow(BY_CODE[c])); });
    results.appendChild(h("h3", {}, "熱門（成交金額前 10）"));
    var hotBox = h("div", {id: "hot-list"});
    results.appendChild(hotBox);
    renderHot(hotBox);
  };
  var input = h("input", {id: "q", class: "search big", type: "search", inputmode: "search", autocomplete: "off",
    placeholder: "代碼或公司名稱（如 2330 或 台積電）", value: state.q || "",
    oninput: function (e) { state.q = e.target.value; draw(); },
    onkeydown: function (e) { if (e.key === "Enter") { var hits = searchHits(state.q || ""); if (hits.length) openDetail(hits[0].p.code); } }});
  box.appendChild(input);
  box.appendChild(results);
  draw();
  return box;
}

// ---------- 今日候選 ----------
function rulesBox() {
  var C = MARKET.criteria || {};
  var li = function (t) { return h("li", {}, t); };
  return h("details", {class: "grp"}, h("summary", {}, h("span", {class: "gname"}, "選股規則與盤中策略")),
    h("div", {style: "padding:4px 12px 10px"},
      h("p", {class: "note"}, "做多、做空候選 3 年回測每筆平均都是淨虧（約 −0.6%／−0.7%），兩者都只當觀察名單。"),
      h("h4", {}, "觀察名單（原做多候選，3 年回測每筆約 −0.6%，僅供參考）"),
      h("ul", {class: "small"}, [
        li("流動性：昨日成交金額 ≥ " + fmt1((C.turnover_min || 2e8) / 1e8) + " 億；單筆金額建議 ≤ 近5日均成交值的 1%～2%（卡片上的「單筆上限」）"),
        li("波動度：近5日平均振幅 ≥ " + (C.amp5_min || 3) + "%（蓋過手續費＋當沖證交稅，單趟約 0.3%～0.4%）"),
        li("量能：昨日量 ≥ 前5日均量 " + (C.vol_ratio_min || 2) + " 倍，收漲 ≥ 2% 且收在當日高檔"),
        li("排序加分：同族群多檔一起發動、月營收年增 ≥ 20%（外資／投信買超只標示、不加分：回測加分反而較差）"),
        li("排除：處置／注意股、不可現股當沖、昨日跌停、進場價離隔天漲停不到 2%"),
        li("價位：進場＝昨高上方一檔；停損＝進場 − 0.7 × 前5日平均振幅；目標＝進場 + 0.7 × 前5日平均振幅（不超過漲停）"),
        li("開盤濾網：開盤價在昨收的平盤～+3% 之間、而且還沒到進場價才做；開低（弱）不做，開盤就已越過進場價算跳空不追（回測：跳空改成開盤直接進場、或放寬到開低 1～2%，結果都更差）。昨天收在最高（例如漲停）的候選，等於只剩平盤開出才做。盤中監控 09:00 會通知「今天不做」或「跳空不追」"),
        li("昨日漲停的會標「昨日漲停」：隔天常跳空，開高不追"),
        li("以上價位與開盤濾網依過去約 125 個交易日回測調整；日 K 回測無法知道盤中先後，結果僅供參考")]),
      h("h4", {}, "盤中策略提醒（Discord，只對做多候選）"),
      h("ul", {class: "small"}, [
        li("09:05 前不發策略訊號，避開開盤前幾分鐘的情緒追價"),
        li("🔊 開盤量能：開盤 15 分鐘成交值達近5日均量 20% 以上"),
        li("🟢 ORB：突破開盤 5 分鐘高點，且當下量能是開盤以來平均的 1.5 倍以上"),
        li("📐 均價線：站上當日均價線後回測不破、再轉強（09:10 起）"),
        li("⚡ N字：盤中最高漲 2% 以上 → 回檔 1% 以上但守住均價線 → 放量突破前高（09:10 起）"),
        li("接近漲停（漲停價 2% 內）的訊號會加註「不追」")]),
      h("p", {class: "note"}, "均價線是用約 15 秒一次的即時行情估算，和看盤軟體的數字會有一點差。")));
}
function renderPicks() {
  var box = h("section", {});
  box.appendChild(h("h2", {class: "ptitle"}, "今日當沖候選"));
  box.appendChild(h("p", {class: "note", id: "live-breadth"}, ""));
  var OL = MARKET.outlook;
  if (OL && OL.bias) {
    var sc = OL.bias.score, of = PICKS && PICKS.outlookFilter;
    box.appendChild(h("p", {class: sc <= -30 ? "warn" : "note", onclick: function () { goTab("outlook"); }},
      (sc <= -30 ? "🔴" : sc >= 30 ? "🟢" : "🟡") + " 大盤預估：" + OL.bias.label + "（" + (sc > 0 ? "+" : "") + sc + "）" +
      (of && of.before > of.after ? "——做多候選已由 " + of.before + " 檔減為 " + of.after + " 檔" :
       sc <= -30 ? "——做多候選開盤跌破停損就不要進場" : "") + "（點此看大盤預估）"));
  }
  if (!PICKS) { box.appendChild(h("p", {class: "note"}, "還沒有 picks.json（等第一次 screen 執行後產生）。")); return box; }
  if (PICKS.reason) box.appendChild(h("p", {class: "note"}, PICKS.reason));
  (PICKS.warnings || []).forEach(function (w) { box.appendChild(h("p", {class: "warn"}, "⚠️ " + w)); });
  if (!PICKS.picks.length && !PICKS.shorts.length) box.appendChild(h("p", {class: "note"}, PICKS.reason ? "今天資料不足、暫不出候選。" : "今天沒有任何一檔通過全部條件。"));
  var view = "compact";
  try { view = localStorage.getItem("dt_picks_view") || "compact"; } catch (e) {}
  box.appendChild(h("div", {class: "chips"}, [["compact", "精簡"], ["card", "詳細"]].map(function (v) {
    return h("button", {class: "chip btn" + (view === v[0] ? " on" : ""), onclick: function () {
      try { localStorage.setItem("dt_picks_view", v[0]); } catch (e) {} render(); }}, v[1]); })));
  if (view === "compact") {
    var table = function (list, side) {
      var t = h("table", {class: "tbl picks"}, h("tr", {}, h("th", {}, "#"), h("th", {}, "股票"), h("th", {}, side === "short" ? "空進" : "進場"),
        h("th", {}, "停損"), h("th", {}, "目標"), h("th", {}, "風報"), h("th", {}, "量比")));
      list.forEach(function (x) {
        var s = BY_CODE[x.symbol];
        t.appendChild(h("tr", {onclick: function () { openDetail(x.symbol, side); }},
          h("td", {}, x.rank), h("td", {class: "stk"}, h("b", {}, x.symbol), " " + x.name, dispBadge(s && s.m),
            (x.tags || []).indexOf("可能進處置") >= 0 && !(s && s.m && s.m.disp && s.m.disp.st) ? h("span", {class: "badge"}, "可能進處置") : null,
            h("div", {class: "tag"}, x.sector || ""), x.posMax ? h("div", {class: "tag"}, "單筆≤" + fi(x.posMax[1]) + "萬") : null, lqSpan(x.symbol),
            x.openMin != null ? h("div", {class: "tag"}, "開盤 " + f2(x.openMin) + "～" + f2(x.openHi != null ? x.openHi : x.openMax) + " 才做") : null),
          h("td", {class: "en"}, f2(x.entryPrice)), h("td", {class: side === "short" ? "up" : "down"}, f2(x.stopPrice)),
          h("td", {class: side === "short" ? "down" : "up"}, f2(x.targetPrice)), h("td", {}, f2(x.riskReward)), h("td", {}, f2(x.volumeRatio))));
      });
      return h("div", {class: "wrap"}, t);
    };
    if (PICKS.picks.length) box.appendChild(h("p", {class: "note warn"}, "⚠️ 做多候選（主要）：近 3 年回測每筆平均淨虧約 0.6%，請控制部位。"));
    box.appendChild(PICKS.picks.length ? table(PICKS.picks, "long") : h("p", {class: "note"}, "今天沒有做多候選。"));
    box.appendChild(gapBox());
    if (PICKS.shorts.length) { box.appendChild(h("h3", {}, "參考・舊做空候選（先賣後買）")); box.appendChild(h("p", {class: "note warn"}, "⚠️ 舊做空候選只供參考：3 年回測每筆平均淨虧約 0.7%。")); box.appendChild(table(PICKS.shorts, "short")); }
    box.appendChild(h("p", {class: "note"}, "點一檔看 K 線與進場條件；切到「詳細」看入選理由。"));
    box.appendChild(reviewBox());
    box.appendChild(rulesBox());
    return box;
  }
  var pickCard = function (x, side) {
    return h("div", {class: "card", onclick: function () { openDetail(x.symbol, side); }},
      h("div", {class: "row1"}, h("b", {}, x.rank + ". " + x.symbol + " " + x.name, dispBadge(BY_CODE[x.symbol] && BY_CODE[x.symbol].m)), h("span", {class: "tag"}, (x.sector || "") + " " + mktName(x.market)), lqSpan(x.symbol)),
      h("div", {class: "nums"},
        h("span", {}, (side === "short" ? "空進 " : "進場 "), h("b", {class: "en"}, f2(x.entryPrice))), h("span", {}, "停損 ", h("b", {class: side === "short" ? "up" : "down"}, f2(x.stopPrice))),
        h("span", {}, "目標 ", h("b", {class: side === "short" ? "down" : "up"}, f2(x.targetPrice))), h("span", {}, "風報比 ", h("b", {}, f2(x.riskReward)))),
      h("div", {class: "sub"}, x.reason),
      x.openMin != null ? h("div", {class: "sub"}, "開盤需在 " + f2(x.openMin) + "～" + f2(x.openHi != null ? x.openHi : x.openMax) + " 才做（昨收 " + f2(x.prevClose) + "；開低不做，開到進場價 " + f2(x.entryPrice) + " 以上算跳空不追）" + (x.openHi != null && x.openHi <= x.openMin ? "。昨天收最高，等於只剩平盤開出才做" : "")) : null,
      x.posMax ? h("div", {class: "sub"}, "單筆上限約 " + fi(x.posMax[0]) + "～" + fi(x.posMax[1]) + " 萬（近5日均成交值的 1%～2%）") : null,
      h("div", {class: "chips"}, (x.tags || []).map(function (t) { return h("span", {class: "chip"}, t); })));
  };
  if (PICKS.picks.length) box.appendChild(h("p", {class: "note warn"}, "⚠️ 做多候選（主要）：近 3 年回測每筆平均淨虧約 0.6%，請控制部位。"));
  PICKS.picks.forEach(function (x) { box.appendChild(pickCard(x, "long")); });
  box.appendChild(gapBox());
  if (PICKS.shorts.length) {
    box.appendChild(h("h3", {}, "參考・舊做空候選（先賣後買）"));
    box.appendChild(h("p", {class: "note warn"}, "⚠️ 舊做空候選只供參考：3 年回測每筆平均淨虧約 0.7%。"));
    PICKS.shorts.forEach(function (x) { box.appendChild(pickCard(x, "short")); });
  }
  box.appendChild(reviewBox());
  box.appendChild(rulesBox());
  return box;
}

// ---------- 主要策略：開盤跳空 ----------
function gapBox() {
  var G = PICKS && PICKS.gap, R = (G && G.rules) || {};
  var box = h("div", {class: "card flat"}, h("h3", {}, "🎯 開盤跳空：做空（主要）＋跌深買進（參考）"));
  if (!G) { box.appendChild(h("p", {class: "note"}, "這份名單沒有開盤跳空候選池（下一次選股會產生）。")); return box; }
  box.appendChild(h("p", {}, h("b", {}, "做空（主要）："), "開盤價比昨收漲 " + R.short_min + "%～" + R.short_max + "%（開在漲停的不做）→ ", h("b", {}, "開盤賣、收盤買回"),
    "；漲最多的優先，最多 " + R.max_per_side + " 檔。"));
  box.appendChild(h("p", {}, h("b", {}, "跌深買進（參考）："), "開盤跌 " + (-R.long_gap) + "%～" + (-R.long_floor) + "% → 開盤買、收盤賣；跌最深的優先，最多 " + R.max_per_side + " 檔。"));
  box.appendChild(h("p", {class: "small"}, "都是每檔 1 張，13:25～13:30 收盤集合競價出場。"));
  var today = LIVE && LIVE.date === PICKS.tradeDate ? (LIVE.events || []).filter(function (e) { return e.type === "gap"; }) : [];
  if (today.length) {
    var t = h("table", {class: "tbl picks"}, h("tr", {}, h("th", {}, "股票"), h("th", {}, "開盤（跳空）"), h("th", {}, "現價"), h("th", {}, "損益")));
    today.slice().sort(function (a, b) { return (a.side === "short" ? 0 : 1) - (b.side === "short" ? 0 : 1); }).forEach(function (e) {
      var q = (LIVE.quotes || {})[e.code], z = q && q.p, r = z ? (e.side === "short" ? (e.z / z - 1) : (z / e.z - 1)) * 100 : null;
      t.appendChild(h("tr", {onclick: BY_CODE[e.code] ? function () { openDetail(e.code); } : null},
        h("td", {class: "stk"}, h("b", {}, e.code), " " + e.name, h("div", {class: "tag"}, (e.side === "short" ? "空（主要）" : "買（參考）") + "・" + e.t.slice(0, 5))),
        h("td", {}, f2(e.z), h("div", {class: "tag " + cls(e.pct)}, fp(e.pct))), h("td", {}, z ? f2(z) : "—"),
        h("td", {class: cls(r)}, r == null ? "—" : fp(r))));
    });
    box.appendChild(h("div", {class: "wrap"}, t));
  } else {
    box.appendChild(h("p", {class: "note"}, (PICKS.tradeDate ? md(PICKS.tradeDate) + " " : "") + "09:00 開盤後推播名單（Discord＋這裡）。候選池：" + G.universe.length +
      " 檔（股價 ≥10 元、近 20 日平均成交值 ≥ 2 億、可當沖、非處置／注意；做空需可先賣）。"));
  }
  box.appendChild(h("p", {class: "note warn"}, "3 年日 K 回測（2023/11～2026/12，扣成本）：做空每筆約 −0.6%（收盤常鎖漲停買不回，算成隔天開盤回補）；跌深買進每筆約 +1.5%～2%。"));
  return box;
}

// ---------- 策略優化（每晚回測） ----------
function optBox() {
  if (!OPT || !OPT.long) return null;
  var line = function (lab, o) {
    if (!o || !o.base) return null;
    var b = o.base, ys = Object.keys(b.years || {}).map(function (y) { return y + " " + fp(b.years[y].avg); }).join("、");
    return h("div", {}, h("b", {}, lab + "現行："), "平均每筆 ", h("b", {class: cls(b.avg)}, fp(b.avg)), "（" + b.n + " 筆，勝率 " + b.win + "%；" + ys +
      "；近 60 日 " + fp(b.recent && b.recent.avg) + "）", h("div", {class: "small " + (o.best ? "up" : "")}, (o.best ? "💡 " : "") + o.note));
  };
  return h("details", {class: "grp"}, h("summary", {}, h("span", {class: "gname"}, "策略優化（" + (OPT.generatedAt || "").slice(5, 16).replace("T", " ") + " 回測）")),
    h("div", {style: "padding:4px 12px 10px"}, line("做多", OPT.long), line("做空", OPT.short),
      h("p", {class: "note"}, "每晚 21:40 用 " + (OPT.from || "") + "～" + (OPT.to || "") + " 的日 K 重跑選股，比較現行參數和「一次改一個參數」的變體。只有平均每筆至少好 " + OPT.minGain + " 個百分點、而且每一年都不比現行差才建議；建議不會自動套用，要確認後才改。每筆取日 K 推估與悲觀（同日碰停損算停損）的平均，已扣手續費與證交稅。")));
}

// ---------- 盤後檢討 ----------
var RV_LABEL = {target: ["✅", "停利"], stop: ["🛑", "停損"], both: ["🛑", "停損*"], close: ["⏹", "收盤出場"],
                miss: ["⏭", "未觸發"], gap: ["⤴", "跳空未追"], openskip: ["🚫", "開盤不符"], nodata: ["—", "無資料"]};
function money(v) { return (v > 0 ? "+" : "") + Math.round(v).toLocaleString(); }
function rvCls(v) { return v > 0 ? "up" : v < 0 ? "down" : ""; }
function reviewBox() {
  var box = h("div", {class: "card flat rv"});
  var days = (REVIEW && REVIEW.days) || [];
  if (!days.length) {
    box.appendChild(h("h3", {}, "盤後檢討"));
    box.appendChild(h("p", {class: "note"}, "收盤快照（約 18:30）更新後，會把當天候選照計畫操作的結果與盈虧列在這裡。"));
    return box;
  }
  var sel = 0;
  try { sel = Math.min(+(sessionStorage.getItem("dt_rv_day") || 0), days.length - 1) || 0; } catch (e) {}
  var D = days[sel];
  box.appendChild(h("h3", {}, "盤後檢討 " + D.date.slice(5).replace("-", "/") + (D.date === (PICKS && PICKS.tradeDate) ? "（今天）" : ""),
    D.provisional ? h("span", {class: "badge warn"}, "暫定") : null));
  if (D.provisional) box.appendChild(h("p", {class: "note"}, "用盤中監控收盤時的即時開高低收先算；晚上收盤資料更新後會換成正式版本。"));
  if (days.length > 1) box.appendChild(h("div", {class: "chips"}, days.slice(0, 10).map(function (d, i) {
    return h("button", {class: "chip btn" + (i === sel ? " on" : ""), onclick: function () {
      try { sessionStorage.setItem("dt_rv_day", i); } catch (e) {} render(); }},
      d.date.slice(5).replace("-", "/") + " ", h("span", {class: rvCls(d.sum.net)}, money(d.sum.net))); })));
  var S = D.sum;
  box.appendChild(h("div", {class: "rvsum"},
    [["進場", S.trades + "/" + S.n], ["停利", S.target], ["停損", S.stop], ["收盤出場", S.close], ["未進場", S.skip],
     ["勝率", S.winRate == null ? "—" : S.winRate + "%"]].map(function (x) {
      return h("div", {}, h("div", {class: "tag"}, x[0]), h("b", {}, String(x[1]))); }).concat([
      h("div", {}, h("div", {class: "tag"}, D.mode === 2 ? "淨損益（主要，每檔1張）" : D.gapLongs ? "淨損益（每筆100萬）" : "淨損益（每檔1張）"), h("b", {class: rvCls(S.net)}, money(S.net) + " 元"))])));
  var sideLine = function (lab, sm) {
    return sm && sm.n ? h("span", {}, lab + " " + sm.trades + "/" + sm.n + " 筆、勝率 " + (sm.winRate == null ? "—" : sm.winRate + "%") + "、",
      h("b", {class: rvCls(sm.net)}, money(sm.net) + " 元")) : null;
  };
  if (D.mode === 2) {
    box.appendChild(h("p", {class: "small"}, "主要＝做多候選＋跳空做空：", sideLine("做多", D.sumLong), D.sumLong && D.sumLong.n && D.sumGapShort && D.sumGapShort.n ? "；" : "", sideLine("跳空做空", D.sumGapShort)));
    box.appendChild(h("p", {class: "small"}, "參考（不計入）：", sideLine("跳空跌深買進", D.sumGapLong), D.sumGapLong && D.sumGapLong.n && D.sumShort && D.sumShort.n ? "；" : "", sideLine("舊做空", D.sumShort),
      D.sumRef && D.sumRef.n ? h("span", {}, "；合計 ", h("b", {class: rvCls(D.sumRef.net)}, money(D.sumRef.net) + " 元")) : null));
    if (D.gapRefilled) box.appendChild(h("p", {class: "note"}, "這天的開盤跳空是事後依規則補算的（當天沒有推播）。"));
  } else if (D.gapLongs) {
    box.appendChild(h("p", {class: "small"}, "上面是主要策略「🎯 開盤跳空」的結果" + (D.gapRefilled ? "（事後依規則補算，當天沒有推播）" : "") + "。"));
    box.appendChild(h("p", {class: "small"}, "參考（舊策略，每檔1張）：", sideLine("做多", D.sumLong), D.sumLong && D.sumLong.n && D.sumShort && D.sumShort.n ? "；" : "", sideLine("做空", D.sumShort),
      D.sumRef ? h("span", {}, "；合計 ", h("b", {class: rvCls(D.sumRef.net)}, money(D.sumRef.net) + " 元")) : null));
  } else box.appendChild(h("p", {class: "small"}, "合計＝做多＋做空。", sideLine("做多", D.sumLong), D.sumLong && D.sumLong.n && D.sumShort && D.sumShort.n ? "；" : "", sideLine("做空", D.sumShort)));
  if (D.shortsRefilled) box.appendChild(h("p", {class: "note"}, "這天的做空候選是事後依現行做空規則補算的（當天沒有推播），結果僅供參考。"));
  var tbl = function (rows, side, sm, title) {
    var t = h("table", {class: "tbl picks rvt"}, h("tr", {}, h("th", {}, "股票"),
      h("th", {}, "結果／" + (side === "short" ? "空進" : "進場") + "→出場"), h("th", {}, "淨損益")));
    var n = function (v) { return v == null ? "—" : String(+(+v).toFixed(2)); };
    rows.forEach(function (r) {
      var L = RV_LABEL[r.result] || ["", r.result], tr = r.net != null;
      t.appendChild(h("tr", {onclick: function () { if (BY_CODE[r.symbol]) openDetail(r.symbol, side); }},
        h("td", {}, h("b", {}, r.symbol), " " + r.name,
          h("div", {class: "tag"}, "開" + n(r.open) + " 高" + n(r.high) + " 低" + n(r.low) + " 收" + n(r.close))),
        h("td", {}, L[0] + " " + L[1] + (r.amb ? "*" : ""), h("div", {class: "tag"}, h("span", {class: "en"}, n(r.entry)), tr ? " → " + n(r.exit) : "")),
        h("td", {class: tr ? rvCls(r.net) : ""}, tr ? money(r.net) : "—",
          tr ? h("div", {class: "tag " + rvCls(r.pct)}, (r.pct > 0 ? "+" : "") + f2(r.pct) + "%") : null)));
    });
    return [h("h4", {}, (title || (side === "short" ? "做空" : "做多")) + "　淨 ", h("span", {class: rvCls(sm.net)}, money(sm.net) + " 元"),
      "　勝率 " + (sm.winRate == null ? "—" : sm.winRate + "%") + "（" + sm.win + "/" + sm.trades + "）"), h("div", {class: "wrap"}, t)];
  };
  if (D.mode === 2) {
    if (D.longs.length) tbl(D.longs, "long", D.sumLong, "做多候選（主要）").forEach(function (e) { box.appendChild(e); });
    else box.appendChild(h("p", {class: "note"}, "做多候選：這天沒有。"));
    if ((D.gapShorts || []).length) tbl(D.gapShorts, "short", D.sumGapShort, "🎯 跳空做空（主要，開盤賣、收盤買回）").forEach(function (e) { box.appendChild(e); });
    else box.appendChild(h("p", {class: "note"}, "🎯 跳空做空：這天沒有開盤漲 7%～9.5% 的股票" + (D.gapLongs ? "" : "（這天沒有跳空候選池）") + "。"));
    if ((D.gapLongs || []).length) tbl(D.gapLongs, "long", D.sumGapLong, "參考・跳空跌深買進（開盤買、收盤賣）").forEach(function (e) { box.appendChild(e); });
    if (D.shorts.length) tbl(D.shorts, "short", D.sumShort, "參考・舊做空候選").forEach(function (e) { box.appendChild(e); });
  } else if (D.gapLongs) {
    if (D.gapLongs.length) tbl(D.gapLongs, "long", D.sumGapLong, "🎯 開盤跳空・做多（開盤買、收盤賣）").forEach(function (e) { box.appendChild(e); });
    if (D.gapShorts && D.gapShorts.length) tbl(D.gapShorts, "short", D.sumGapShort, "🎯 開盤跳空・做空").forEach(function (e) { box.appendChild(e); });
    if (!D.gapLongs.length && !(D.gapShorts || []).length) box.appendChild(h("p", {class: "note"}, "🎯 開盤跳空：這天沒有開盤跌 7%～9.5% 的股票，不做。"));
  }
  var ref = D.gapLongs ? "參考・" : "";
  if (D.mode !== 2 && D.longs.length) tbl(D.longs, "long", D.sumLong, ref ? ref + "舊做多候選（每檔1張）" : null).forEach(function (e) { box.appendChild(e); });
  if (D.mode !== 2 && D.shorts.length) tbl(D.shorts, "short", D.sumShort, ref ? ref + "舊做空候選（每檔1張）" : null).forEach(function (e) { box.appendChild(e); });
  if (D.longs.concat(D.shorts).some(function (r) { return r.amb; }))
    box.appendChild(h("p", {class: "note"}, "＊停損與目標同日都碰到，先後順序是日 K 推估的，結果僅供參考。"));
  if (days.length > 1) {
    var tot = 0, tr = 0, win = 0;
    days.forEach(function (d) { tot += d.sum.net; tr += d.sum.trades; win += d.sum.win; });
    box.appendChild(h("p", {}, "近 " + days.length + " 個交易日累計：", h("b", {class: rvCls(tot)}, money(tot) + " 元"),
      "，共 " + tr + " 筆，勝率 " + (tr ? Math.round(win / tr * 100) + "%" : "—")));
  }
  var ob = optBox();
  if (ob) box.appendChild(ob);
  var c = REVIEW.cost || {};
  box.appendChild(h("p", {class: "note"}, "以當日開高低收模擬：開盤不在候選的開盤區間不做；開盤已高於進場價視為跳空不追；盤中碰到進場價才算進場。盤中先後用日 K 推估（開盤靠近低點視為先走低再走高，反之先高後低），先碰停損就停損、先碰目標就停利，都沒碰到以收盤價出場。" +
    "跳空單以開盤價進場、收盤價出場。" +
    "成本含手續費 " + ((c.fee_rate || 0.001425) * 100).toFixed(4) + "%×" + (c.fee_discount || 0.6) + " 折（買賣各一次）＋當沖證交稅 " + ((c.tax_rate || 0.0015) * 100).toFixed(2) + "%，每檔 1 張。僅供檢討，不代表實際成交。"));
  return box;
}

// ---------- 處置／注意 ----------
function renderDisp() {
  var box = h("section", {}), D = MARKET.disp;
  box.appendChild(h("h2", {class: "ptitle"}, "注意／處置"));
  if (!D) { box.appendChild(h("p", {class: "note"}, "還沒有處置／注意資料（等下一次 screen 執行後產生）。")); return box; }
  var sub = state.dispTab || "in";
  var lists = {in: D.active || [], upcoming: D.upcoming || [], risk: D.risk || [], noticed: D.noticed || [], exited: D.exited || []};
  var names = {in: "處置中", upcoming: "即將處置", risk: "再注意就處置", noticed: "最新注意", exited: "近期出關"};
  box.appendChild(h("p", {class: "note"}, "公告資料至 " + md(MARKET.dispDate) + "（盤後公告）。處置中的股票分盤撮合、大額需預收款券，當沖幾乎做不了；「再注意就處置」是交易所公布的名單，明天起可能進處置。"));
  box.appendChild(h("div", {class: "chips"}, Object.keys(names).map(function (k) {
    return h("button", {class: "chip btn" + (sub === k ? " on" : ""), onclick: function () { state.dispTab = k; render(); }}, names[k] + " " + lists[k].length); })));
  var rows = lists[sub];
  if (!rows.length) box.appendChild(h("p", {class: "note"}, "目前沒有。"));
  rows.forEach(function (r) {
    var s = BY_CODE[r.code], m = s && s.m;
    var line;
    if (sub === "in") line = [h("span", {class: "pill bad"}, (r.minutes ? r.minutes + "分盤" : "分盤撮合") + (r.level === 2 ? "・第二次" : "")),
      "處置期 " + md(r.start) + " - " + md(r.end) + "｜還剩 " + (r.daysLeft || "?") + " 個交易日（含今天）", r.reason ? "｜" + r.reason : ""];
    else if (sub === "upcoming") line = [h("span", {class: "pill bad"}, md(r.start) + " 起處置" + (r.minutes ? "・" + r.minutes + "分盤" : "") + (r.level === 2 ? "・第二次" : "")),
      "處置期 " + md(r.start) + " - " + md(r.end), r.reason ? "｜" + r.reason : ""];
    else if (sub === "risk") line = [h("span", {class: "pill"}, "最快 " + md(r.earliest) + " 起處置" + (r.second ? "（第二次）" : "")), r.text || ""];
    else if (sub === "noticed") line = ["連續注意 " + r.cons + " 天｜近10日 " + r.c10 + " 次｜近30日 " + r.c30 + " 次"];
    else line = [h("span", {class: "pill ok"}, md(r.end) + " 出關"), "處置期 " + md(r.start) + " - " + md(r.end) + (r.minutes ? "｜" + r.minutes + "分盤" : "")];
    box.appendChild(h("div", {class: "card" + (s ? "" : " flat"), onclick: s ? function () { openDetail(r.code); } : null},
      h("div", {class: "row1"}, h("b", {}, r.code + " " + (r.name || (s && s.p.name) || "")), h("span", {class: "tag"}, s ? (s.p.sec || "") + " " + mktName(s.p.mkt) : mktName(r.mkt || ""))),
      m ? h("div", {class: "nums"}, h("span", {}, h("b", {class: cls(m.chg)}, f2(m.close)), " ", h("span", {class: cls(m.chg)}, fp(m.chg))),
        h("span", {}, "量 " + fi(m.vol) + " 張"), h("span", {}, "成交 " + f2(m.turnover) + " 億"), m.turnoverRate != null ? h("span", {}, "週轉 " + f2(m.turnoverRate) + "%") : null) : null,
      h("div", {class: "sub"}, line)));
  });
  box.appendChild(h("p", {class: "note"}, "注意次數只算最近一次處置結束後的注意公告；不是每一款注意都納入處置計算，實際以交易所公告為準。"));
  return box;
}

// ---------- 條件查詢 ----------
function defaultRule(k) {
  var f = FIELD_BY_KEY[k];
  if (f.t === "bool") return {k: k, val: true};
  if (f.t === "select") return {k: k, op: "=", val: k === "mkt" ? "TWSE" : (sectors()[0] || "")};
  return {k: k, op: ">=", val: 0, val2: 0};
}
function sectors() {
  var set = {};
  STOCKS.forEach(function (s) { if (s.p.sec) set[s.p.sec] = 1; });
  return Object.keys(set).sort();
}
function saveRules() { try { localStorage.setItem("dt_rules2", JSON.stringify(state.rules)); } catch (e) {} }

function groupedOptions(fields, cur, prefix) {
  return GROUPS.map(function (g) {
    var fs = fields.filter(function (f) { return f.g === g.g; });
    return fs.length ? h("optgroup", {label: g.name}, fs.map(function (f) {
      return h("option", {value: f.k, selected: f.k === cur}, (prefix || "") + f.label); })) : null;
  });
}
function asofText(g) {
  var a = MARKET.asof || {};
  var k = function (d) { return d ? "資料至 " + String(d).slice(5).replace("-", "/") : "尚無資料"; };
  if (g.src === "k") return "每交易日收盤後更新｜資料至 " + MARKET.dataDate.slice(5).replace("-", "/");
  if (g.g === "basic") return "股本每日、當沖名單每日更新｜當沖" + k(a.daytrade);
  if (g.g === "big") return g.note + "｜" + k(a.tdcc) + (a.tdcc && !a.tdccPrev ? "（週增減下週起才有）" : "");
  if (g.g === "chip") return "法人" + k(a.inst) + (a.instDays != null && a.instDays < 5 ? "（連續法人資料 " + a.instDays + " 天，近5日／連買天數會逐日補齊）" : "") + "｜資券" + k(a.margin);
  if (g.g === "disp") return MARKET.dispDate ? "每交易日盤後公告｜資料至 " + MARKET.dispDate.slice(5).replace("-", "/") + "（注意次數只算最近一次處置結束後）" : "尚無資料";
  if (g.g === "fund") return "估值" + k(a.val) + "｜營收 " + (a.revenue || "—") + "｜EPS " + (a.eps || "—");
  return "";
}
function renderPicker() {
  var box = h("div", {class: "picker", id: "pickerTop"});
  box.appendChild(h("div", {class: "pk-head"}, h("b", {}, "選股條件"), h("span", {class: "unit"}, "　已選 " + state.rules.length + " 項"),
    h("button", {class: "x", onclick: function () { state.picker = false; render(); }}, "✕")));
  GROUPS.forEach(function (g) {
    var fs = FIELDS.filter(function (f) { return f.g === g.g; });
    var used = state.rules.filter(function (r) { return FIELD_BY_KEY[r.k] && FIELD_BY_KEY[r.k].g === g.g; }).length;
    var d = h("details", {class: "grp"});
    if (state.open[g.g] || used) d.open = true;
    d.ontoggle = function () { state.open[g.g] = d.open; };
    d.appendChild(h("summary", {}, h("span", {class: "gname"}, g.name, used ? h("span", {class: "badge pick"}, "已選 " + used) : null),
      h("span", {class: "gsub"}, asofText(g))));
    d.appendChild(h("div", {class: "chips"}, fs.map(function (f) {
      var on = state.rules.some(function (r) { return r.k === f.k; });
      return h("button", {class: "chip btn" + (on ? " on" : ""), onclick: function () {  // 再點一次＝取消
        if (on) state.rules = state.rules.filter(function (r) { return r.k !== f.k; });
        else state.rules.push(defaultRule(f.k));
        state.open[g.g] = true; state.preset = null; saveRules(); render(); }}, f.label);
    })));
    // 這一類已選的條件：直接在這裡改數值／是否，結果即時更新
    state.rules.forEach(function (r, i) { if (FIELD_BY_KEY[r.k] && FIELD_BY_KEY[r.k].g === g.g) d.appendChild(ruleRow(r, i)); });
    box.appendChild(d);
  });
  box.appendChild(h("button", {class: "btn wide", onclick: function () { state.rules = []; saveRules(); render(); }}, "清空所有條件"));
  return box;
}

function ruleRow(r, idx) {
  var f = FIELD_BY_KEY[r.k];
  var row = h("div", {class: "rule"}, h("span", {class: "rl"}, f.label));
  var upd = function () { saveRules(); runQuery(); };
  if (f.t === "num") {
    var selO = h("select", {onchange: function () { r.op = selO.value; saveRules(); render(); }},
      [[">=", "大於等於"], ["<=", "小於等於"], ["between", "介於"]].map(function (o) { return h("option", {value: o[0], selected: o[0] === r.op}, o[1]); }));
    row.appendChild(selO);
    var deb = null, onNum = function (key) { return function (e) { r[key] = e.target.value; clearTimeout(deb); deb = setTimeout(upd, 300); }; };
    row.appendChild(h("input", {type: "number", step: "any", value: r.val, oninput: onNum("val")}));
    if (r.op === "between") row.appendChild(h("input", {type: "number", step: "any", value: r.val2, oninput: onNum("val2")}));
    if (f.u) row.appendChild(h("span", {class: "unit"}, f.u));
  } else if (f.t === "bool") {
    var selB = h("select", {onchange: function () { r.val = selB.value === "1"; upd(); }},
      h("option", {value: "1", selected: r.val === true}, "是"), h("option", {value: "0", selected: r.val !== true}, "否"));
    row.appendChild(selB);
  } else {
    var selE = h("select", {onchange: function () { r.op = selE.value; upd(); }},
      h("option", {value: "=", selected: r.op !== "!="}, "等於"), h("option", {value: "!=", selected: r.op === "!="}, "不等於"));
    var opts = f.k === "mkt" ? [["TWSE", "上市"], ["TPEX", "上櫃"]] : sectors().map(function (s) { return [s, s]; });
    var selV = h("select", {onchange: function () { r.val = selV.value; upd(); }},
      opts.map(function (o) { return h("option", {value: o[0], selected: o[0] === r.val}, o[1]); }));
    row.appendChild(selE); row.appendChild(selV);
  }
  row.appendChild(h("button", {class: "x", onclick: function () { state.rules.splice(idx, 1); saveRules(); render(); }}, "✕"));
  return row;
}

var resultBox = null;
function renderQuery() {
  var box = h("section", {});
  var pr = h("div", {class: "chips"});
  presets(critOf(), MARKET.short, MARKET.long).forEach(function (ps) {
    pr.appendChild(h("button", {class: "chip btn" + (state.preset === ps.name ? " on" : ""), onclick: function () {
      state.rules = ps.rules.map(function (r) { return Object.assign({}, r); }); state.preset = ps.name; state.picker = true; saveRules(); render();
      var el = document.getElementById("pickerTop");  // 選完跳到「選股條件」分類那邊執行
      if (el) el.scrollIntoView({behavior: "smooth", block: "start"});
    }}, ps.name));
  });
  box.appendChild(pr);
  box.appendChild(h("p", {class: "note"}, "「今日候選規則」會列出全部符合條件的股票；每日推播只取排名前 " + (MARKET.criteria.max_picks || 8) + " 檔（族群、法人優先）。條件會記在這支手機上。"));
  var numFields = FIELDS.filter(function (f) { return f.t === "num"; });
  var selS = h("select", {onchange: function () { state.sortKey = selS.value; runQuery(); }},
    groupedOptions(numFields, state.sortKey, "排序："));
  box.appendChild(h("div", {class: "bar"},
    h("button", {class: "btn" + (state.picker ? " on" : ""), onclick: function () { state.picker = !state.picker; render(); }}, state.picker ? "收起條件分類" : (state.rules.length ? "＋ 新增／修改條件（已選 " + state.rules.length + "）" : "＋ 新增條件")),
    state.rules.length ? h("button", {class: "btn", onclick: function () { state.rules = []; state.preset = null; saveRules(); render(); }}, "清除條件") : null));
  if (state.picker) box.appendChild(renderPicker());
  if (!state.rules.length && !state.picker) box.appendChild(h("p", {class: "note"}, "按「＋ 新增條件」選擇篩選條件，結果會依條件即時更新。"));
  box.appendChild(h("div", {class: "bar"},
    selS, h("button", {class: "btn", onclick: function () { state.sortDir *= -1; runQuery(); }}, state.sortDir < 0 ? "由大到小" : "由小到大")));
  resultBox = h("div", {});
  box.appendChild(resultBox);
  setTimeout(runQuery, 0);
  return box;
}

function runQuery() {
  if (!resultBox) return;
  var rows = STOCKS.filter(function (s) {
    return matchAll(s.m, state.rules);
  });
  var k = state.sortKey, d = state.sortDir;
  rows.sort(function (a, b) {
    var x = a.m[k], y = b.m[k];
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    return (x - y) * d;
  });
  resultBox.innerHTML = "";
  resultBox.appendChild(h("p", {class: "note"}, "符合 " + rows.length + " 檔" + (rows.length > 100 ? "（顯示前 100 檔）" : "") + "；點一檔看 K 線圖。"));
  var sf = FIELD_BY_KEY[k];
  var head = h("tr", {}, h("th", {}, "股票"), h("th", {}, "收盤"), h("th", {}, "漲跌"), h("th", {}, "額(億)"), h("th", {}, "量比"), h("th", {}, "5日振幅"),
    ["close", "chg", "turnover", "volRatio", "amp5"].indexOf(k) < 0 && sf ? h("th", {}, sf.label.replace(/（.*）/, "").slice(0, 8)) : null);
  var tb = h("table", {class: "tbl"}, head);
  rows.slice(0, 100).forEach(function (s) {
    var m = s.m;
    tb.appendChild(h("tr", {onclick: function () { openDetail(s.p.code); }},
      h("td", {}, h("b", {}, s.p.code), " " + s.p.name, dispBadge(m) || (m.excluded ? h("span", {class: "badge"}, "處置/注意") : null)),
      h("td", {class: cls(m.chg)}, f2(m.close)), h("td", {class: cls(m.chg)}, fp(m.chg)),
      h("td", {}, f2(m.turnover)), h("td", {}, f2(m.volRatio)), h("td", {}, f2(m.amp5)),
      ["close", "chg", "turnover", "volRatio", "amp5"].indexOf(k) < 0 && sf ? h("td", {}, f2(m[k])) : null));
  });
  resultBox.appendChild(h("div", {class: "wrap"}, tb));
}

// ---------- K線圖 ----------
var overlay = null, CH = null;

function openDetail(code, side) {
  var s = BY_CODE[code];
  if (!s) return;
  addRecent(code);
  var pr = MARKET.price, sc = MARKET.short, D = MARKET.criteria.avg_days;
  var pl = plan(s.p, pr, D, MARKET.long), ps = planShort(s.p, sc, D);
  var pickL = PICK_BY_CODE[code], pickS = SHORT_BY_CODE[code];
  if (pickL) pl = {entry: pickL.entryPrice, stop: pickL.stopPrice, target: pickL.targetPrice, rr: pickL.riskReward, swing: pl.swing, ok: true};
  if (pickS) ps = {entry: pickS.entryPrice, stop: pickS.stopPrice, target: pickS.targetPrice, rr: pickS.riskReward, swing: ps.swing, ok: true};
  CH = {s: s, plans: {long: pl, short: ps}, picks: {long: pickL, short: pickS}, lv: levels(s.p), pv: pivots(s.p), N: Math.min(90, s.p.c.length), e: null, cross: null,
        show: {ma5: true, ma10: true, ma20: true, ma60: true, ma120: false, lv: true, plan: true, pv: false, auto: true}};
  setSide(side || (pickS && !pickL ? "short" : "long"));
}

function setSide(side) {
  CH.side = side; CH.plan = CH.plans[side]; CH.pick = CH.picks[side];
  buildOverlay();
}

function chip(label, on, fn) { return h("button", {class: "chip btn" + (on ? " on" : ""), onclick: fn}, label); }

function buildOverlay() {
  if (overlay) overlay.remove();
  var s = CH.s, p = s.p, m = s.m;
  overlay = h("div", {class: "overlay"});
  var top = h("div", {class: "top"},
    h("button", {class: "btn", onclick: function () { overlay.remove(); overlay = null; document.body.style.overflow = ""; if (state.tab === "search") render(); }}, "← 返回"),
    h("b", {}, p.code + " " + p.name), h("span", {class: "tag"}, (p.sec || "") + " " + mktName(p.mkt)), lqSpan(p.code),
    CH.pick ? h("span", {class: "badge pick"}, (CH.side === "short" ? "今日做空候選 #" : "今日候選 #") + CH.pick.rank) : null,
    dispBadge(m), m.excluded ? h("span", {class: "badge"}, "排除名單：" + p.x.join("、")) : null,
    h("button", {class: "btn watch" + (isWatched(p.code) ? " on" : ""), onclick: function () { toggleWatch(p.code); try { if (window.Notification && Notification.permission === "default") Notification.requestPermission(); } catch (e) {} buildOverlay(); }},
      isWatched(p.code) ? "★ 已追蹤" : "☆ 追蹤"));
  overlay.appendChild(top);
  var bt = briefOf(m);
  if (bt.length) { overlay.appendChild(h("div", {class: "one small", style: "margin:6px 0 0"}, "💡 " + briefLine(m, bt))); overlay.appendChild(briefTags(bt)); }
  var tabs = h("div", {class: "chips compact", style: "gap:2px;margin:4px 0"});
  [30, 60, 90, 120].forEach(function (n) {
    if (n <= p.c.length || n === 30) tabs.appendChild(chip(n + "日", CH.N === Math.min(n, p.c.length), function () { CH.N = Math.min(n, p.c.length); CH.e = null; buildOverlay(); }));
  });
  overlay.appendChild(tabs);
  var markRow = h("div", {class: "chips compact", style: "gap:4px;margin:2px 0"});
  markRow.appendChild(chip("壓力/支撐", CH.show.lv, function () { CH.show.lv = !CH.show.lv; buildOverlay(); }));
  markRow.appendChild(chip("隔日樞紐", CH.show.pv, function () { CH.show.pv = !CH.show.pv; buildOverlay(); }));
  markRow.appendChild(chip("進出場", CH.show.plan, function () { CH.show.plan = !CH.show.plan; buildOverlay(); }));
  markRow.appendChild(chip("做多試算", CH.side === "long", function () { setSide("long"); }));
  markRow.appendChild(chip("做空試算", CH.side === "short", function () { setSide("short"); }));
  overlay.appendChild(markRow);
  var maLegend = h("div", {style: "font-size:11px;margin:2px 0;white-space:nowrap;overflow:hidden"});
  var lastI = p.c.length - 1;
  MA_PERIODS.forEach(function (n) {
    var v = p.ma[n] && p.ma[n][lastI];
    maLegend.appendChild(h("span", {style: "color:" + MA_COLORS[n] + ";margin-right:6px"}, "MA" + n + ":" + (v == null ? "—" : v.toFixed(v < 100 ? 2 : 1))));
  });
  overlay.appendChild(maLegend);
  overlay.appendChild(h("div", {class: "info", id: "info"}, " "));
  var cv = h("canvas", {id: "chart"});
  var cvWrap = h("div", {style: "position:relative"});
  cvWrap.appendChild(cv);
  var zcol = h("div", {style: "position:absolute;right:56px;bottom:20px;display:flex;flex-direction:row;gap:4px;z-index:3"});
  var zbtn = function (label, fn) { return h("button", {style: "width:30px;height:30px;border-radius:8px;border:1px solid var(--line);background:rgba(255,255,255,0.9);font-size:14px;line-height:1;cursor:pointer;padding:0", onclick: fn}, label); };
  zcol.appendChild(zbtn("＋", function () { zoomBy(0.75); }));
  zcol.appendChild(zbtn("－", function () { zoomBy(1.33); }));
  zcol.appendChild(h("button", {style: "width:30px;height:30px;border-radius:8px;border:1px solid var(--line);background:rgba(255,255,255,0.9);font-size:9px;line-height:1;cursor:pointer;padding:0", onclick: function () { CH.e = null; CH.N = Math.min(90, p.c.length); redrawChart(); }}, "重設"));
  cvWrap.appendChild(zcol);
  overlay.appendChild(cvWrap);
  var selBar = h("div", {style: "display:flex;flex-wrap:wrap;gap:2px 14px;padding:6px 2px;border-top:1px solid var(--line)"});
  var selTab = function (label, on, fn) {
    var b = h("button", {style: "background:none;border:none;font-size:14px;padding:4px 2px;color:" + (on ? "#f76707" : "#868e96") + ";font-weight:" + (on ? "700" : "400") + ";cursor:pointer", onclick: fn}, label);
    selBar.appendChild(b);
  };
  var maAll = MA_PERIODS.every(function (n) { return CH.show["ma" + n]; });
  selTab("MA", maAll, function () { var v = !maAll; MA_PERIODS.forEach(function (n) { CH.show["ma" + n] = v; }); buildOverlay(); });
  selTab("EMA", !!CH.show.ema, function () { CH.show.ema = !CH.show.ema; buildOverlay(); });
  selTab("BOLL", !!CH.show.bb, function () { CH.show.bb = !CH.show.bb; buildOverlay(); });
  selTab("趨勢線", !!CH.show.auto, function () { CH.show.auto = !CH.show.auto; buildOverlay(); });
  selTab("斐波", !!CH.show.fib, function () { CH.show.fib = !CH.show.fib; buildOverlay(); });
  selTab("SAR", !!CH.show.sar, function () { CH.show.sar = !CH.show.sar; buildOverlay(); });
  selBar.appendChild(h("span", {style: "color:var(--line)"}, "|"));
  OSC_DEFS.forEach(function (od) { selTab(od.name, !!(CH.show.osc && CH.show.osc[od.key]), function () { CH.show.osc = CH.show.osc || {}; CH.show.osc[od.key] = !CH.show.osc[od.key]; buildOverlay(); }); });
  selTab("清除", false, function () { CH.show.auto = false; CH.show.bb = false; CH.show.fib = false; CH.show.sar = false; CH.show.ema = false; CH.show.osc = {}; buildOverlay(); });
  overlay.appendChild(selBar);
  overlay.appendChild(detailTables());
  document.body.appendChild(overlay);
  document.body.style.overflow = "hidden";
  var pts = {}, g0 = null;
  var idxAt = function (clientX) {
    var r = cv.getBoundingClientRect(), n = chartEnd(), N = CH.N, bw = (r.width - 4 - 54) / N;
    return Math.max(n - N, Math.min(n - 1, n - N + Math.floor((clientX - r.left - 4) / bw)));
  };
  var count = function () { return Object.keys(pts).length; };
  var startGesture = function () {
    var ids = Object.keys(pts), r = cv.getBoundingClientRect();
    g0 = {N: CH.N, e: chartEnd(), bw: (r.width - 58) / CH.N, moved: false};
    if (ids.length === 1) g0.x = pts[ids[0]];
    else g0.d = Math.max(10, Math.abs(pts[ids[0]] - pts[ids[1]]));
  };
  cv.addEventListener("pointerdown", function (e) {
    pts[e.pointerId] = e.clientX;
    try { cv.setPointerCapture(e.pointerId); } catch (x) { /* ignore */ }
    startGesture();
    if (count() === 1) { CH.cross = idxAt(e.clientX); redrawChart(); }
  });
  cv.addEventListener("pointermove", function (e) {
    if (!(e.pointerId in pts)) { if (e.pointerType === "mouse") { CH.cross = idxAt(e.clientX); redrawChart(); } return; }
    pts[e.pointerId] = e.clientX;
    var ids = Object.keys(pts), len = p.c.length;
    if (ids.length >= 2 && g0 && g0.d) {
      var d = Math.max(10, Math.abs(pts[ids[0]] - pts[ids[1]]));
      CH.N = Math.max(15, Math.min(len, Math.round(g0.N * g0.d / d)));
      CH.e = Math.max(CH.N, Math.min(len, g0.e));
      CH.cross = Math.max(CH.e - CH.N, Math.min(CH.e - 1, CH.cross == null ? CH.e - 1 : CH.cross));
      redrawChart();
    } else if (g0 && g0.x != null) {
      var dx = e.clientX - g0.x;
      if (Math.abs(dx) > 8) g0.moved = true;
      if (g0.moved) {
        CH.e = Math.max(CH.N, Math.min(len, g0.e - Math.round(dx / g0.bw)));
        if (CH.e >= len) CH.e = null;
      }
      CH.cross = idxAt(e.clientX);
      redrawChart();
    }
  });
  var up = function (e) {
    delete pts[e.pointerId]; if (count()) startGesture(); else g0 = null; };
  cv.addEventListener("pointerup", up);
  cv.addEventListener("pointercancel", up);
  cv.addEventListener("wheel", function (e) { e.preventDefault(); zoomBy(e.deltaY > 0 ? 1.15 : 0.87); }, {passive: false});
  CH.cross = p.c.length - 1;
  requestAnimationFrame(redrawChart);
}


function drawUserLines(cv, S) {
  if (!S.geo) return;
  var p = S.s.p, geo = S.geo;
  var gx = function (k) { return geo.padL + (k - geo.s0 + 0.5) * geo.bw; };
  var gy = function (v) { return geo.padT + (geo.hi - v) / (geo.hi - geo.lo) * geo.priceH; };
  var g0 = cv.getContext("2d");
  g0.save();
  if (S.show.bb) {
    var bb = bollinger(p.c, 20, 2);
    [["up", "#f08c00", []], ["dn", "#f08c00", []], ["mid", "#868e96", [4, 3]]].forEach(function (cfg) {
      g0.strokeStyle = cfg[1]; g0.lineWidth = 1; g0.setLineDash(cfg[2]); g0.beginPath();
      var started = false;
      for (var i = geo.s0; i < geo.s0 + geo.N; i++) { var v = bb[cfg[0]][i]; if (v == null) continue; if (!started) { g0.moveTo(gx(i), gy(v)); started = true; } else g0.lineTo(gx(i), gy(v)); }
      g0.stroke(); g0.setLineDash([]);
    });
  }
  if (S.show.auto) {
    var at = autoTrend(p.c.slice(0, geo.s0 + geo.N));
    var drawFit = function (fit, pts, color) {
      if (!fit || !pts.length) return;
      g0.strokeStyle = color; g0.lineWidth = 1.8; g0.beginPath();
      g0.moveTo(gx(pts[0][0]), gy(fit.m * pts[0][0] + fit.b));
      g0.lineTo(gx(geo.s0 + geo.N - 1), gy(fit.m * (geo.s0 + geo.N - 1) + fit.b));
      g0.stroke();
    };
    drawFit(at.up, at.highs.slice(-3), "#e03131");
    drawFit(at.dn, at.lows.slice(-3), "#2b8a3e");
    if (at.triangle) {
      var lastI = geo.s0 + geo.N - 1, apexI = lastI + at.triangle.apexIn;
      var apexV = at.up.m * apexI + at.up.b;
      g0.setLineDash([4, 3]);
      g0.strokeStyle = "#e03131"; g0.beginPath(); g0.moveTo(gx(lastI), gy(at.up.m * lastI + at.up.b)); g0.lineTo(gx(apexI), gy(apexV)); g0.stroke();
      g0.strokeStyle = "#2b8a3e"; g0.beginPath(); g0.moveTo(gx(lastI), gy(at.dn.m * lastI + at.dn.b)); g0.lineTo(gx(apexI), gy(apexV)); g0.stroke();
      g0.strokeStyle = "#9775fa";
      g0.beginPath(); g0.moveTo(gx(apexI), gy(at.triangle.upTarget)); g0.lineTo(geo.W - 54, gy(at.triangle.upTarget)); g0.stroke();
      g0.beginPath(); g0.moveTo(gx(apexI), gy(at.triangle.dnTarget)); g0.lineTo(geo.W - 54, gy(at.triangle.dnTarget)); g0.stroke();
      g0.setLineDash([]);
      g0.fillStyle = "#9775fa"; g0.font = "bold 12px system-ui, sans-serif"; g0.textAlign = "left";
      g0.fillText("三角收斂：約 " + at.triangle.apexIn + " 日後收斂，突破 " + at.triangle.upTarget + "／跌破 " + at.triangle.dnTarget, geo.padL + 4, geo.padT + 10);
    }
  }
  if (S.show.fib) {
    var seg = p.c.slice(geo.s0, geo.s0 + geo.N);
    var hiI = geo.s0 + seg.indexOf(Math.max.apply(null, seg)), loI = geo.s0 + seg.indexOf(Math.min.apply(null, seg));
    var hiV = p.c[hiI], loV = p.c[loI], upTrend = hiI > loI;
    [["0.382", "#f08c00"], ["0.500", "#2b8a3e"], ["0.618", "#0ca678"]].forEach(function (cfg) {
      var r = parseFloat(cfg[0]), v = upTrend ? hiV - (hiV - loV) * r : loV + (hiV - loV) * r;
      g0.strokeStyle = cfg[1]; g0.lineWidth = 1; g0.beginPath(); g0.moveTo(geo.padL, gy(v)); g0.lineTo(geo.W - 54, gy(v)); g0.stroke();
      g0.font = "11px system-ui, sans-serif"; g0.textAlign = "left";
      var ftxt = cfg[0] + " " + v.toFixed(v < 100 ? 2 : 1), fw = g0.measureText(ftxt).width + 6;
      g0.fillStyle = "rgba(255,255,255,0.85)"; g0.fillRect(geo.padL + 2, gy(v) - 7, fw, 14);
      g0.fillStyle = cfg[1]; g0.fillText(ftxt, geo.padL + 5, gy(v) + 3);
    });
  }
  g0.restore();
}
function chartEnd() { var len = CH.s.p.c.length; return CH.e == null ? len : Math.min(CH.e, len); }

function zoomBy(f) {
  var len = CH.s.p.c.length, e = chartEnd();
  CH.N = Math.max(15, Math.min(len, Math.round(CH.N * f)));
  CH.e = Math.max(CH.N, Math.min(len, e));
  if (CH.e >= len) CH.e = null;
  redrawChart();
}

function redrawChart() {
  var cv = document.getElementById("chart");
  if (!cv || !CH) return;
  drawChart(cv, CH);

  drawUserLines(cv, CH);
  var p = CH.s.p, i = CH.cross == null ? chartEnd() - 1 : Math.max(0, Math.min(CH.cross, p.c.length - 1));
  var ma = MA_PERIODS.map(function (n) { return "MA" + n + " " + f2(p.ma[n][i]); }).join("　");
  var _pc = i > 0 ? p.c[i - 1] : p.c[i];
  var _cc = p.c[i] > _pc ? "#e03131" : p.c[i] < _pc ? "#2b8a3e" : "#868e96";
  document.getElementById("info").innerHTML = "<b style=\"color:#1971c2\">" + p.dates[i] + "</b>　開" + f2(p.o[i]) + " 高<span style=\"color:#e03131\">" + f2(p.h[i]) + "</span> 低<span style=\"color:#2b8a3e\">" + f2(p.l[i]) + "</span> 收<b style=\"color:" + _cc + "\">" + f2(p.c[i]) + "</b>　量" + fi(p.v[i]) + "張";
}

function css(name, d) {
  var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || d;
}


function emaArr(a, n) { var k = 2 / (n + 1), out = [], prev = null; for (var i = 0; i < a.length; i++) { prev = prev == null ? a[i] : a[i] * k + prev * (1 - k); out.push(prev); } return out; }
function rsiArr(c, n) { var out = new Array(c.length).fill(null), g = 0, l = 0; for (var i = 1; i < c.length; i++) { var d = c[i] - c[i - 1]; if (i <= n) { g += Math.max(d, 0); l += Math.max(-d, 0); if (i === n) { g /= n; l /= n; out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); } } else { g = (g * (n - 1) + Math.max(d, 0)) / n; l = (l * (n - 1) + Math.max(-d, 0)) / n; out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); } } return out; }
function kdArr(p, n) { var K = new Array(p.c.length).fill(null), D = new Array(p.c.length).fill(null), k = 50, d = 50; for (var i = 0; i < p.c.length; i++) { if (i < n - 1) continue; var hh = -Infinity, ll = Infinity; for (var j = i - n + 1; j <= i; j++) { hh = Math.max(hh, p.h[j]); ll = Math.min(ll, p.l[j]); } var rsv = hh === ll ? 50 : (p.c[i] - ll) / (hh - ll) * 100; k = k * 2 / 3 + rsv / 3; d = d * 2 / 3 + k / 3; K[i] = k; D[i] = d; } return {K: K, D: D}; }
function macdArr(c) { var e12 = emaArr(c, 12), e26 = emaArr(c, 26), dif = c.map(function (_, i) { return e12[i] - e26[i]; }), dea = emaArr(dif, 9), hist = dif.map(function (v, i) { return (v - dea[i]) * 2; }); return {dif: dif, dea: dea, hist: hist}; }
function cciArr(p, n) { var out = new Array(p.c.length).fill(null); for (var i = n - 1; i < p.c.length; i++) { var tp = [], s = 0, j; for (j = i - n + 1; j <= i; j++) { var v = (p.h[j] + p.l[j] + p.c[j]) / 3; tp.push(v); s += v; } var m = s / n, md = 0; tp.forEach(function (v) { md += Math.abs(v - m); }); md /= n; out[i] = md === 0 ? 0 : (tp[n - 1] - m) / (0.015 * md); } return out; }
function wrArr(p, n) { var out = new Array(p.c.length).fill(null); for (var i = n - 1; i < p.c.length; i++) { var hh = -Infinity, ll = Infinity; for (var j = i - n + 1; j <= i; j++) { hh = Math.max(hh, p.h[j]); ll = Math.min(ll, p.l[j]); } out[i] = hh === ll ? -50 : (hh - p.c[i]) / (hh - ll) * -100; } return out; }
function biasArr(c, n) { var out = new Array(c.length).fill(null); for (var i = n - 1; i < c.length; i++) { var s = 0; for (var j = i - n + 1; j <= i; j++) s += c[j]; var m = s / n; out[i] = (c[i] - m) / m * 100; } return out; }
function sarArr(p) { var out = new Array(p.c.length).fill(null); if (p.c.length < 3) return out; var up = p.c[1] >= p.c[0], sar = up ? p.l[0] : p.h[0], ep = up ? p.h[0] : p.l[0], af = 0.02; for (var i = 1; i < p.c.length; i++) { sar = sar + af * (ep - sar); if (up) { sar = Math.min(sar, p.l[i - 1], i > 1 ? p.l[i - 2] : p.l[i - 1]); if (p.l[i] < sar) { up = false; sar = ep; ep = p.l[i]; af = 0.02; } else if (p.h[i] > ep) { ep = p.h[i]; af = Math.min(af + 0.02, 0.2); } } else { sar = Math.max(sar, p.h[i - 1], i > 1 ? p.h[i - 2] : p.h[i - 1]); if (p.h[i] > sar) { up = true; sar = ep; ep = p.h[i]; af = 0.02; } else if (p.l[i] < ep) { ep = p.l[i]; af = Math.min(af + 0.02, 0.2); } } out[i] = sar; } return out; }
var OSC_DEFS = [
  {key: "rsi", name: "RSI", title: "RSI(14)", lines: function (p) { return [{v: rsiArr(p.c, 14), c: "#9775fa", t: "RSI14"}]; }, refs: [30, 70]},
  {key: "kd", name: "KDJ", title: "KDJ(9,3,3)", lines: function (p) { var kd = kdArr(p, 9); var J = kd.K.map(function (k, i) { return k == null ? null : 3 * k - 2 * kd.D[i]; }); return [{v: kd.K, c: "#f08c00", t: "K"}, {v: kd.D, c: "#1c7ed6", t: "D"}, {v: J, c: "#e64980", t: "J"}]; }, refs: [20, 50, 80]},
  {key: "macd", name: "MACD", title: "MACD(12,26,9)", lines: function (p) { var m = macdArr(p.c); return [{v: m.dif, c: "#1c7ed6", t: "DIF"}, {v: m.dea, c: "#f08c00", t: "DEA"}]; }, bars: function (p) { return macdArr(p.c).hist; }, refs: [0]},
  {key: "cci", name: "CCI", title: "CCI(20)", lines: function (p) { return [{v: cciArr(p, 20), c: "#0ca678", t: "CCI20"}]; }, refs: [-100, 100]},
  {key: "wr", name: "威廉", title: "W%R(14)", lines: function (p) { return [{v: wrArr(p, 14), c: "#e64980", t: "W%R14"}]; }, refs: [-80, -20]},
  {key: "bias", name: "乖離", title: "BIAS", lines: function (p) { return [{v: biasArr(p.c, 10), c: "#1c7ed6", t: "BIAS10"}, {v: biasArr(p.c, 20), c: "#f08c00", t: "BIAS20"}]; }, refs: [0]}
];
function drawChart(cv, S) {
  var oscActive = (typeof OSC_DEFS !== "undefined" && S.show) ? OSC_DEFS.filter(function (od) { return S.show.osc && S.show.osc[od.key]; }) : [];
  cv.style.height = (340 + oscActive.length * 62) + "px";
  var dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
  if (!W || !H) return;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  var g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  var fg = css("--fg", "#222"), mute = css("--mute", "#888"), line = css("--grid", "#8884"), up = css("--up", "#e03131"), down = css("--down", "#2b8a3e");
  var p = S.s.p, nAll = p.c.length, N = Math.min(S.N, nAll), n = Math.min(S.e == null ? nAll : S.e, nAll), s0 = Math.max(0, n - N), i;
  N = n - s0;
  var padL = 4, padR = 54, padT = 8, padB = 18, gap = 6;
  var oscH = oscActive.length * 62;
  var plotW = W - padL - padR, volH = Math.round((H - padT - padB - oscH) * 0.2), priceH = H - padT - padB - oscH - volH - gap;
  var lo = Infinity, hi = -Infinity;
  for (i = s0; i < n; i++) { if (p.l[i] < lo) lo = p.l[i]; if (p.h[i] > hi) hi = p.h[i]; }
  var pl = S.show.plan && S.plan ? [S.plan.entry, S.plan.stop, S.plan.target] : [];
  pl.forEach(function (v) { if (v < lo) lo = v; if (v > hi) hi = v; });
  var pad = (hi - lo) * 0.015 || hi * 0.01; lo -= pad; hi += pad;
  var y = function (v) { return padT + (hi - v) / (hi - lo) * priceH; };
  var bw = plotW / N, x = function (k) { return padL + (k - s0 + 0.5) * bw; };
  S.geo = {s0: s0, N: N, lo: lo, hi: hi, padL: padL, padT: padT, priceH: priceH, bw: bw, W: W, H: H};
  g.font = "11px system-ui, sans-serif"; g.textBaseline = "middle";
  // 格線與價格軸
  g.lineWidth = 1; g.strokeStyle = line; g.fillStyle = mute; g.textAlign = "left";
  for (i = 0; i <= 4; i++) {
    var v = lo + (hi - lo) * i / 4, yy = Math.round(y(v)) + 0.5;
    g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke();
    g.fillText(v.toFixed(v < 100 ? 2 : 1), W - padR + 4, yy);
  }
  // 日期軸
  g.textAlign = "center";
  for (i = 0; i < 5; i++) {
    var k = s0 + Math.round((N - 1) * i / 4), d = p.dates[k] || "";
    g.fillText(d.slice(5), Math.min(Math.max(x(k), 24), W - padR - 20), H - padB / 2 + 2);
  }
  // 成交量
  var vmax = 1;
  for (i = s0; i < n; i++) if (p.v[i] > vmax) vmax = p.v[i];
  var vy0 = padT + priceH + gap + volH;
  for (i = s0; i < n; i++) {
    var upd = p.c[i] >= p.o[i];
    g.fillStyle = upd ? up : down; g.globalAlpha = 0.55;
    var vh = p.v[i] / vmax * volH;
    g.fillRect(x(i) - bw * 0.35, vy0 - vh, Math.max(1, bw * 0.7), vh);
  }
  g.globalAlpha = 1;
  // K線
  for (i = s0; i < n; i++) {
    var isUp = p.c[i] >= p.o[i], col = isUp ? up : down, cx = x(i);
    g.strokeStyle = col; g.fillStyle = col;
    g.beginPath(); g.moveTo(cx, y(p.h[i])); g.lineTo(cx, y(p.l[i])); g.stroke();
    var top = y(Math.max(p.o[i], p.c[i])), bot = y(Math.min(p.o[i], p.c[i]));
    g.fillRect(cx - Math.max(1, bw * 0.32), top, Math.max(2, bw * 0.64), Math.max(1, bot - top));
  }
  // 均線
  g.lineWidth = 1.4;
  MA_PERIODS.forEach(function (per) {
    if (!S.show["ma" + per]) return;
    g.strokeStyle = MA_COLORS[per]; g.beginPath();
    var started = false;
    for (var j = s0; j < n; j++) {
      var val = p.ma[per][j];
      if (val == null) continue;
      if (!started) { g.moveTo(x(j), y(val)); started = true; } else g.lineTo(x(j), y(val));
    }
    g.stroke();
  });
  // 水平線（壓力／支撐／進出場）
  var hline = function (val, color, label, dash) {
    if (val < lo || val > hi) return;
    var yy = Math.round(y(val)) + 0.5;
    g.save(); g.strokeStyle = color; g.lineWidth = 1.2; g.setLineDash(dash || []);
    g.beginPath(); g.moveTo(padL, yy); g.lineTo(W - padR, yy); g.stroke(); g.restore();
    labels.push({y: yy, color: color, txt: label + " " + val.toFixed(val < 100 ? 2 : 1)});
  };
  var labels = [];
  if (S.show.lv) {
    S.lv.res.forEach(function (l) { hline(l.price, "#c2255c", "壓", [5, 4]); });
    S.lv.sup.forEach(function (l) { hline(l.price, "#0b7285", "撐", [5, 4]); });
  }
  if (S.show.pv && S.pv) {
    hline(S.pv.R2, "#e8590c", "R2", [2, 3]); hline(S.pv.R1, "#e8590c", "R1", [2, 3]); hline(S.pv.P, "#868e96", "P", [2, 3]);
    hline(S.pv.S1, "#1098ad", "S1", [2, 3]); hline(S.pv.S2, "#1098ad", "S2", [2, 3]);
  }
  if (S.show.plan && S.plan) {
    hline(S.plan.target, "#e03131", "標"); hline(S.plan.entry, css("--en", "#1971c2"), "進"); hline(S.plan.stop, "#2b8a3e", "損");
  }
  // 右側標籤：由上往下排開，避免互相遮住
  labels.sort(function (a, b) { return a.y - b.y; });
  var minGap = 15, ly = -1e9;
  labels.forEach(function (l) { l.ly = Math.max(l.y, ly + minGap); ly = l.ly; });
  var over = ly - (padT + priceH);
  if (over > 0) { for (var q = labels.length - 1, lim = padT + priceH; q >= 0; q--) { if (labels[q].ly > lim) labels[q].ly = lim; lim = labels[q].ly - minGap; } }
  g.textAlign = "left";
  labels.forEach(function (l) {
    var tw = g.measureText(l.txt).width + 4;
    if (Math.abs(l.ly - l.y) > 1) { g.save(); g.strokeStyle = l.color; g.lineWidth = 1; g.beginPath(); g.moveTo(W - padR - 6, l.y); g.lineTo(W - padR + 1, l.ly); g.stroke(); g.restore(); }
    g.fillStyle = l.color; g.fillRect(W - padR + 1, l.ly - 7, Math.min(tw, padR - 1), 14);
    g.fillStyle = "#fff"; g.fillText(l.txt, W - padR + 3, l.ly);
  });
 if (S.show.ema) {
    [[12, "#f08c00"], [26, "#1c7ed6"]].forEach(function (cfg) {
      var ev = emaArr(p.c, cfg[0]);
      g.strokeStyle = cfg[1]; g.lineWidth = 1.2; g.beginPath(); var started = false;
      for (i = s0; i < n; i++) { if (!started) { g.moveTo(x(i), y(ev[i])); started = true; } else g.lineTo(x(i), y(ev[i])); }
      g.stroke();
    });
  }
  if (S.show.sar) {
    var sar = sarArr(p);
    g.fillStyle = "#9775fa";
    for (i = s0; i < n; i++) { if (sar[i] == null) continue; g.beginPath(); g.arc(x(i), y(sar[i]), 1.6, 0, 7); g.fill(); }
  }
  oscActive.forEach(function (od, pi) {
    var top = padT + priceH + gap + volH + 4 + pi * 62, ph = 54;
    var lines = od.lines(p), bars = od.bars ? od.bars(p) : null;
    var mn = Infinity, mx = -Infinity;
    lines.forEach(function (ln) { for (var i2 = s0; i2 < n; i2++) { var v = ln.v[i2]; if (v != null) { mn = Math.min(mn, v); mx = Math.max(mx, v); } } });
    if (bars) for (var i3 = s0; i3 < n; i3++) { mn = Math.min(mn, bars[i3]); mx = Math.max(mx, bars[i3]); }
    (od.refs || []).forEach(function (r) { mn = Math.min(mn, r); mx = Math.max(mx, r); });
    if (mx <= mn) { mx = mn + 1; }
    var oy = function (v) { return top + 14 + (mx - v) / (mx - mn) * (ph - 14); };
    g.strokeStyle = line; g.lineWidth = 1; g.beginPath(); g.moveTo(padL, top); g.lineTo(W - padR, top); g.stroke();
    (od.refs || []).forEach(function (r) { g.strokeStyle = "#868e96"; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(padL, oy(r)); g.lineTo(W - padR, oy(r)); g.stroke(); g.setLineDash([]); });
    if (bars) for (var i4 = s0; i4 < n; i4++) { g.fillStyle = bars[i4] >= 0 ? up : down; g.globalAlpha = 0.6; g.fillRect(x(i4) - bw * 0.3, Math.min(oy(bars[i4]), oy(0)), Math.max(1, bw * 0.6), Math.abs(oy(bars[i4]) - oy(0))); }
    g.globalAlpha = 1;
    lines.forEach(function (ln) {
      g.strokeStyle = ln.c; g.lineWidth = 1.4; g.beginPath(); var started = false;
      for (var i5 = s0; i5 < n; i5++) { var v = ln.v[i5]; if (v == null) continue; if (!started) { g.moveTo(x(i5), oy(v)); started = true; } else g.lineTo(x(i5), oy(v)); }
      g.stroke();
    });
    g.fillStyle = "rgba(255,255,255,0.85)"; g.fillRect(padL + 2, top + 1, W - padR - padL - 4, 14);
    g.font = "bold 11px system-ui, sans-serif"; g.textAlign = "left";
    var hx = padL + 4;
    g.fillStyle = fg; g.fillText(od.title || od.name, hx, top + 11); hx += g.measureText(od.title || od.name).width + 8;
    lines.forEach(function (ln) { var v = ln.v[n - 1]; var txt = ln.t + ":" + (v == null ? "—" : v.toFixed(1)); g.fillStyle = ln.c; g.fillText(txt, hx, top + 11); hx += g.measureText(txt).width + 8; });
    if (bars) { var bv = bars[n - 1]; g.fillStyle = "#e64980"; g.fillText("MACD:" + (bv == null ? "—" : bv.toFixed(1)), hx, top + 11); }
  });
  // 十字線
  if (S.cross != null && S.cross >= s0 && S.cross < n) {
    var cxl = Math.round(x(S.cross)) + 0.5;
    g.save(); g.strokeStyle = mute; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(cxl, padT); g.lineTo(cxl, vy0); g.stroke(); g.restore();
  }
}
function detailTables() {
  var s = CH.s, m = s.m, p = s.p, pl = CH.plan, lv = CH.lv, pr = MARKET.price;
  var box = h("div", {class: "detail"});
  var kv = function (title, rows) {
    var t = h("table", {class: "kv"});
    rows.forEach(function (r) { t.appendChild(h("tr", {}, h("td", {}, r[0]), h("td", {class: r[2] || ""}, r[1]))); });
    return h("div", {class: "blk"}, h("h3", {}, title), t);
  };
  var dist = function (v) { return v == null ? "—" : fp((v / m.close - 1) * 100); };
  var isS = CH.side === "short", rrMin = isS ? MARKET.short.rr_min : pr.rr_min, pv = CH.pv;
  var dd = md(p.dates[p.dates.length - 1]), nl = nearestLevel(pl, pv, lv, isS);
  var nxt = (MARKET.dates && PICKS && PICKS.tradeDate && PICKS.tradeDate > p.dates[p.dates.length - 1]) ? md(PICKS.tradeDate) : "下一交易日";
  // 隔日關鍵價位（樞紐）：收盤後就重算
  if (pv) box.appendChild(kv("隔日關鍵價位（" + dd + " 收盤後計算，" + nxt + " 用）", [
    ["R2 第二壓力", f2(pv.R2) + "　" + dist(pv.R2), "up"], ["R1 第一壓力", f2(pv.R1) + "　" + dist(pv.R1), "up"],
    ["P 樞紐（多空分界）", f2(pv.P) + "　" + dist(pv.P)],
    ["S1 第一支撐", f2(pv.S1) + "　" + dist(pv.S1), "down"], ["S2 第二支撐", f2(pv.S2) + "　" + dist(pv.S2), "down"]]));
  box.appendChild(kv((isS ? "做空" : "做多") + (CH.pick ? "進場條件（今日候選）" : "進場條件（依 " + dd + " 收盤試算，非候選）"), [
    [isS ? "進場價（" + dd + " 低點下方一檔，先賣）" : "進場價（" + dd + " 高點上方一檔）", f2(pl.entry), "en"], ["停損價", f2(pl.stop), isS ? "up" : "down"], ["目標價", f2(pl.target), isS ? "down" : "up"],
    [isS ? "參考目標（進場下方最近支撐）" : "參考目標（進場上方最近壓力）", nl ? f2(nl[1]) + "（" + nl[0] + "，距進場 " + fp((nl[1] / pl.entry - 1) * 100) + "）" : "—", isS ? "down" : "up"],
    ["風報比", f2(pl.rr) + (pl.rr != null && pl.rr >= rrMin ? "　達標" : "　未達 " + rrMin)],
    ["量能倍數", f2(m.volRatio) + " 倍"], ["成交金額", f2(m.turnover) + " 億"], ["前5日平均振幅", f2(m.amp5) + " %"],
    ["外資 / 投信買賣超", (p.f == null ? "—" : fi(p.f)) + " / " + (p.i == null ? "—" : fi(p.i)) + " 張"]]));
  var e = p.e || {}, nz = function (v, u, fn) { return v == null ? "—" : (fn || f2)(v) + (u || ""); };
  var dtTxt = e.dt == null ? "—" : !e.dt ? "否" : e.dts ? "可（暫停先賣後買）" : "可";
  box.appendChild(kv("籌碼與基本面", [
    ["股本 / 可現股當沖", nz(e.cap, " 億") + " / " + dtTxt],
    ["千張大戶持股（週增減）", nz(e.big, "%") + "（" + nz(e.bigChg, " 百分點") + "）", cls(e.bigChg)],
    ["股東人數（週增減）", nz(e.holders, " 人", fi) + "（" + nz(e.holdersChg, "%") + "）"],
    ["外資 / 投信 近5日", nz(e.f5, " 張", fi) + " / " + nz(e.i5, " 張", fi)],
    ["外資 / 投信 連買賣", nz(e.fDays, " 天", fi) + " / " + nz(e.iDays, " 天", fi)],
    ["融資餘額（增減）", nz(e.mg, " 張", fi) + "（" + nz(e.mgChg, "", fi) + "）", cls(e.mgChg)],
    ["融券餘額（增減）／券資比", nz(e.ss, " 張", fi) + "（" + nz(e.ssChg, "", fi) + "）／" + nz(e.msr, "%")],
    ["MACD DIF / 訊號 / 柱", nz(m.macdDif) + " / " + nz(m.macdDea) + " / " + nz(m.macdOsc), cls(m.macdOsc)],
    ["KD（K / D）/ RSI14", nz(m.k9) + " / " + nz(m.d9) + " / " + nz(m.rsi14)],
    ["本益比 / 淨值比 / 殖利率", nz(e.pe) + " / " + nz(e.pb) + " / " + nz(e.dy, "%")],
    ["最近一季 EPS", nz(e.eps, " 元") + ((MARKET.asof || {}).eps ? "（" + MARKET.asof.eps + "）" : "")],
    ["月營收（年增 / 月增）", nz(e.rev, " 億") + "（" + nz(e.revYoY, "%") + " / " + nz(e.revMoM, "%") + "）", cls(e.revYoY)]]));
  if (CH.pick) box.appendChild(h("p", {class: "note"}, CH.pick.reason + (CH.pick.tags && CH.pick.tags.length ? "　［" + CH.pick.tags.join("、") + "］" : "")));
  var resRows = lv.res.length ? lv.res.map(function (l) { return ["壓力 " + l.price.toFixed(2), "距現價 " + fp((l.price / m.close - 1) * 100) + "　（碰觸 " + l.n + " 次）", "up"]; }) : [["壓力", "近60日無更高的轉折高點"]];
  var supRows = lv.sup.length ? lv.sup.map(function (l) { return ["支撐 " + l.price.toFixed(2), "距現價 " + fp((l.price / m.close - 1) * 100) + "　（碰觸 " + l.n + " 次）", "down"]; }) : [["支撐", "近60日無更低的轉折低點"]];
  box.appendChild(kv("壓力位與支撐點", resRows.concat(supRows).concat([
    ["20日高 / 低", f2(m.high20) + " / " + f2(m.low20)], ["60日高 / 低", f2(m.high60) + " / " + f2(m.low60)]])));
  box.appendChild(kv("均線", [["收盤", f2(m.close) + "（" + fp(m.chg) + "）", cls(m.chg)]].concat(MA_PERIODS.map(function (n) {
    return ["MA" + n, f2(m["ma" + n]) + "　" + (m["ma" + n] == null ? "" : "收盤相對 " + fp((m.close / m["ma" + n] - 1) * 100))]; }))
    .concat([["多頭排列（5>10>20>60）", m.bull == null ? "資料不足" : m.bull ? "是" : "否"]])));
  if (isS) box.appendChild(h("p", {class: "note"}, "做空：進場＝昨低下方一檔（先賣後買）；停損＝昨高上方一檔（落在進場價 +" + Math.round((MARKET.short.high_stop_band[0] - 1) * 100) + "%～+" + Math.round((MARKET.short.high_stop_band[1] - 1) * 100) +
    "% 內才採用），否則進場價 +" + (MARKET.short.stop_pct * 100) + "%；目標＝前波低點，限制在進場價 -" + (MARKET.short.target_min_pct * 100) + "%～-" + (MARKET.short.target_max_pct * 100) + "%。請先確認該檔可現股當沖先賣後買（平盤以下限制、融券／借券），這裡沒有檢查。"));
  var og = (MARKET.long || {}).open_gap;
  box.appendChild(h("p", {class: "note"}, (pr.stop_amp ? "進場＝昨高上方一檔；停損＝進場價 − " + pr.stop_amp + " × 前5日平均振幅；目標＝進場價 + " + pr.target_amp + " × 前5日平均振幅（不超過漲停）" +
    (og ? "；開盤價需在昨收 " + (og[0] >= 0 ? "+" : "") + og[0] + "%～+" + og[1] + "% 之間才做，開太高或開低都不進場" : "") :
    "進場＝昨高上方一檔；停損＝昨低下方一檔（落在進場價 -" + Math.round((1 - pr.low_stop_band[1]) * 100) + "%～-" + Math.round((1 - pr.low_stop_band[0]) * 100) +
    "% 內才採用），否則進場價 -" + (pr.stop_pct * 100) + "%；目標＝前波高點，限制在進場價 +" + (pr.target_min_pct * 100) + "%～+" + (pr.target_max_pct * 100) + "%") +
    "。壓力／支撐＝近60日轉折高低點（左右各3根K線）合併 1.2% 內的價位。隔日樞紐用最新一日高低收計算（P＝(高+低+收)/3，R1＝2P−低，S1＝2P−高，R2／S2＝P±(高−低)），每天收盤資料進來後自動重算。僅依公開資料與固定規則計算，不是投資建議，未使用今日試撮價。"));
  return box;
}

init();
})(typeof window !== "undefined" ? window : globalThis);
'''
