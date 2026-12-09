"""總覽頁用的大盤資料：加權／櫃買指數與成交值、三大法人買賣金額、融資餘額；法人頁的個股三大法人買賣超。

每類各自一個步驟，失敗只會讓總覽少那一塊；已抓過的日期存在 data/overview.json，不重抓。
"""
import csv
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import date

from .sources import get_json, num

PATH = os.path.join("data", "overview.json")
TWSE = "https://www.twse.com.tw/rwd/zh"
TPEX = "https://www.tpex.org.tw/www/zh-tw"
MONTHS = 4       # 指數抓近幾個月（月線、近期高點、成交值均量）
INST_DAYS = 5    # 三大法人近幾天


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _d8(d):
    return d.replace("-", "")


def _slash(d):
    return d.replace("-", "/")


def _iso(roc):
    """'115/12/01' → '2026-12-01'"""
    y, m, d = str(roc).strip().split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"


def _tables(obj):
    if isinstance(obj, dict) and isinstance(obj.get("tables"), list):
        return obj["tables"]
    return [obj] if isinstance(obj, dict) and obj.get("data") else []


def _months(td):
    y, m = int(td[:4]), int(td[5:7])
    out = []
    for _ in range(MONTHS):
        out.append(f"{y:04d}-{m:02d}-01")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def fetch_index(run, cfg, ov, td):
    """日成交資訊：{市場: {日期: [收盤指數, 漲跌點, 成交值億]}}"""
    idx = ov.setdefault("idx", {"TWSE": {}, "TPEX": {}})
    for mk in ("TWSE", "TPEX"):
        with run.step(f"overview:index:{mk}") as st:
            have = idx.setdefault(mk, {})
            for m in _months(td):
                done = any(k[:7] == m[:7] for k in have)
                if done and m[:7] != td[:7] and m[:7] != _months(td)[-2][:7]:
                    continue  # 舊月份抓過就不再抓（當月與上月每次更新）
                if mk == "TWSE":
                    obj = get_json(st, f"{TWSE}/afterTrading/FMTQIK?date={_d8(m)}&response=json", cfg)
                    for r in obj.get("data") or []:
                        have[_iso(r[0])] = [num(r[4]), num(r[5]), round((num(r[2]) or 0) / 1e8, 1)]
                else:
                    obj = get_json(st, f"{TPEX}/afterTrading/tradingIndex?date={_slash(m)}&response=json", cfg)
                    for t in _tables(obj):
                        for r in t.get("data") or []:
                            have[_iso(r[0])] = [num(r[4]), num(r[5]), round((num(r[2]) or 0) / 1e5, 1)]
            keep = sorted(have)[-90:]
            idx[mk] = {k: have[k] for k in keep}
            st.info("天數", len(keep))
            st.info("最新", keep[-1] if keep else None)


def _insti_twse(rows):
    v = {r[0]: (num(r[3]) or 0) / 1e8 for r in rows}
    f = v.get("外資及陸資(不含外資自營商)", 0) + v.get("外資自營商", 0)
    i = v.get("投信", 0)
    d = v.get("自營商(自行買賣)", 0) + v.get("自營商(避險)", 0) + v.get("自營商", 0)
    return {"f": round(f, 1), "i": round(i, 1), "d": round(d, 1), "t": round(f + i + d, 1)}


def _insti_tpex(rows):
    v = {str(r[0]).strip(): (num(r[3]) or 0) / 1e8 for r in rows}
    f, i, d = v.get("外資及陸資合計", 0), v.get("投信", 0), v.get("自營商合計", 0)
    return {"f": round(f, 1), "i": round(i, 1), "d": round(d, 1), "t": round(f + i + d, 1)}


