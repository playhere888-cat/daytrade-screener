"""條件查詢用的附加資料：估值、股本、當沖、資券、千張大戶、月營收、EPS。

每個來源獨立一個步驟，失敗只會讓那一類條件沒有資料，不影響選股與推播。
結果存在 data/extra.json；千張大戶另外保留近幾週到 data/tdcc.json，用來算週變化。
"""
import csv
import io
import json
import os
import re
from datetime import datetime

from .debug import TZ, StepError, die
from .sources import fetch_first, http_get, num, resolve, roc_date

EXTRA_PATH = os.path.join("data", "extra.json")
TDCC_PATH = os.path.join("data", "tdcc.json")
TDCC_KEEP = 8  # 週

# 每個來源：endpoints 的 key、欄位別名（第一個對得上的就用）
SOURCES = {
    "val": [("twse_valuation", {"code": ["Code"], "pe": ["PEratio"], "pb": ["PBratio"], "dy": ["DividendYield"], "date": ["Date"]}),
            ("tpex_valuation", {"code": ["SecuritiesCompanyCode"], "pe": ["PriceEarningRatio"], "pb": ["PriceBookRatio"],
                                "dy": ["YieldRatio"], "date": ["Date"]})],
    "margin": [("twse_margin", {"code": ["股票代號", "Code"], "mg": ["融資今日餘額"], "mg0": ["融資前日餘額"],
                                "ss": ["融券今日餘額"], "ss0": ["融券前日餘額"]}),
               ("tpex_margin", {"code": ["SecuritiesCompanyCode"], "mg": ["MarginPurchaseBalance"], "mg0": ["MarginPurchaseBalancePreviousDay"],
                                "ss": ["ShortSaleBalance"], "ss0": ["ShortSaleBalancePreviousDay"], "date": ["Date"]})],
    "daytrade": [("twse_daytrade", {"code": ["Code", "證券代號"], "susp": ["Suspension", "暫停現股賣出後現款買進當沖註記"], "date": ["Date", "資料日期"]}),
                 ("tpex_daytrade", {"code": ["證券代號", "Code", "SecuritiesCompanyCode"], "susp": ["暫停現股賣出後現款買進當沖註記", "Suspension"],
                                    "date": ["資料日期", "Date"]})],
    "revenue": [(k, {"code": ["公司代號", "SecuritiesCompanyCode"], "ym": ["資料年月"], "rev": ["營業收入-當月營收"],
                     "mom": ["營業收入-上月比較增減(%)"], "yoy": ["營業收入-去年同月增減(%)"], "cyoy": ["累計營業收入-前期比較增減(%)"]})
                for k in ("twse_revenue", "tpex_revenue")],
    "eps": [(k, {"code": ["公司代號", "SecuritiesCompanyCode"], "y": ["年度", "Year"], "q": ["季別"], "eps": ["基本每股盈餘(元)", "基本每股盈餘"]})
            for k in ("twse_eps", "tpex_eps")],
    "capital": [(k, {"code": ["公司代號", "SecuritiesCompanyCode"], "cap": ["實收資本額", "Paidin.Capital.NTDollars"],
                     "par": ["普通股每股面額", "ParValueOfCommonStock"]})
                for k in ("twse_sector", "tpex_sector")],
}


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _rows(run, cfg, key, aliases):
    """抓一個來源 → [{欄位: 值}]（已依別名改成統一欄位名）。失敗回 None。"""
    out = None
    with run.step(f"extra:{key}") as st:
        if not cfg["endpoints"].get(key):
            st.warn(f"config.endpoints.{key} 沒有設定網址，這類條件會沒有資料")
            return None
        rows, _, _ = fetch_first(st, cfg, key)
        keys = list(rows[0].keys())
        m = {c: resolve(st, keys, a, c) for c, a in aliases.items()}
        st.info("欄位對應", m)
        if not m["code"]:
            die(st, f"找不到代號欄位；實際欄位: {keys}", "把實際欄位名加進 dt/extra.py 的 SOURCES")
        out = [{c: r.get(k) for c, k in m.items() if k} for r in rows]
        dates = sorted({roc_date(r["date"]) for r in out[:50] if r.get("date")} - {None})
        if dates:
            st.info("資料日期", dates)
        st.info("筆數", len(out))
    return out


def _date_of(rows):
    ds = sorted({roc_date(r.get("date")) for r in (rows or [])[:50] if r.get("date")} - {None})
    return ds[-1] if ds else None


def fetch_tdcc(run, cfg):
    """集保股權分散表（每週）：千張大戶（分級 15）持股比例、總股東人數（分級 17）。"""
    res = None
    with run.step("extra:tdcc") as st:
        urls = cfg["endpoints"].get("tdcc") or []
        if not urls:
            st.warn("config.endpoints.tdcc 沒有設定網址")
            return None
        text = http_get(st, urls[0], cfg).decode("utf-8-sig", errors="replace")
        rd = csv.reader(io.StringIO(text))
        head = next(rd, [])
        st.info("實際欄位", head)
        if len(head) < 6 or "持股分級" not in "".join(head):
            die(st, f"集保 CSV 格式不符，開頭={text[:120]!r}", "看 debug/raw；集保網址或格式可能改了")
        date, big, holders = None, {}, {}
        for r in rd:
            if len(r) < 6:
                continue
            code = r[1].strip()
            if not (len(code) == 4 and code.isdigit()):
                continue
            date = date or roc_date(r[0])
            lvl = r[2].strip()
            if lvl == "15":
                big[code] = num(r[5]) or 0.0
            elif lvl == "17":
                holders[code] = int(num(r[3]) or 0)
        st.info("資料日期", date)
        st.info("檔數", len(big))
        if not big:
            die(st, "集保資料解析後 0 檔")
        if not date:
            die(st, "集保資料日期欄位看不懂，無法排週次", "看 debug/raw 的第一欄日期格式，roc_date 可能要補格式")
        res = {"date": date, "big": big, "holders": holders}
    return res


