"""處置／注意追蹤：處置中（分盤、期間、第幾次）、近期出關、官方「可能達處置標準」名單、注意次數統計。

資料都來自證交所／櫃買中心公告：
- 處置：目前名單（config: twse_punish / tpex_disposal）＋近 30 天歷史（*_hist）
- 注意：近 45 天的注意公告（*_notice_hist）→ 連續注意天數、近 10／30 個交易日注意次數
- 官方風險名單：證交所「公布注意累計次數可能達處置標準」、櫃買「注意累計次數可能達處置標準」（*_risk）
  ＝ 下一個交易日再被公布注意就會進處置。

注意次數只做參考與條件篩選；不是每一款注意都納入處置計算，所以「會不會進處置」只採用官方名單。
已觸發過處置的注意日不再累計（只算最近一次處置結束後的注意）。
"""
import json
import os
import re
from datetime import date, timedelta

from . import store
from .debug import StepError
from .sources import extract_rows, fetch_first, roc_date

PATH = os.path.join("data", "disposal.json")
CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def cn_num(s):
    """'2'、'二'、'十'、'二十'、'二十五' → int。"""
    s = str(s).strip()
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN.get(a, 1) if a else 1) * 10 + (CN.get(b, 0) if b else 0)
    return CN.get(s)


def match_minutes(text):
    """處置內容 → 幾分鐘撮合一次（2／5／10／20…），看不出來回 None。"""
    m = re.search(r"每\s*([0-9一二三四五六七八九十]+)\s*分鐘", str(text or ""))
    return cn_num(m.group(1)) if m else None


def parse_period(s):
    """'115/12/04～115/12/10'、'1151209~1151215'、'2026-12-04~2026-12-10' → ('2026-12-04', '2026-12-10')。

    直接找兩個日期 token，不要用 '-' 切字串：ISO 日期本身就有 '-'，切了會把日期拆碎。
    """
    toks = re.findall(r"\d{2,4}[/.\-]\d{1,2}[/.\-]\d{1,2}|\d{7,8}", str(s or ""))
    if len(toks) != 2:
        return None, None
    return roc_date(toks[0]), roc_date(toks[1])


def _clean_name(s):
    return re.sub(r"\(.*?\)|（.*?）", "", str(s or "")).strip()


def _code(r, *keys):
    for k in keys:
        v = str(r.get(k) or "").strip()
        if v:
            return v
    return ""


def _is4(code):
    return len(code) == 4 and code.isdigit()


def norm_disposal(rows, market):
    """兩家交易所的處置列 → 統一格式。"""
    out = []
    for r in rows or []:
        code = _code(r, "證券代號", "SecuritiesCompanyCode", "Code")
        if not _is4(code):
            continue
        start, end = parse_period(r.get("處置起迄時間") or r.get("處置起訖時間") or r.get("DispositionPeriod"))
        if not start:
            continue
        detail = " ".join(str(r.get(k) or "") for k in ("處置措施", "處置內容", "DisposalCondition", "處置原因", "DispositionReasons", "處置條件"))
        level = 2 if re.search(r"第二次|再次|曾發布處置", detail) else 1
        reason = str(r.get("處置條件") or r.get("處置原因") or r.get("DispositionReasons") or "").strip()
        out.append({"code": code, "name": _clean_name(r.get("證券名稱") or r.get("CompanyName")), "mkt": market,
                    "start": start, "end": end, "minutes": match_minutes(detail), "level": level, "reason": reason[:40]})
    return out


def notice_dates(rows):
    """注意公告列 → {代號: {日期,...}}。"""
    out = {}
    for r in rows or []:
        code = _code(r, "證券代號", "SecuritiesCompanyCode", "Code")
        d = roc_date(r.get("日期") or r.get("公告日期") or r.get("Date"))
        if _is4(code) and d:
            out.setdefault(code, set()).add(d)
    return out


def notice_stats(dates_by_code, trading_days):
    """trading_days：由舊到新的交易日（最後一天＝最近交易日）。回傳 {代號: 統計}。"""
    tds = list(trading_days)
    last10, last30 = set(tds[-10:]), set(tds[-30:])
    out = {}
    for code, ds in dates_by_code.items():
        cons = 0
        for d in reversed(tds):
            if d not in ds:
                break
            cons += 1
        out[code] = {"today": bool(tds) and tds[-1] in ds, "cons": cons, "c10": len(ds & last10), "c30": len(ds & last30),
                     "last": max(ds)}
    return out


def next_trading_days(after, n, skip=()):
    d, out = date.fromisoformat(after), []
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in skip:
            out.append(d.isoformat())
    return out


def _rows(run, cfg, key, **fmt):
    with run.step(f"disp:{key}") as st:
        if not cfg["endpoints"].get(key):
            st.warn(f"config.endpoints.{key} 沒有設定網址")
            return None
        rows, _, _ = fetch_first(st, cfg, key, allow_empty=True, **fmt)
        st.info("筆數", len(rows))
        return rows
    return None