def fetch_insti(run, cfg, ov, days):
    """三大法人買賣金額（億）：{市場: {日期: {f, i, d, t}}}"""
    ins = ov.setdefault("insti", {"TWSE": {}, "TPEX": {}})
    for mk in ("TWSE", "TPEX"):
        with run.step(f"overview:insti:{mk}") as st:
            have = ins.setdefault(mk, {})
            for d in days[-INST_DAYS:]:
                if d in have:
                    continue
                if mk == "TWSE":
                    obj = get_json(st, f"{TWSE}/fund/BFI82U?type=day&dayDate={_d8(d)}&response=json", cfg)
                    rows = obj.get("data") or []
                    if rows:
                        have[d] = _insti_twse(rows)
                else:
                    obj = get_json(st, f"{TPEX}/insti/summary?type=Daily&date={_slash(d)}&response=json", cfg)
                    rows = [r for t in _tables(obj) for r in (t.get("data") or [])]
                    if rows:
                        have[d] = _insti_tpex(rows)
                if d not in have:
                    st.warn(f"{d} 沒有資料（可能還沒公布）")
            ins[mk] = {k: have[k] for k in sorted(have)[-10:]}
            st.info("日期", sorted(ins[mk]))


def _margin_twse(st, cfg, d, per_stock):
    obj = get_json(st, f"{TWSE}/marginTrading/MI_MARGN?date={_d8(d)}&selectType={'ALL' if per_stock else 'MS'}&response=json", cfg)
    tot, per = None, {}
    for t in _tables(obj):
        f = t.get("fields") or []
        for r in t.get("data") or []:
            if r and r[0] == "融資(交易單位)":
                tot = tot or {}
                tot.update(lots=num(r[5]), lots0=num(r[4]))
            elif r and r[0] == "融券(交易單位)":
                tot = tot or {}
                tot.update(short=num(r[5]), short0=num(r[4]))
            elif r and r[0] == "融資金額(仟元)":
                tot = tot or {}
                tot.update(amt=round((num(r[5]) or 0) / 1e5, 1), amt0=round((num(r[4]) or 0) / 1e5, 1))
            elif per_stock and len(f) > 6 and f[0] == "代號" and len(str(r[0]).strip()) == 4:
                per[str(r[0]).strip()] = num(r[6])
    return tot, per


def _margin_tpex(st, cfg, d):
    obj = get_json(st, f"{TPEX}/margin/balance?date={_slash(d)}&response=json", cfg)
    per, lots, lots0, sh, sh0 = {}, 0.0, 0.0, 0.0, 0.0
    for t in _tables(obj):
        f = t.get("fields") or []
        if "資餘額" not in f:
            continue
        i_bal, i_prev = f.index("資餘額"), f.index("前資餘額(張)") if "前資餘額(張)" in f else 2
        i_s, i_s0 = (f.index("券餘額") if "券餘額" in f else None), (f.index("前券餘額(張)") if "前券餘額(張)" in f else None)
        for r in t.get("data") or []:
            b, p = num(r[i_bal]), num(r[i_prev])
            lots += b or 0
            lots0 += p or 0
            if i_s is not None:
                sh += num(r[i_s]) or 0
            if i_s0 is not None:
                sh0 += num(r[i_s0]) or 0
            if len(str(r[0]).strip()) == 4:
                per[str(r[0]).strip()] = b
    return ({"lots": lots, "lots0": lots0, "short": sh, "short0": sh0} if per else None), per


MG_DAYS = 20  # 上市融資／融券走勢抓幾天


def fetch_margin(run, cfg, ov, days):
    """融資融券總額（最新一天）＋上市近 20 日走勢 mgHist {日期: [融資金額億, 融資張, 融券張]}。"""
    td = days[-1]
    with run.step("overview:margin") as st:
        mg = ov.setdefault("margin", {})
        hist = ov.setdefault("mgHist", {})
        for d in days[-MG_DAYS:]:
            if d in hist:
                continue
            try:
                tot, _ = _margin_twse(st, cfg, d, False)
            except Exception as ex:  # noqa: BLE001
                st.warn(f"上市融資 {d}：{ex!r}"[:200])
                continue
            if tot and tot.get("amt") is not None:
                hist[d] = [tot["amt"], tot.get("lots"), tot.get("short")]
            time.sleep(1)
        ov["mgHist"] = {k: hist[k] for k in sorted(hist)[-MG_DAYS:]}
        for mk in ("TWSE", "TPEX"):
            if (mg.get(mk) or {}).get("date") == td:
                continue
            tot, _ = _margin_twse(st, cfg, td, False) if mk == "TWSE" else _margin_tpex(st, cfg, td)
            if tot:
                mg[mk] = dict(tot, date=td)
            else:
                st.warn(f"{mk} {td} 融資總額沒有資料（可能還沒公布）")
        st.info("融資", mg)