def fetch_extra(run, cfg):
    """抓全部附加資料並存檔；回傳 {code: {...}} 與各來源資料日期。"""
    per, asof = {}, {}

    def put(code, **kv):
        code = str(code or "").strip()
        if len(code) == 4 and code.isdigit():
            per.setdefault(code, {}).update({k: v for k, v in kv.items() if v is not None})

    for key, al in SOURCES["val"]:
        rows = _rows(run, cfg, key, al)
        for r in rows or []:
            put(r["code"], pe=num(r.get("pe")) or None, pb=num(r.get("pb")) or None, dy=num(r.get("dy")))  # 本益比 0＝虧損，當成沒有
        asof["val"] = asof.get("val") or _date_of(rows)
    for key, al in SOURCES["margin"]:
        rows = _rows(run, cfg, key, al)
        for r in rows or []:
            mg, mg0, ss, ss0 = (num(r.get(k)) for k in ("mg", "mg0", "ss", "ss0"))
            if mg is not None:  # 融券空白＝0（例如停券期間，註記 X）
                ss, ss0 = ss or 0.0, ss0 or 0.0
            put(r["code"], mg=mg, mgChg=None if mg is None or mg0 is None else mg - mg0,
                ss=ss, ssChg=None if ss is None or ss0 is None else ss - ss0,
                msr=round(ss / mg * 100, 2) if mg and ss is not None else None)
        asof["margin"] = asof.get("margin") or _date_of(rows)
    dt_seen = False
    for key, al in SOURCES["daytrade"]:
        rows = _rows(run, cfg, key, al)
        if rows:
            dt_seen = True
        for r in rows or []:
            put(r["code"], dt=True, dts=bool(str(r.get("susp") or "").strip()))
        asof["daytrade"] = asof.get("daytrade") or _date_of(rows)
    for key, al in SOURCES["revenue"]:
        rows = _rows(run, cfg, key, al)
        for r in rows or []:
            rev = num(r.get("rev"))
            put(r["code"], rev=round(rev / 1e5, 2) if rev else None, revMoM=_f(r.get("mom")), revYoY=_f(r.get("yoy")),
                revCumYoY=_f(r.get("cyoy")))
        ym = next((r.get("ym") for r in rows or [] if r.get("ym")), None)
        if ym and not asof.get("revenue"):
            asof["revenue"] = f"{int(str(ym)[:-2]) + 1911}-{str(ym)[-2:]}"
    for key, al in SOURCES["eps"]:
        rows = _rows(run, cfg, key, al)
        for r in rows or []:
            put(r["code"], eps=_f(r.get("eps")))
        r0 = next((r for r in rows or [] if r.get("y")), None)
        if r0 and not asof.get("eps"):
            asof["eps"] = f"{int(r0['y']) + 1911}Q{r0.get('q', '?')}"
    for key, al in SOURCES["capital"]:
        rows = _rows(run, cfg, key, al)
        for r in rows or []:
            cap = num(r.get("cap"))
            m = re.search(r"([0-9.]+)\s*元", str(r.get("par") or ""))
            par = float(m.group(1)) if m and float(m.group(1)) > 0 else 10.0
            # 股本（億元）與發行張數（算週轉率用；實收資本額含特別股，週轉率會略為低估）
            put(r["code"], cap=round(cap / 1e8, 2) if cap else None, sh=round(cap / par / 1000) if cap else None)
    td = fetch_tdcc(run, cfg)
    if td:
        hist = _load(TDCC_PATH, {"weeks": []})
        weeks = [w for w in hist["weeks"] if w.get("date") and w["date"] != td["date"]] + [td]
        weeks = sorted(weeks, key=lambda w: w["date"])[-TDCC_KEEP:]
        os.makedirs("data", exist_ok=True)
        with open(TDCC_PATH, "w", encoding="utf-8") as f:
            json.dump({"weeks": weeks}, f, ensure_ascii=False, separators=(",", ":"))
        prev = weeks[-2] if len(weeks) >= 2 else None
        for code, pct in td["big"].items():
            h = td["holders"].get(code)
            kv = {"big": pct, "holders": h}
            if prev and code in prev["big"]:
                kv["bigChg"] = round(pct - prev["big"][code], 2)
                ph = prev["holders"].get(code)
                if ph and h:
                    kv["holdersChg"] = round((h / ph - 1) * 100, 2)
            put(code, **kv)
        asof["tdcc"] = td["date"]
        asof["tdccPrev"] = prev["date"] if prev else None
    if dt_seen:  # 有拿到當沖名單：不在名單上的明確標成不可當沖
        for v in per.values():
            v.setdefault("dt", False)
    doc = {"updated": datetime.now(TZ).isoformat(timespec="minutes"), "asof": asof, "stocks": per}
    os.makedirs("data", exist_ok=True)
    with open(EXTRA_PATH, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    run.note(f"附加資料：{len(per)} 檔；資料日 {asof}")
    return doc


def _f(x):
    """數字，容許結尾的 %。"""
    try:
        v = float(str(x).replace(",", "").replace("%", "").strip())
        return round(v, 2)
    except (TypeError, ValueError):
        return None


def load_extra():
    return _load(EXTRA_PATH, {"asof": {}, "stocks": {}})


__all__ = ["fetch_extra", "load_extra", "StepError"]