def build(run, cfg, trade_date, td, trading_days, current=None):
    """trade_date＝今天（要交易的日子）；td＝最近已收盤交易日；trading_days＝快照日期（舊→新）。
    current＝{'twse_punish': rows, 'tpex_disposal': rows}（screen 已抓過就直接用）。"""
    t0 = date.fromisoformat(td)
    fmt = {"start8": (t0 - timedelta(days=45)).strftime("%Y%m%d"), "end8": t0.strftime("%Y%m%d"),
           "start_slash": (t0 - timedelta(days=45)).strftime("%Y/%m/%d"), "end_slash": t0.strftime("%Y/%m/%d")}
    current = current or {}
    disp = []
    for key, mk in (("twse_punish", "TWSE"), ("tpex_disposal", "TPEX")):
        rows = current.get(key)
        if rows is None:
            rows = _rows(run, cfg, key)
        disp += norm_disposal(rows, mk)
    for key, mk in (("twse_punish_hist", "TWSE"), ("tpex_disposal_hist", "TPEX")):
        disp += norm_disposal(_rows(run, cfg, key, **fmt), mk)
    seen, uniq = set(), []
    for d in sorted(disp, key=lambda x: (x["code"], x["start"])):
        if (d["code"], d["start"]) not in seen:
            seen.add((d["code"], d["start"]))
            uniq.append(d)
    active = [d for d in uniq if d["start"] <= trade_date <= d["end"]]
    upcoming = [d for d in uniq if d["start"] > trade_date]
    exited = [d for d in uniq if d["end"] < trade_date and d["end"] >= (date.fromisoformat(trade_date) - timedelta(days=10)).isoformat()]
    recent30 = {d["code"] for d in uniq if d["end"] >= (t0 - timedelta(days=42)).isoformat()}  # 約 30 個營業日內處置過
    for d in active:
        d["daysLeft"] = len([x for x in next_trading_days(trade_date, 15, cfg.get("skip_dates", [])) if x <= d["end"]]) + 1
    nd = {}
    for key in ("twse_notice_hist", "tpex_notice_hist"):
        for code, ds in notice_dates(_rows(run, cfg, key, **fmt)).items():
            nd.setdefault(code, set()).update(ds)
    last_end = {}
    for d in uniq:
        last_end[d["code"]] = max(last_end.get(d["code"], ""), d["end"])
    # 已經觸發過處置的注意日不再累計：只算最近一次處置結束後的注意
    nd = {c: {x for x in ds if x > last_end.get(c, "")} for c, ds in nd.items()}
    nd = {c: ds for c, ds in nd.items() if ds}
    stats = notice_stats(nd, [d for d in trading_days if d <= td])
    official, official_ok = {}, set()
    for key, mk in (("twse_risk", "TWSE"), ("tpex_risk", "TPEX")):
        rows = _rows(run, cfg, key, **fmt)
        if rows is not None:
            official_ok.add(mk)
        for r in rows or []:
            code = _code(r, "證券代號", "SecuritiesCompanyCode", "Code")
            if _is4(code):
                official[code] = {"name": _clean_name(r.get("證券名稱")), "text": str(r.get("近期達本公司「公布注意交易資訊」標準之情形") or
                                                                                   next(iter(list(r.values())[-1:]), "")).strip()}
    in_disp = {d["code"] for d in active + upcoming}
    ex = {}
    for d in exited:  # 同一檔只留最近一次；又進處置的不算出關
        if d["code"] not in in_disp and d["end"] >= ex.get(d["code"], {}).get("end", ""):
            ex[d["code"]] = d
    exited = list(ex.values())
    snap = store.load(td) or {}
    qnames = {c: q.get("name", "") for c, q in snap.get("quotes", {}).items()}
    # 「再被注意一次就處置」只用官方名單：注意款次不一定都納入處置計算，自己用次數推估誤差太大
    risk = [{"code": code, "name": o["name"] or qnames.get(code, ""), "need": 1, "official": True, "text": o["text"],
             "second": code in recent30, "earliest": next_trading_days(trade_date, 1, cfg.get("skip_dates", []))[0],
             **{k: stats.get(code, {}).get(k) for k in ("cons", "c10", "c30")}}
            for code, o in official.items() if code not in in_disp]
    latest_notice = sorted(({"code": c, "name": qnames.get(c, ""), **{k: st[k] for k in ("cons", "c10", "c30")}}
                            for c, st in stats.items() if st["today"]), key=lambda x: (-x["cons"], -x["c10"]))
    risk.sort(key=lambda x: -(x["c10"] or 0))
    doc = {"tradeDate": trade_date, "td": td, "active": sorted(active, key=lambda d: d["end"]), "upcoming": upcoming,
           "exited": sorted(exited, key=lambda d: d["end"], reverse=True), "risk": risk, "noticed": latest_notice,
           "officialOk": sorted(official_ok),
           "notice": {c: {k: s[k] for k in ("today", "cons", "c10", "c30")} for c, s in stats.items()}}
    os.makedirs("data", exist_ok=True)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    run.note(f"處置中 {len(active)} 檔、即將處置 {len(upcoming)} 檔、近期出關 {len(exited)} 檔、再注意一次就處置 {len(risk)} 檔、最新注意 {len(latest_notice)} 檔")
    return doc


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


__all__ = ["build", "load", "parse_period", "match_minutes", "notice_stats", "norm_disposal", "extract_rows", "StepError"]