def _inst_rows_twse(st, cfg, d):
    obj = get_json(st, f"{TWSE}/fund/T86?date={_d8(d)}&selectType=ALLBUT0999&response=json", cfg)
    f, rows = obj.get("fields") or [], obj.get("data") or []
    if not rows:
        return {}
    cf = next((i for i, x in enumerate(f) if "外陸資買賣超" in x and "不含" in x), None)
    ci = next((i for i, x in enumerate(f) if x.startswith("投信買賣超")), None)
    cd = [i for i, x in enumerate(f) if x == "自營商買賣超股數"] or \
         [i for i, x in enumerate(f) if x.startswith("自營商買賣超股數(")]  # 沒有合計欄就加總自行買賣＋避險
    if cf is None or ci is None or not cd:
        raise ValueError(f"T86 欄位不符：{f}")
    return {str(r[0]).strip(): [str(r[1]).strip(), "TWSE", num(r[cf]) or 0, num(r[ci]) or 0, sum(num(r[i]) or 0 for i in cd)]
            for r in rows}


def _inst_rows_tpex(st, cfg, d):
    obj = get_json(st, f"{TPEX}/insti/dailyTrade?type=Daily&sect=EW&date={_slash(d)}&response=json", cfg)
    out = {}
    for t in _tables(obj):
        for r in t.get("data") or []:
            if len(r) >= 23:  # 外資(不含自營) 第4欄、投信 第13欄、自營商合計 第22欄
                out[str(r[0]).strip()] = [str(r[1]).strip(), "TPEX", num(r[4]) or 0, num(r[13]) or 0, num(r[22]) or 0]
    return out


def fetch_inst_rank(run, cfg, ov, days):
    """最新一日個股三大法人買賣超（張）：{"date", "rows": {代號: [名稱, 市場, 外資, 投信, 自營]}}"""
    with run.step("overview:inst_rank") as st:
        old = ov.get("instRank") or {}
        for d in reversed(days[-2:]):  # 最新一天還沒公布就用前一天
            if old.get("date") == d and old.get("full"):
                st.info("已有", d)
                return
            rows, ok = {}, 0
            for fn in (_inst_rows_twse, _inst_rows_tpex):
                try:
                    got = fn(st, cfg, d)
                    rows.update(got)
                    ok += bool(got)
                except Exception as ex:  # noqa: BLE001
                    st.warn(f"{fn.__name__} {d}：{ex!r}"[:200])
            rows = {c: [v[0], v[1]] + [round(x / 1000) for x in v[2:]] for c, v in rows.items() if len(c) == 4 and c.isdigit() and not c.startswith("00")}
            if rows:
                if ok < 2 and old.get("full") and old.get("date", "") >= d:
                    continue  # 只抓到一個市場：保留舊的完整資料
                ov["instRank"] = {"date": d, "rows": rows, "full": ok == 2}  # 不完整下次會重抓
                st.info(f"{d} 檔數", len(rows))
                return
        st.warn("個股三大法人沒有資料")


TAIFEX = "https://mis.taifex.com.tw/futures/api"


