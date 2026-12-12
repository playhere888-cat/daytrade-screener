#!/usr/bin/env python3
"""當沖候選：snapshot（收盤後存快照）/ screen（早上篩選）/ diagnose / discover / backfill / explain。"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

from dt import disposal, extra, live, output, overview, screen, sources as S, store, web
from dt.debug import Run, StepError, TZ, die


def load_cfg():
    with open("config.json", encoding="utf-8") as f:
        return json.load(f)


def keep_n(cfg):
    """快照保留天數：至少要夠畫 60MA（預設 130 天）。"""
    return max(cfg.get("keep_snapshots", 15), cfg.get("web", {}).get("history_days", 130) + 5)


def finish(run, notify_text=None, on_sent=None):
    """寫除錯報告；必要時推播；有關鍵步驟失敗就以非 0 結束（讓 Actions 變紅、寄信）。"""
    if notify_text and output.send_discord(run, notify_text) and on_sent:
        on_sent()
    run.write()
    print(f"\n=== {run.name}: {run.summary()} ===")
    for s in run.problems():
        msg = (s.error or (s.warnings[0] if s.warnings else "")).splitlines()
        print(f" {s.status.upper():5} {s.name}: {(msg[0] if msg else '')[:160]}")
    return 1 if run.failed_critical() else 0


# ---------- snapshot ----------
def cmd_snapshot(cfg, args):
    run = Run("snapshot")
    if (n := store.migrate_legacy()):
        run.note(f"舊快照已轉成 gzip 格式：{n} 天")
    td = args.date or S.get_trading_date(run, cfg)
    if not td:
        return finish(run, "⚠️ 快照失敗：取不到最近交易日，請看除錯報告")
    existing = store.load(td)
    if existing and (existing.get("meta") or {}).get("provisional") and not args.force:
        run.note(f"{td} 為盤後暫定快照，改抓官方收盤資料覆蓋")
        existing = None
    if existing and existing.get("inst") and not args.force:
        run.note(f"{td} 快照已存在且含法人資料，略過")
        return finish(run)
    if existing and not args.force:
        run.note(f"{td} 快照已存在但缺法人資料，只補法人")
        inst = {}
        for mk in ("twse", "tpex"):
            inst.update(S.fetch_inst(run, cfg, mk, td))
        if inst:
            existing["inst"] = inst
            store.save(existing, keep_n(cfg))
        return finish(run)
    twse, tpex = S.fetch_quotes(run, cfg, "twse", td), S.fetch_quotes(run, cfg, "tpex", td)
    inst = {}
    for mk in ("twse", "tpex"):
        inst.update(S.fetch_inst(run, cfg, mk, td))
    with run.step("save_snapshot", critical=True) as st:
        if not twse:
            die(st, "上市收盤資料缺失，不存快照", "看 twse_quotes 步驟的錯誤與 debug/raw 原始回應")
        if len(twse) + len(tpex) < 800:
            die(st, f"收盤資料不完整（上市{len(twse)} 上櫃{len(tpex)}），可能尚未公布，不存快照", "等下一個排程（18:30）再抓")
        quotes = {**twse, **tpex}
        prev = store.latest_before(td)
        fp = store.fingerprint(quotes)
        if prev and prev.get("fingerprint") == fp:
            die(st, f"與前一個快照（{prev['date']}）完全相同：疑似休市或來源沒更新", "休市日屬正常；平日出現請確認來源")
        for code, r in quotes.items():  # 補 prev_close
            if r["prev_close"] is None and prev and code in prev["quotes"]:
                r["prev_close"] = prev["quotes"][code]["close"]
        store.save({"date": td, "fingerprint": fp, "quotes": quotes, "inst": inst,
                    "meta": {"twse": len(twse), "tpex": len(tpex), "inst": len(inst)}}, keep_n(cfg))
        st.info("快照", f"{td}: 上市{len(twse)} 上櫃{len(tpex)} 法人{len(inst)}")
        if not tpex:
            st.warn("上櫃資料缺失：快照只含上市", "看 tpex_quotes 步驟")
    web.build_web(run, cfg)
    probs = [s for s in run.problems() if (s.name != "save_snapshot" or s.status == "error") and not getattr(s, "fallback", False)]
    return finish(run, f"⚠️ 收盤快照 {td} 有問題：{run.summary()}\n" + "、".join(s.name for s in probs[:6]) if probs else None)


# ---------- screen ----------
NOTIFIED = os.path.join("data", "notified.json")


def next_trading_day(d, cfg):
    """d（YYYY-MM-DD）之後的下一個平日（略過 skip_dates）。"""
    x = datetime.strptime(d, "%Y-%m-%d").date()
    while True:
        x += timedelta(days=1)
        if x.weekday() < 5 and x.isoformat() not in cfg.get("skip_dates", []):
            return x.isoformat()


def notified_date():
    try:
        with open(NOTIFIED, encoding="utf-8") as f:
            return json.load(f).get("date")
    except (OSError, ValueError):
        return None


def mark_notified(d):
    os.makedirs("data", exist_ok=True)
    with open(NOTIFIED, "w", encoding="utf-8") as f:
        json.dump({"date": d, "at": datetime.now(TZ).isoformat(timespec="seconds")}, f)


def cmd_afternoon(cfg, args):
    """盤後 13:40 暫定更新：用 MIS 最終價建暫定快照並預選隔日候選（18:30 官方資料覆蓋）。"""
    run = Run("afternoon")
    td = S.get_trading_date(run, cfg)
    if not td:
        return finish(run, "⚠️ 盤後更新失敗：取不到最近交易日")
    existing = store.load(td)
    if existing and not (existing.get("meta") or {}).get("provisional"):
        run.note(f"{td} 官方快照已存在，略過暫定更新")
        return finish(run)
    prev = store.latest_before(td) or existing
    if not prev:
        return finish(run, "⚠️ 盤後更新失敗：沒有前一快照可取股票清單")
    from dt.live import Mis
    mis = Mis()
    exch = []
    for code, r in prev["quotes"].items():
        exch.append(("tse_" if str(r.get("market", "")).lower() == "twse" else "otc_") + code + ".tw")
    quotes = {}
    import time as _t
    for i in range(0, len(exch), 40):
        arr = []
        for _try in range(4):
            try:
                _, arr = mis.fetch(exch[i:i + 40])
                if arr:
                    break
            except Exception as ex:  # noqa: BLE001
                if _try == 3:
                    run.note(f"MIS 批次失敗（{i}）：{ex}")
            _t.sleep(1.5 * (_try + 1))
        _t.sleep(1.1)
        for m in arr:
            code = str(m.get("c", "")).strip()
            z, y = S.num(m.get("z")), S.num(m.get("y"))
            o, h, l = S.num(m.get("o")), S.num(m.get("h")), S.num(m.get("l"))
            v = S.num(m.get("v"))
            if not code or None in (z, o, h, l, v) or z <= 0 or v <= 0:
                continue
            vol = v * 1000
            quotes[code] = {"code": code, "name": str(m.get("n", "")).strip(),
                            "market": (prev["quotes"].get(code) or {}).get("market") or ("TWSE" if str(m.get("ex", "")).startswith("tse") else "TPEX"),
                            "open": o, "high": h, "low": l, "close": z, "volume": vol,
                            "value": round(z * vol), "change": round(z - y, 2) if y else None,
                            "prev_close": y}
    run.note(f"MIS 取得 {len(quotes)}/{len(exch)} 檔")
    if len(quotes) < 800:
        return finish(run, f"⚠️ 盤後暫定更新略過：MIS 只取得 {len(quotes)} 檔（<800），等 16:40 官方排程")
    store.save({"date": td, "fingerprint": store.fingerprint(quotes), "quotes": quotes, "inst": {},
                "meta": {"provisional": True, "source": "mis", "rows": len(quotes)}}, keep_n(cfg))
    run.note(f"{td} 暫定快照已存：{len(quotes)} 檔（MIS 最終價，成交值為估算）")
    # 大盤：用 MIS 加權指數收盤先更新大盤預估（官方 FMTQIK 晚點覆蓋）
    try:
        _, _arr = mis.fetch(["tse_t00.tw"])
        _z = S.num(_arr[0].get("z")) if _arr else None
        if _z:
            from dt import outlook as OL
            _hp = os.path.join("data", "taiex_hist.json")
            _hist = json.load(open(_hp, encoding="utf-8")) if os.path.exists(_hp) else []
            if not _hist or _hist[-1][0] != td:
                _hist.append([td, _z])
                with open(_hp, "w", encoding="utf-8") as _f:
                    json.dump(_hist, _f, ensure_ascii=False)
                run.note(f"加權指數暫定收盤 {_z} 已寫入大盤預估")
            _doc = OL.build_outlook(run, cfg)
            with open(os.path.join("data", "outlook.json"), "w", encoding="utf-8") as _f:
                json.dump(_doc, _f, ensure_ascii=False)
    except Exception as ex:  # noqa: BLE001
        run.note(f"大盤預估暫定更新略過：{ex}")
    finish(run)
    import types
    return cmd_screen(cfg, types.SimpleNamespace(date=None, no_notify=True, skip_if_done=False, next=True))


def cmd_screen(cfg, args):
    run = Run("screen")
    if (n := store.migrate_legacy()):
        run.note(f"舊快照已轉成 gzip 格式：{n} 天")
    now = datetime.now(TZ)
    today = now.date()
    trade_date = args.date or today.isoformat()
    reason, warnings, result, excl, sectors = None, [], None, {}, {}
    outlook_data = None
    if getattr(args, "next", False) and not args.date:
        # 前一晚就先選好「下一個交易日」的候選（GitHub 早上的排程常延遲 1 小時以上，趕不上開盤）
        ds_all = store.dates()
        last = ds_all[-1] if ds_all else None
        trade_date = next_trading_day(last, cfg) if last else today.isoformat()
        if trade_date < today.isoformat() or (trade_date == today.isoformat() and now.hour >= 9):
            run.note(f"最新快照 {last} 的下一個交易日 {trade_date} 已開盤或已過（今天收盤快照還沒存？），略過")
            return finish(run)
        if trade_date != today.isoformat():
            args.no_notify = True   # 前一晚先選：只更新網站，推播留給當天早上
    if trade_date in cfg.get("skip_dates", []):
        run.note(f"{trade_date} 在 skip_dates（休市），不出候選")
        return finish(run)
    if getattr(args, "skip_if_done", False):  # 排程延遲：已經推播過這天的候選就不要再推一次
        if notified_date() == trade_date:
            run.note(f"{trade_date} 的候選已經推播過，略過（不重複推播）")
            return finish(run)
    need = cfg["criteria"]["avg_days"] + 1
    snaps = [s for s in store.load_last(max(need, screen.SHORT_LOOK + 1)) if s]   # 做空看前 20 日高點、均線
    td = S.get_trading_date(run, cfg)
    with run.step("check_history", critical=True) as st:
        st.info("快照日期", [s["date"] for s in snaps])
        if len(snaps) < need:
            reason = f"歷史快照只有 {len(snaps)} 天，至少需要 {need} 天"
            die(st, reason, "執行 `python run.py backfill --days 10` 回補，或等排程累積")
        if td and snaps[-1]["date"] < td:
            reason = f"最新快照是 {snaps[-1]['date']}，但最近交易日是 {td}（昨晚的快照排程沒成功）"
            die(st, reason, "看 snapshot 的除錯報告；可手動執行 `python run.py snapshot`")
    if not reason:
        latest = snaps[-1]
        if not latest.get("inst"):
            inst = {}
            for mk in ("twse", "tpex"):
                inst.update(S.fetch_inst(run, cfg, mk, latest["date"]))
            if inst:
                latest["inst"] = inst
                store.save(latest, keep_n(cfg))
            else:
                warnings.append("法人資料未取得，法人加分停用")
        ymd = latest["date"].replace("-", "")  # 注意股公告是「最近交易日」的，不是今天的（早上還沒公布）
        for key in ("twse_punish", "twse_notice", "tpex_disposal", "tpex_warning"):
            excl[key] = S.fetch_list(run, cfg, key, on_date=trade_date, yyyymmdd=ymd)
        excl["full_delivery"], fd_failed = S.fetch_full_delivery(run, cfg)
        missing_req = [k for k in cfg["required_exclusions"] if excl.get(k) is None]
        if missing_req:
            reason = f"必要的排除名單沒取得：{', '.join(missing_req)}（處置股不能漏），暫不出候選"
        soft = [k for k, v in excl.items() if v is None and k not in cfg["required_exclusions"]]
        if "full_delivery" in soft:
            warnings.append("全額交割名單未取得，請人工確認")
            soft.remove("full_delivery")
        elif fd_failed:
            warnings.append(f"全額交割名單部分未取得：{'、'.join(fd_failed)}（該市場請人工確認）")
        if soft:
            warnings.append(f"名單未取得：{', '.join(soft)}（請人工確認注意股）")
        os.makedirs("data", exist_ok=True)
        with open("data/exclusions.json", "w", encoding="utf-8") as f:
            json.dump({k: (sorted(v) if v is not None else None) for k, v in excl.items()}, f, ensure_ascii=False)
        sectors = S.load_sectors(run, cfg)
        if not sectors:
            warnings.append("沒有產業別資料，族群加分停用")
        try:  # 先更新附加資料（可當沖／暫停先賣後買、月營收），候選要用；失敗就用上次的
            extra.fetch_extra(run, cfg)
        except Exception as ex:  # noqa: BLE001
            run.note(f"附加資料抓取失敗：{ex!r}"[:300])
        ext = load_ext()
        if not ext:
            warnings.append("沒有附加資料，「可當沖」無法檢查、營收加分停用")
        if reason:   # 必要排除名單沒取得：不出候選，也不用白算一輪篩選（漏斗會誤導除錯）
            run.note("必要排除名單未取得，略過篩選計算")
        else:
            try:  # 大盤資料＋預估先算：偏向要參與做多候選的檔數上限
                overview.build(run, cfg, store.dates())
            except Exception as ex:  # noqa: BLE001
                run.note(f"總覽資料抓取失敗：{ex!r}"[:300])
            outlook_data = build_outlook(run, cfg)
            with run.step("screen", critical=True) as st:
                result = screen.run_screen(cfg, snaps, excl, sectors, trade_date, ext)
                run.funnel = list(result["funnel"])
                if result.get("shorts"):
                    run.funnel += [("—— 以下是做空 ——", "")] + [("【空】" + l, n) for l, n in result["shorts"]["funnel"]]
                    st.info("做空候選", [f"{p['symbol']}{p['name']}" for p in result["shorts"]["picks"]])
                apply_outlook_cap(run, cfg, result, outlook_data, trade_date, args, warnings)
                st.info("候選", [f"{p['symbol']}{p['name']}" for p in result["picks"]])
                if not result["picks"]:
                    st.warn("沒有任何一檔通過全部條件", "看除錯報告的篩選漏斗；用 `python run.py explain 代號` 查單檔")
    if not reason:
        try:  # 處置／注意追蹤：失敗只影響查詢頁與風險標記
            disp = disposal.build(run, cfg, trade_date, latest["date"], store.dates())
            tag_risk(result, disp)
        except Exception as ex:  # noqa: BLE001
            run.note(f"處置追蹤失敗：{ex!r}"[:300])
    output.write_outputs(trade_date, result, reason, warnings)
    if outlook_data is None:  # 篩選前沒算到（例如資料不足路徑）：補算一次給網站與推播用
        outlook_data = build_outlook(run, cfg)
    web.build_web(run, cfg)
    text = output.notify_text(trade_date, result, reason, warnings, run, outlook=outlook_data)
    if output.pages_url():
        text = text.replace("\n僅依公開資料", f'\n[大盤預估]({output.pages_url()}#outlook)　[條件查詢]({output.pages_url()}#query)　[處置／注意]({output.pages_url()}#disp)\n僅依公開資料', 1)
    code = finish(run, None if args.no_notify else text, on_sent=lambda: mark_notified(trade_date))
    return code or (1 if reason else 0)  # 資料不足也讓 Actions 變紅，會收到 GitHub 通知信


def load_ext():
    """data/extra.json 的個股附加資料 {代號: {...}}；沒有就是 {}。"""
    try:
        with open("data/extra.json", encoding="utf-8") as f:
            return json.load(f).get("stocks") or {}
    except (OSError, ValueError):
        return {}


def tag_risk(result, disp):
    """候選若在「可能處置」名單：加標籤與說明（今天仍可交易，但明天起可能分盤撮合，不宜留倉）。"""
    risk = {r["code"]: r for r in disp.get("risk", []) if r["need"] <= 1}
    for p in (result or {}).get("picks", []) + ((result or {}).get("shorts") or {}).get("picks", []):
        r = risk.get(p["symbol"])
        if r:
            p["tags"].append("可能進處置")
            p["reason"] += "、⚠️再被注意一次就進處置" + ("（第二次）" if r.get("second") else "")


# ---------- explain ----------
def cmd_explain(cfg, args):
    snaps = [s for s in store.load_last(cfg["criteria"]["avg_days"] + 1) if s]
    if not snaps:
        print("沒有快照")
        return 1
    excl = {}
    if os.path.exists("data/exclusions.json"):
        with open("data/exclusions.json", encoding="utf-8") as f:
            excl = {k: set(v) if v else v for k, v in json.load(f).items()}
    sectors = {}
    if os.path.exists("data/sectors.json"):
        with open("data/sectors.json", encoding="utf-8") as f:
            sectors = json.load(f).get("map", {})
    ext = load_ext()
    for code in args.codes:
        print(screen.explain(cfg, code, snaps, excl, sectors, ext))
    return 0


# ---------- diagnose / discover ----------
PROBES = [("twse_quotes", "quotes"), ("tpex_quotes", "quotes"), ("twse_inst", "inst"), ("tpex_inst", "inst"),
          ("twse_punish", "list"), ("twse_notice", "list"), ("tpex_disposal", "list"), ("tpex_warning", "list"),
          ("twse_full_delivery", "list"), ("tpex_full_delivery", "list"),
          ("twse_sector", "sector"), ("tpex_sector", "sector")]


def discover(run, cfg):
    kw = {"全額交割": ["全額交割", "full", "delivery"], "處置": ["處置", "dispos", "punish"],
          "注意": ["注意", "notice", "warning"], "當沖": ["當沖", "daytrad", "day_trad"],
          "收盤行情": ["close_quotes", "day_all", "收盤"], "三大法人": ["3insti", "三大法人", "t86"],
          "產業別": ["t187ap03"]}
    lines = []
    for name, url in cfg["swagger"].items():
        with run.step(f"swagger_{name}") as st:
            sw = S.get_json(st, url, cfg)
            paths = sw.get("paths", {})
            st.info("base", sw.get("servers") or sw.get("basePath") or "（swagger 沒寫，TWSE=/v1，TPEx=/openapi/v1）")
            st.info("端點總數", len(paths))
            for label, words in kw.items():
                hit = [p for p, v in paths.items()
                       if any(w.lower() in (p + json.dumps(v, ensure_ascii=False)).lower() for w in words)]
                st.info(f"含「{label}」", hit[:12])
                lines += [f"{name}\t{label}\t{p}" for p in hit]
    os.makedirs("debug", exist_ok=True)
    with open("debug/swagger_matches.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def cmd_diagnose(cfg, args):
    run = Run("diagnose")
    td = S.get_trading_date(run, cfg)
    for key, group in PROBES:
        with run.step(f"probe:{key}") as st:
            if not cfg["endpoints"].get(key):
                st.warn("尚未設定端點", "用 discover 結果填進 config.endpoints." + key)
                continue
            rows, url, _ = S.fetch_first(st, cfg, key, allow_empty=True, yyyymmdd=(td or "").replace("-", ""))
            st.info("筆數", len(rows))
            if not rows:
                continue
            keys = list(rows[0].keys())
            st.info("實際欄位", keys)
            st.info("第一筆", rows[0])
            m = {c: S.resolve(st, keys, al, c) for c, al in cfg["field_aliases"][group].items()}
            st.info("欄位對應", m)
            miss = [c for c, k in m.items() if k is None and c not in ("date", "open", "change", "name")]
            if miss:
                st.warn(f"以下欄位對不上: {miss}", S.FIELD_HINT)
            if group == "quotes":
                S.normalize_quotes(st, cfg, rows, key[:4].upper(), td)
            elif group == "inst":
                S.normalize_inst(st, cfg, rows, td)
    from dt import outlook  # 大盤預估的兩個資料源（步驟 outlook:us / outlook:taiex）
    outlook.fetch_us(run, cfg)
    _rows = outlook.fetch_taiex(run, cfg)
    outlook.fetch_txo(run, cfg, _rows[-1][1] if _rows else 0)
    discover(run, cfg)
    with run.step("discord_alerts") as st:  # 到價提醒新頻道 webhook 測試
        import os as _os
        _u = _os.environ.get("DISCORD_WEBHOOK_ALERTS")
        if not _u:
            st.warn("未設定 DISCORD_WEBHOOK_ALERTS")
        else:
            try:
                output.post_discord("🔔 到價提醒頻道測試：分流正常，之後到價通知會發到這個頻道。", username="到價提醒", url=_u)
                st.info("alerts webhook", "已送出測試訊息")
            except Exception as ex:  # noqa: BLE001
                st.warn(f"alerts webhook 失敗：{ex}"[:160])
    text = f"🔧 診斷完成 {run.summary()}\n" + "\n".join(f"{s.status}: {s.name}" for s in run.problems()[:10])
    return finish(run, text if args.notify else None)


# ---------- backfill ----------
INST_BACK = 20


def cmd_backfill(cfg, args):
    """確保最近 N 個交易日都有快照：由新到舊檢查，缺的才抓，休市日自動略過。"""
    run = Run("backfill")
    have = set(store.dates())
    d = datetime.now(TZ).date() - timedelta(days=1)
    counted = saved = scanned = 0
    while counted < args.days and scanned < args.days * 2 + 40:
        cur, d = d, d - timedelta(days=1)
        scanned += 1
        if cur.weekday() >= 5:
            continue
        iso = cur.isoformat()
        if iso in have:
            counted += 1
            continue
        twse = S.fetch_by_date(run, cfg, "twse", cur)
        if not twse:
            continue  # 休市
        tpex = S.fetch_by_date(run, cfg, "tpex", cur)
        prev = store.latest_before(iso)
        quotes = {**twse, **tpex}
        for code, r in quotes.items():
            if r["prev_close"] is None and prev and code in prev["quotes"]:
                r["prev_close"] = prev["quotes"][code]["close"]
        store.save({"date": iso, "fingerprint": store.fingerprint(quotes), "quotes": quotes, "inst": {},
                    "meta": {"twse": len(twse), "tpex": len(tpex), "backfill": True}}, keep_n(cfg) + args.days)
        counted += 1
        saved += 1
        run.note(f"{iso} 已回補：上市{len(twse)} 上櫃{len(tpex)}")
    run.note(f"最近 {counted} 個交易日已齊，本次新補 {saved} 天")
    # 法人：最近 INST_BACK 天缺法人的快照逐日補（近5日合計、連買賣天數要用）
    filled = 0
    for iso in store.dates()[-INST_BACK:]:
        snap = store.load(iso)
        if not snap or snap.get("inst"):
            continue
        inst = {}
        inst.update(S.fetch_inst(run, cfg, "twse", iso))
        try:
            inst.update(S.fetch_inst_tpex_by_date(run, cfg, iso))
        except StepError:
            pass
        if inst:
            snap["inst"] = inst
            store.save(snap, keep_n(cfg) + args.days)
            filled += 1
    run.note(f"法人資料回補 {filled} 天（最近 {INST_BACK} 個交易日）")
    web.build_web(run, cfg)
    return finish(run)


def cmd_live(cfg, args):
    return live.run_live(cfg, args)


def cmd_futnight(cfg, args):
    return live.run_futnight(cfg, args)


def cmd_extra(cfg, args):
    """只更新查詢頁資料（附加資料＋處置／注意），不動候選與推播。"""
    run = Run("extra")
    extra.fetch_extra(run, cfg)
    ds = store.dates()
    if ds:
        td, today = ds[-1], datetime.now(TZ).date().isoformat()
        # 要交易的日子：今天的快照還沒存→今天；已存→下一個交易日
        trade_date = today if today > td else disposal.next_trading_days(td, 1, cfg.get("skip_dates", []))[0]
        try:
            disposal.build(run, cfg, trade_date, td, ds)
        except Exception as ex:  # noqa: BLE001
            run.note(f"處置追蹤失敗：{ex!r}"[:300])
        overview.build(run, cfg, ds)
        build_outlook(run, cfg)
    web.build_web(run, cfg)
    return finish(run)


def apply_outlook_cap(run, cfg, result, outlook_data, trade_date, args, warnings):
    """大盤偏空時縮減做多候選。保留排序由 config outlook_filter.mode 決定：
    limgap＝進場價離漲停距離最大者優先（昨收貼近最高點的強勢收盤股，回測在偏空日表現較好），
    rank＝原排名。前一晚預選隔天的不套用（美股還沒收盤，隔天早上 06:05 的正式篩選會用
    最新隔夜數據重算；06:05 也是 --next，但候選日＝今天，所以會套用）；美股資料太舊也不套用。"""
    if not result or not outlook_data:
        return
    if getattr(args, "next", False) and trade_date != datetime.now(TZ).date().isoformat():
        return   # 前一晚預選隔天的：美股還沒收；當天早上（06:05 的 --next 也算）才套用
    from dt import outlook
    score = (outlook_data.get("bias") or {}).get("score")
    us_dates = [u.get("date") for u in (outlook_data.get("us") or {}).values() if u.get("date")]
    if us_dates:
        gap = (datetime.fromisoformat(trade_date).date() - datetime.fromisoformat(max(us_dates)).date()).days
        if gap > 5:
            run.note(f"美股資料日 {max(us_dates)} 距交易日 {trade_date} 已 {gap} 天，偏向檔數上限不套用")
            return
    cap, note = outlook.pick_cap(score, cfg)
    if cap is None:
        return
    before = len(result["picks"])
    mode = ((cfg.get("outlook_filter") or {}).get("mode") or "rank").lower()
    picks = result["picks"]
    if mode == "limgap":
        def limgap(p):
            pc, ep = p.get("prevClose"), p.get("entryPrice")
            return (pc * 1.1 / ep - 1) * 100 if pc and ep else -1e9
        picks = sorted(picks, key=lambda p: (-limgap(p), p.get("rank") or 999))
    kept = picks[:cap]
    result["outlook_filter"] = {"score": score, "label": (outlook_data.get("bias") or {}).get("label"),
                                "cap": cap, "before": before, "after": len(kept), "mode": mode,
                                "kept": [p.get("symbol") for p in kept],
                                "cut": [p.get("symbol") for p in picks[cap:]]}
    if before > cap:
        result["picks"] = kept
        how = "依進場價離漲停距離由大到小保留" if mode == "limgap" else "只留排名最前面的"
        warnings.append(f"{note}：做多候選由 {before} 檔減為 {cap} 檔（{how}）" if cap else f"{note}：強偏空不做多，做多候選全數取消（{before} 檔）")
        run.note(f"偏向檔數上限：{before} → {cap} 檔（{mode}）")


def build_outlook(run, cfg):
    """大盤預估（美股隔夜＋費波＋波浪）：失敗只記 note，不擋候選與推播。"""
    try:
        from dt import outlook
        ov = overview.load()
        night = ((ov.get("fut") or {}).get("night") or {}).get("rate")
        data = outlook.build_outlook(run, cfg, night_chg=night)
        with open("data/outlook.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return data
    except Exception as ex:  # noqa: BLE001
        run.note(f"大盤預估失敗：{ex!r}"[:300])
        return None


def cmd_web(cfg, args):
    run = Run("web")
    web.build_web(run, cfg)
    return finish(run)


def cmd_backfill_inst(cfg, args):
    """回補快照裡缺少的三大法人（外資、投信）：上市用 T86、上櫃用櫃買 www 版，依日期查。"""
    import time
    run = Run("backfill-inst")
    ds = store.dates()[-args.days:]
    done = 0
    for d in ds:
        snap = store.load(d)
        if not snap:
            run.note(f"{d} 快照讀不到（檔案壞了），略過法人回補")
            continue
        have = snap.get("inst") or {}
        mk = {q.get("market") for c, q in snap["quotes"].items() if c in have}
        if "TWSE" in mk and "TPEX" in mk:
            continue
        inst = dict(have)
        for name, fn in (("TWSE", S.fetch_inst_twse_by_date), ("TPEX", S.fetch_inst_tpex_by_date)):
            if name in mk:
                continue
            try:
                inst.update(fn(run, cfg, d))
            except Exception as ex:  # noqa: BLE001
                run.note(f"{d} {name} 法人回補失敗：{ex!r}"[:200])
            time.sleep(cfg.get("request_delay", 1.5))
        if len(inst) > len(have):
            snap["inst"] = inst
            snap.setdefault("meta", {})["inst"] = len(inst)
            store.save(snap, keep_n(cfg))
            done += 1
    run.note(f"回補 {done} 天的法人資料（共檢查 {len(ds)} 天）")
    web.build_web(run, cfg)
    return finish(run)


def cmd_backtest(cfg, args):
    """用歷史快照回測做多候選（隔天開高低收模擬，與盤後檢討同一套規則）。"""
    from collections import Counter
    from dt import backtest
    sectors = S.load_sectors(Run("backtest"), cfg)
    rows = backtest.run(cfg, sectors, days=args.days)
    s = backtest.summary(rows)
    print(f"{s['days']} 個交易日、候選 {s['n']} 檔次、進場 {s['trades']}、勝率 {s['winRate']}%、"
          f"平均每筆淨 {s['avgPct']:+.2f}%、每檔 1 張累計 {s['net']:+,} 元")
    print("結果分布：", dict(Counter(r["result"] for r in rows)))
    print("注意：日 K 無法得知盤中先後，處置名單／可當沖等當日資料無法回溯，結果偏樂觀，僅供比較參數。")
    return 0


def cmd_rereview(cfg, args):
    """存檔日補算：沒有做空候選的（做空停用期間）用現行規則補算做空；沒有開盤跳空候選池的補算候選池；重算盤後檢討。有推播的名單不動。"""
    from dt import review
    run = Run("rereview")
    sectors = S.load_sectors(run, cfg)
    sc = {**cfg, "short": {**cfg.get("short", {}), "enabled": True}}
    dates = store.dates()
    with run.step("refill_shorts") as st:
        for f in sorted(os.listdir(review.PICK_DIR)):
            if not f.endswith(".json"):
                continue
            path = os.path.join(review.PICK_DIR, f)
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            td = doc.get("tradeDate")
            need_short = not doc.get("shorts") or doc.get("shortsRefilled")   # 當天有推播的做空候選就照原名單檢討，不改歷史
            need_gap = not doc.get("gap")
            if not (need_short or need_gap):
                continue
            prev = [d for d in dates if d < td][-(screen.SHORT_LOOK + 1):]
            snaps = [s for s in (store.load(d) for d in prev) if s]
            if len(snaps) < cfg["criteria"]["avg_days"] + 1:
                continue
            changed = False
            if need_short:
                res = screen.run_screen_short(sc, snaps, {}, sectors, td, {}) or {}
                new = res.get("picks", [])
                old = [p["symbol"] for p in doc.get("shorts", [])]
                if [p["symbol"] for p in new] != old:
                    doc["shorts"], doc["shortsRefilled"], changed = new, True, True
                    st.info(td + " 做空", {"原本": old, "補算": [p["symbol"] for p in new]})
            if need_gap:
                g = screen.gap_universe(cfg, snaps, {}, load_ext())
                if g:
                    doc["gap"], doc["gapRefilled"], changed = g, True, True
                    st.info(td + " 開盤跳空", f"候選池 {len(g['universe'])} 檔（事後補算）")
            if changed:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh, ensure_ascii=False, indent=1)
                rp = os.path.join(review.REVIEW_DIR, f)
                if os.path.exists(rp):
                    os.remove(rp)
    review.build(cfg)
    return finish(run)


def cmd_diary(cfg, args):
    """複盤日記：富邦 API 抓期貨實際成交＋1 分 K，加密存 docs/data/diary（網站 diary.html 輸入密碼看）。"""
    from dt import diary
    run = Run("diary")
    with run.step("diary") as st:
        entry = diary.run(cfg, day=args.date, session=args.session, log=lambda m: (print(m), run.note(m)))
        if entry:
            st.info("成交筆數", entry["fills"]); st.info("配對交易", entry["summary"]["trades"]); st.info("K 線", len(entry["candles"]))
    return finish(run)


def cmd_optimize(cfg, args):
    """盤後策略優化：3 年回測現行參數與單一參數變體，建議寫進 docs/data/optimize.json（不自動改設定）。"""
    from dt import optimize
    run = Run("optimize")
    sectors = S.load_sectors(run, cfg)
    with run.step("backtest") as st:
        doc = optimize.run(cfg, sectors, progress=lambda i, n: print(f"  {i}/{n}", flush=True))
        for side in [k for k in ("long", "short") if k in doc]:
            st.info(("做多" if side == "long" else "做空") + "現行", doc[side]["base"])
            st.info(("做多" if side == "long" else "做空") + "結論", doc[side]["note"])
        os.makedirs(os.path.join("docs", "data"), exist_ok=True)
        with open(os.path.join("docs", "data", "optimize.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    for side in [k for k in ("long", "short") if k in doc]:
        run.note(("做多：" if side == "long" else "做空：") + doc[side]["note"])
    return finish(run)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("snapshot"); p.add_argument("--date"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("screen"); p.add_argument("--date"); p.add_argument("--no-notify", action="store_true")
    p.add_argument("--skip-if-done", action="store_true")
    p.add_argument("--next", action="store_true", help="選「最新快照的下一個交易日」的候選（前一晚先跑）")
    p = sub.add_parser("diagnose"); p.add_argument("--notify", action="store_true")
    p = sub.add_parser("backfill"); p.add_argument("--days", type=int, default=10)
    p = sub.add_parser("explain"); p.add_argument("codes", nargs="+")
    sub.add_parser("web")
    sub.add_parser("extra")
    sub.add_parser("live")
    sub.add_parser("futnight")
    sub.add_parser("afternoon")
    p = sub.add_parser("backtest"); p.add_argument("--days", type=int)
    p = sub.add_parser("backfill-inst"); p.add_argument("--days", type=int, default=130)
    sub.add_parser("optimize")
    sub.add_parser("rereview")
    p = sub.add_parser("diary"); p.add_argument("--date"); p.add_argument("--session", choices=["day", "night"], default="day")
    args = ap.parse_args()
    cfg = load_cfg()
    fn = {"snapshot": cmd_snapshot, "screen": cmd_screen, "diagnose": cmd_diagnose,
          "backfill": cmd_backfill, "explain": cmd_explain, "web": cmd_web, "extra": cmd_extra, "live": cmd_live,
          "futnight": cmd_futnight, "afternoon": cmd_afternoon, "diary": cmd_diary,
          "backtest": cmd_backtest, "backfill-inst": cmd_backfill_inst, "optimize": cmd_optimize, "rereview": cmd_rereview}[args.cmd]
    sys.exit(fn(cfg, args))


if __name__ == "__main__":
    main()