def _taifex(st, path, body, cfg):
    """期交所行情 API（POST JSON）；失敗重試。"""
    last = None
    for attempt in range(cfg.get("retries", 2) + 1):
        try:
            req = urllib.request.Request(f"{TAIFEX}/{path}", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=cfg.get("timeout", 30)) as r:
                obj = json.loads(r.read().decode("utf-8"))
            if str(obj.get("RtCode")) == "0":
                return obj.get("RtData") or {}
            last = f"RtCode={obj.get('RtCode')} {obj.get('RtMsg')}"
        except Exception as ex:  # noqa: BLE001
            last = repr(ex)
        st.warn(f"期交所 {path} 第{attempt + 1}次失敗：{last}"[:200])
        time.sleep(2 * (attempt + 1))
    raise ValueError(f"期交所 {path} 失敗：{last}")


def fetch_futures(run, cfg, ov, _days=None):
    """台指期近月：日盤（-F）與夜盤（-M）的 1 分 K（時間、收盤、量）。"""
    fut = ov.setdefault("fut", {})
    for sess, mt in (("day", "0"), ("night", "1")):
        with run.step(f"overview:futures:{sess}") as st:
            q = _taifex(st, "getQuoteList", {"MarketType": mt, "SymbolType": "F", "KindID": "1", "CID": "TXF", "ExpireMonth": "",
                                             "RowSize": "全部", "PageNo": "", "SortColumn": "", "AscDesc": "A"}, cfg)
            suf = "-F" if sess == "day" else "-M"  # 清單裡還有現貨（-S／-P），只取期貨近月（排在最前面）
            near = next((x for x in q.get("QuoteList") or [] if re.fullmatch(r"TXF[A-Z]\d" + suf, x.get("SymbolID", ""))), None)
            if not near:
                st.warn("找不到台指期近月")
                continue
            d = _taifex(st, "getChartData1M", {"SymbolID": near["SymbolID"]}, cfg)
            ticks = [[t[0][:4], num(t[4]), int(num(t[5]) or 0)] for t in d.get("Ticks") or [] if len(t) >= 6 and num(t[4])]
            if not ticks:
                st.warn(f"{near['SymbolID']} 沒有分 K（可能還沒開盤）")
                continue
            fut[sess] = {"sym": near["SymbolID"], "name": near.get("DispCName"), "date": near.get("CDate"), "time": near.get("CTime"),
                         "last": num(near.get("CLastPrice")), "ref": num(near.get("CRefPrice")), "diff": num(near.get("CDiff")),
                         "rate": num(near.get("CDiffRate")), "ticks": ticks}
            st.info(sess, f"{near['SymbolID']} {len(ticks)} 根，最後 {near.get('CDate')} {near.get('CTime')}")


def _roc7(s):
    """'1151208' → '2026-12-08'"""
    s = str(s or "").strip()
    return f"{int(s[:-4]) + 1911:04d}-{s[-4:-2]}-{s[-2:]}" if len(s) >= 7 and s.isdigit() else None


def _exr(d, code, name, mkt, kind, cash, stock):
    d, code = _roc7(d), str(code or "").strip()
    if not d or not (len(code) == 4 and code.isdigit()) or code.startswith("00"):
        return None
    kind = str(kind or "").replace("除", "")
    return {"d": d, "code": code, "name": str(name or "").strip(), "mkt": mkt, "k": kind,
            "cash": num(cash) or None, "stk": num(stock) or None}


def fetch_exright(run, cfg, ov, days):
    """除權息預告（上市＋上櫃，排除 ETF）：最新收盤日之後的。"""
    td = days[-1]
    with run.step("overview:exright") as st:
        out, ok = [], 0
        srcs = (("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL", "TWSE",
                 ("Date", "Code", "Name", "Exdividend", "CashDividend", "StockDividendRatio")),
                ("https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost", "TPEX",
                 ("ExRrightsExDividendDate", "SecuritiesCompanyCode", "CompanyName", "ExRrightsExDividend", "CashDividend", "StockDividendRatio")))
        for url, mkt, keys in srcs:
            try:
                rows = get_json(st, url, cfg)
                ok += 1
            except Exception as ex:  # noqa: BLE001
                st.warn(f"{mkt} 除權息：{ex!r}"[:200])
                continue
            for r in rows if isinstance(rows, list) else []:
                x = _exr(*(r.get(k) for k in keys[:3]), mkt, *(r.get(k) for k in keys[3:]))
                if x and x["d"] > td:
                    out.append(x)
        if ok:
            ov["exr"] = sorted(out, key=lambda x: (x["d"], x["code"]))
            st.info("筆數", len(out))


TAIFEX_WWW = "https://www.taifex.com.tw/cht/3"
OI_DAYS = 30


def _taifex_csv(url, form, cfg):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST",
                                 headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=cfg.get("timeout", 30)) as r:
        text = r.read().decode("cp950", errors="replace")
    if text.lstrip().startswith("<"):
        raise ValueError("期交所回傳 HTML（可能查無資料）")
    return list(csv.reader(io.StringIO(text)))


def _oi_rows(rows):
    """期交所三大法人（臺股期貨）CSV → {日期: [外資未平倉淨口, 外資交易淨口, 投信未平倉, 投信交易, 自營未平倉, 自營交易]}"""
    who = {"外資及陸資": 0, "外資": 0, "投信": 2, "自營商": 4}
    out = {}
    for r in rows[1:]:
        if len(r) < 14 or r[1].strip() != "臺股期貨" or r[2].strip() not in who:
            continue
        d = r[0].strip().replace("/", "-")
        v = out.setdefault(d, [None] * 6)
        k = who[r[2].strip()]
        v[k], v[k + 1] = int(num(r[13]) or 0), int(num(r[7]) or 0)
    return out


def fetch_fut_oi(run, cfg, ov, days):
    """台指期三大法人未平倉（近 30 日）＋選擇權 Put/Call 比。"""
    with run.step("overview:fut_oi") as st:
        oi = ov.setdefault("oi", {})
        if days[-1] not in oi or len(oi) < 20:
            start = days[-OI_DAYS] if len(days) >= OI_DAYS else days[0]
            try:
                got = _oi_rows(_taifex_csv(f"{TAIFEX_WWW}/futContractsDateDown",
                                           {"queryStartDate": _slash(start), "queryEndDate": _slash(days[-1]), "commodityId": "TXF"}, cfg))
                oi.update(got)
                st.info("未平倉日期", f"{min(got) if got else '-'}～{max(got) if got else '-'}")
            except Exception as ex:  # noqa: BLE001
                st.warn(f"台指期法人未平倉：{ex!r}"[:200])
        ov["oi"] = {k: oi[k] for k in sorted(oi)[-OI_DAYS:]}
        pcr = ov.setdefault("pcr", {})
        try:
            for r in get_json(st, "https://openapi.taifex.com.tw/v1/PutCallRatio", cfg) or []:
                d = str(r.get("Date", ""))
                if len(d) == 8:
                    pcr[f"{d[:4]}-{d[4:6]}-{d[6:]}"] = [num(r.get("PutCallVolumeRatio%")), num(r.get("PutCallOIRatio%"))]
        except Exception as ex:  # noqa: BLE001
            st.warn(f"Put/Call 比：{ex!r}"[:200])
        ov["pcr"] = {k: pcr[k] for k in sorted(pcr)[-OI_DAYS:]}


def build(run, cfg, days):
    """days＝已收盤交易日（舊→新）。更新並存 data/overview.json。"""
    if not days:
        return {}
    ov = load()
    ov.pop("mgPast", None)
    for fn, arg in ((fetch_index, days[-1]), (fetch_insti, days), (fetch_margin, days), (fetch_inst_rank, days), (fetch_futures, days),
                    (fetch_exright, days), (fetch_fut_oi, days)):
        try:
            fn(run, cfg, ov, arg)
        except Exception as ex:  # noqa: BLE001  單一區塊失敗不影響其他
            run.note(f"總覽 {fn.__name__} 失敗：{ex!r}"[:300])
    ov["updated"] = date.today().isoformat()
    os.makedirs("data", exist_ok=True)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(ov, f, ensure_ascii=False, separators=(",", ":"))
    return ov
