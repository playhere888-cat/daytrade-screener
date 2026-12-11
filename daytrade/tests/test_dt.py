from unittest import mock
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dt import screen, sources as S, store, output
from dt.debug import Run, StepError

CFG = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json"), encoding="utf-8"))


def q(code, close, high, low, vol, val, prev, mk="TWSE", name=None):
    return {"code": code, "name": name or code, "market": mk, "open": close, "high": high, "low": low,
            "close": close, "volume": vol, "value": val, "change": round(close - prev, 2), "prev_close": prev}


def make_snaps():
    """7 天；昨天(最後一天)：AAA 符合、BBB 量不夠、CCC 被處置、DDD 跌停、EEE 同族群也符合"""
    base = {"AAA": (100, 1_000_000), "BBB": (50, 1_000_000), "CCC": (80, 1_000_000), "DDD": (60, 1_000_000), "EEE": (200, 500_000)}
    snaps = []
    for d in range(6):  # 前 6 天：每天振幅 ~4%
        quotes = {}
        for i, (c, (px, vol)) in enumerate(base.items()):
            quotes[c] = q(c, px, px * 1.02, px * 0.98, vol, px * vol, px)
        snaps.append({"date": f"2026-12-0{d + 1}", "quotes": quotes, "inst": {}})
    y = {}
    y["AAA"] = q("AAA", 105, 106, 101, 4_000_000, 4.1e8, 100)     # 量4倍、成交4.1億、收在高檔
    y["BBB"] = q("BBB", 52, 53, 50, 1_500_000, 7.8e7, 50)         # 量1.5倍 → 失敗
    y["CCC"] = q("CCC", 84, 86, 81, 4_000_000, 3.4e8, 80)         # 符合但被處置
    y["DDD"] = q("DDD", 54, 60, 54, 4_000_000, 1.8e8, 60)         # 跌停 -10%、成交額也不足
    y["EEE"] = q("EEE", 210, 212, 202, 2_000_000, 4.2e8, 200)     # 量4倍、收在高檔
    snaps.append({"date": "2026-12-07", "quotes": y, "inst": {"AAA": {"foreign": 500, "trust": 0}}})
    return snaps


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.cwd = os.getcwd(); os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)

    def test_num_roc(self):
        self.assertEqual(S.num("1,234.5"), 1234.5); self.assertEqual(S.num("+2.0"), 2.0)
        self.assertIsNone(S.num("--")); self.assertIsNone(S.num("除息"))
        self.assertEqual(S.roc_date("115/12/07"), "2026-12-07"); self.assertEqual(S.roc_date("1151207"), "2026-12-07")
        self.assertEqual(S.roc_date("20261207"), "2026-12-07"); self.assertEqual(S.roc_date("2026/12/07"), "2026-12-07")
        self.assertIsNone(S.roc_date("abc"))

    def test_resolve(self):
        run = Run("t")
        with run.step("x") as st:
            keys = ["證券代號", "外陸資買賣超股數(不含外資自營商)", "外資自營商買賣超股數", "投信買賣超股數"]
            al = CFG["field_aliases"]["inst"]
            self.assertEqual(S.resolve(st, keys, al["foreign"]), "外陸資買賣超股數(不含外資自營商)")
            self.assertEqual(S.resolve(st, keys, al["trust"]), "投信買賣超股數")
            k2 = ["Foreign Dealers-Difference", "Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference", "Investment Trust-Difference"]
            self.assertEqual(S.resolve(st, k2, al["foreign"]), k2[1])
            self.assertEqual(S.resolve(st, k2, al["trust"]), "Investment Trust-Difference")
            self.assertIsNone(S.resolve(st, ["a", "b"], ["zzz"]))

    def test_extract_rows(self):
        self.assertEqual(S.extract_rows([{"a": 1}, 3]), [{"a": 1}])
        self.assertEqual(S.extract_rows({"fields": ["證券 代號", "x"], "data": [["1", "2"]]}), [{"證券代號": "1", "x": "2"}])
        obj = {"tables": [{"fields": ["a"], "data": [["1"], ["2"]]}, {"fields": ["證券代號", "收盤價"], "data": [["2330", "1"]]}]}
        self.assertEqual(len(S.extract_rows(obj)), 2)
        self.assertEqual(S.extract_rows(obj, must="收盤價")[0]["證券代號"], "2330")
        self.assertEqual(S.extract_rows({"aaData": [["1101", "台泥", "30", "+1"]]})[0]["代號"], "1101")
        self.assertEqual(S.extract_rows({"stat": "沒資料"}), [])

    def test_tick_and_plan(self):
        self.assertEqual(screen.tick(9.5), .01); self.assertEqual(screen.tick(100), .5); self.assertEqual(screen.tick(1200), 5)
        self.assertEqual(screen.round_down(103.7), 103.5)

    def test_normalize_quotes_ok_and_missing(self):
        run = Run("t")
        rows = [{"Code": "2330", "Name": "台積電", "TradeVolume": "1,000", "TradeValue": "600,000", "OpeningPrice": "600",
                 "HighestPrice": "610", "LowestPrice": "598", "ClosingPrice": "605", "Change": "+5.0"},
                {"Code": "00878", "Name": "ETF", "TradeVolume": "1", "TradeValue": "1", "HighestPrice": "1", "LowestPrice": "1", "ClosingPrice": "1", "Change": "0"}]
        res = {}
        with run.step("ok") as st:
            res = S.normalize_quotes(st, CFG, rows, "TWSE", None)
        self.assertEqual(list(res), ["2330"]); self.assertEqual(res["2330"]["prev_close"], 600.0)
        with run.step("bad") as st:
            S.normalize_quotes(st, CFG, [{"X": 1, "Y": 2}], "TWSE", None)
        bad = run.steps[-1]
        self.assertEqual(bad.status, "error"); self.assertIn("實際欄位", bad.error); self.assertTrue(bad.hints)
        with run.step("date") as st:   # 日期不符
            S.normalize_quotes(st, CFG, [dict(rows[0], Date="1151201")], "TWSE", "2026-12-07")
        self.assertEqual(run.steps[-1].status, "error"); self.assertIn("最近交易日", run.steps[-1].error)

    def test_unexpected_exception_has_traceback(self):
        run = Run("t")
        with run.step("boom") as st:
            1 / 0
        self.assertEqual(run.steps[0].status, "error"); self.assertIn("ZeroDivisionError", run.steps[0].error)

    def test_fetch_first_fallback(self):
        calls = []
        def fake(st, url, cfg):
            calls.append(url)
            if "bad" in url: raise StepError("boom " + url)
            return {"stat": "OK", "fields": ["a"], "data": [["1"]]}
        old = S.get_json; S.get_json = fake
        try:
            cfg = {"endpoints": {"k": ["http://bad/{x}", "http://good/{x}"]}}
            run = Run("t")
            out = None
            with run.step("s") as st:
                out = S.fetch_first(st, cfg, "k", x="1")
            self.assertEqual(out[1], "http://good/1"); self.assertEqual(run.steps[0].status, "warn")
            cfg2 = {"endpoints": {"k": ["http://bad/1"]}}
            with run.step("s2") as st:
                S.fetch_first(st, cfg2, "k")
            self.assertEqual(run.steps[1].status, "error")
        finally:
            S.get_json = old

    def test_full_delivery(self):
        # 櫃買 cmode：只留變更交易＝Ｙ/Y 的（全形半形都要認），停止交易的不算
        rows = [{"SecuritiesCompanyCode": "2067", "AlteredTrading": "Ｙ", "SuspensionOfTrading": ""},
                {"SecuritiesCompanyCode": "4804", "AlteredTrading": "", "SuspensionOfTrading": "Ｙ"},
                {"SecuritiesCompanyCode": "3629", "AlteredTrading": "Y", "SuspensionOfTrading": ""},
                {"SecuritiesCompanyCode": "9999", "AlteredTrading": "N", "SuspensionOfTrading": ""}]
        run = Run("t")
        with run.step("s") as st:
            got = S._altered_codes(st, CFG, rows)
        self.assertEqual(got, {"2067", "3629"})
        with run.step("s2") as st:  # 旗標欄位不見了 → 大聲失敗，不能默默全放行
            S._altered_codes(st, CFG, [{"SecuritiesCompanyCode": "2067"}])
        self.assertEqual(run.steps[-1].status, "error")

        def fake(st, cfg, key, **k):
            if key == "twse_full_delivery":
                return [{"證券代號": "1213"}, {"證券代號": "2314"}], "u", {}
            return rows, "u", {}
        old = S.fetch_first; S.fetch_first = fake
        try:
            codes, failed = S.fetch_full_delivery(Run("t"), CFG)
            self.assertEqual(codes, {"1213", "2314", "2067", "3629"}); self.assertEqual(failed, [])

            def fake2(st, cfg, key, **k):
                if key == "tpex_full_delivery":
                    raise StepError("boom")
                return fake(st, cfg, key, **k)
            S.fetch_first = fake2
            codes, failed = S.fetch_full_delivery(Run("t"), CFG)
            self.assertEqual(codes, {"1213", "2314"}); self.assertEqual(failed, ["上櫃"])  # 一邊掛掉保留另一邊

            S.fetch_first = lambda st, cfg, key, **k: (_ for _ in ()).throw(StepError("boom"))
            codes, failed = S.fetch_full_delivery(Run("t"), CFG)
            self.assertIsNone(codes); self.assertEqual(failed, ["上市", "上櫃"])
        finally:
            S.fetch_first = old

    def test_outlook_wave_fib(self):
        from dt import outlook as OL
        # 合成五波：100→160→130→230→190→260，之後 A→200、B→230、C→170
        seg = [(100, 160), (160, 130), (130, 230), (230, 190), (190, 260), (260, 200), (200, 230), (230, 170)]
        closes = []
        for a, b in seg:
            closes += [a + (b - a) * i / 10 for i in range(10)]
        closes.append(170)
        dates = [f"d{i}" for i in range(len(closes))]
        w = OL.wave_count(dates, closes)
        imp = w["impulse"]
        self.assertIsNotNone(imp)
        self.assertEqual([p["price"] for p in imp["points"]], [100, 160, 130, 230, 190, 260])
        self.assertTrue(imp["up"])
        corr = w["correction"]
        self.assertEqual(corr["a_end"]["price"], 200)
        self.assertEqual(corr["b_end"]["price"], 230)
        self.assertEqual(corr["c_targets"][1]["price"], 170)  # C = 1.0×A
        fib = OL.fib_block(100, 260, 170)
        self.assertEqual(fib["retr"][1]["price"], 260 - 160 * 0.382)
        self.assertEqual(fib["nearest_retr"]["ratio"], 0.618)  # 170 距 161.12 最近（50% 位在 180）
        # 違反規則的形狀（第3波最短）不能被選為推動波
        bad = [100, 160, 130, 150, 140, 260]
        score, why = OL._impulse_score(bad)
        self.assertIsNone(score)
        # 偏向分數：美股大跌＋VIX 飆升 → 偏空
        us = {"^SPX": {"chg": -3.0}, "^NDQ": {"chg": -3.5}, "^SOX": {"chg": -5.0}, "^VIX": {"chg": 30.0}}
        sc, label, _ = OL.bias_score(us, -1.0, w)
        self.assertEqual(label, "偏空"); self.assertLess(sc, -30)
        from dt import output
        line = output._outlook_line({"bias": {"score": sc, "label": label}, "us": us, "night_chg": -1.0})
        self.assertIn("偏空", line); self.assertIn("費半 -5.00%", line)

    def test_outlook_forecasts_and_options(self):
        from dt import outlook
        closes = [100, 160, 130, 230, 190, 260, 200, 230, 170, 185]
        dates = [f"2026-01-{i + 1:02d}" for i in range(len(closes))]
        w = outlook.wave_count(dates, closes)
        scales = outlook.scale_states(dates, closes)
        wf = outlook.wave_forecast(185, w, scales)
        self.assertIn("尺度同向", wf["agree"])
        self.assertTrue(wf["targets"])
        ff = outlook.fib_forecast(185, w, closes)
        self.assertTrue(ff["zones"])
        self.assertTrue(ff["ladder"])
        self.assertTrue(any(z["strong"] for z in ff["zones"]) or ff["zones"])
        bear = outlook.options_plan(185, {"score": -100, "label": "偏空"}, wf, ff, None, 118.0)
        self.assertIn("賣權價差", bear["plans"][0]["name"])
        self.assertIn("Put", bear["plans"][0]["structure"])
        neut = outlook.options_plan(185, {"score": 0, "label": "中性"}, wf, ff,
                                    {"atm": 18500, "straddle": 200, "implied_move_pct": 1.1, "iv": 18, "expiry": "2026-01-21", "days": 2}, None)
        self.assertIn("鐵兀鷹", neut["plans"][0]["name"])
        self.assertTrue(any("3 天" in c for c in neut["context"]))
        bull = outlook.options_plan(185, {"score": 80, "label": "偏多"}, wf, ff, None, None)
        self.assertIn("買權", bull["plans"][0]["name"])

    def test_outlook_pick_cap(self):
        from dt import outlook as OL
        cfg = {"outlook_filter": {"enabled": True, "tiers": [[-80, 2], [-50, 4], [-30, 6]]}}
        self.assertEqual(OL.pick_cap(-100, cfg)[0], 2)
        self.assertEqual(OL.pick_cap(-80, cfg)[0], 2)
        self.assertEqual(OL.pick_cap(-65, cfg)[0], 4)
        self.assertEqual(OL.pick_cap(-30, cfg)[0], 6)
        self.assertIsNone(OL.pick_cap(-29, cfg)[0])
        self.assertIsNone(OL.pick_cap(50, cfg)[0])
        self.assertIsNone(OL.pick_cap(-100, {"outlook_filter": {"enabled": False}})[0])
        # 套用：偏空 -85 時 8 檔減為 2 檔；--next 與美股資料太舊時不套用
        import run as R
        from types import SimpleNamespace
        mk = lambda: {"picks": [{"symbol": str(i), "rank": i} for i in range(1, 9)]}
        od = {"bias": {"score": -85, "label": "偏空"}, "us": {"^SPX": {"date": "2026-12-10"}}}
        res, warns = mk(), []
        R.apply_outlook_cap(Run("t"), cfg, res, od, "2026-12-11", SimpleNamespace(next=False), warns)
        self.assertEqual([p["rank"] for p in res["picks"]], [1, 2])
        self.assertEqual(res["outlook_filter"]["before"], 8)
        self.assertTrue(any("減為 2 檔" in w for w in warns))
        res2 = mk()
        with mock.patch.object(R, "datetime", wraps=R.datetime) as fdt:   # 前一晚（12/10）預選 12/11：不套用
            fdt.now.return_value = R.datetime(2026, 12, 10, 18, 40, tzinfo=R.TZ)
            fdt.fromisoformat = R.datetime.fromisoformat
            R.apply_outlook_cap(Run("t"), cfg, res2, od, "2026-12-11", SimpleNamespace(next=True), [])
            self.assertEqual(len(res2["picks"]), 8)
            fdt.now.return_value = R.datetime(2026, 12, 11, 6, 10, tzinfo=R.TZ)   # 當天 06:05 的 --next：要套用
            res2b = mk()
            R.apply_outlook_cap(Run("t"), cfg, res2b, od, "2026-12-11", SimpleNamespace(next=True), [])
            self.assertEqual(len(res2b["picks"]), 2)
        res3 = mk()
        R.apply_outlook_cap(Run("t"), cfg, res3, od, "2026-12-21", SimpleNamespace(next=False), [])
        self.assertEqual(len(res3["picks"]), 8)  # 美股資料距交易日 11 天，不套用
        # 收緊版：≤-80 歸零、limGap 排序（進場離漲停遠者優先，原 rank 保留）
        cfg2 = {"outlook_filter": {"enabled": True, "tiers": [[-80, 0], [-50, 2], [-30, 4]], "mode": "limgap"}}
        self.assertEqual(OL.pick_cap(-100, cfg2)[0], 0)
        self.assertEqual(OL.pick_cap(-65, cfg2)[0], 2)
        self.assertEqual(OL.pick_cap(-30, cfg2)[0], 4)
        res4, warns4 = mk(), []
        R.apply_outlook_cap(Run("t"), cfg2, res4, od, "2026-12-11", SimpleNamespace(next=False), warns4)
        self.assertEqual(res4["picks"], [])
        self.assertTrue(any("強偏空不做多" in w for w in warns4))
        self.assertEqual(res4["outlook_filter"]["cut"], [str(i) for i in range(1, 9)])
        mk2 = lambda: {"picks": [
            {"symbol": "A", "rank": 1, "prevClose": 100.0, "entryPrice": 108.0},   # limGap≈1.9
            {"symbol": "B", "rank": 2, "prevClose": 100.0, "entryPrice": 101.0},   # limGap≈8.9
            {"symbol": "C", "rank": 3, "prevClose": 100.0, "entryPrice": 104.0},   # limGap≈5.8
            {"symbol": "D", "rank": 4, "prevClose": 100.0, "entryPrice": 109.0}]}  # limGap≈0.9
        od2 = {"bias": {"score": -65, "label": "偏空"}, "us": {"^SPX": {"date": "2026-12-10"}}}
        res5 = mk2()
        R.apply_outlook_cap(Run("t"), cfg2, res5, od2, "2026-12-11", SimpleNamespace(next=False), [])
        self.assertEqual([p["symbol"] for p in res5["picks"]], ["B", "C"])
        self.assertEqual(res5["outlook_filter"]["kept"], ["B", "C"])
        self.assertEqual(res5["outlook_filter"]["cut"], ["A", "D"])

    def test_screen_pipeline(self):
        snaps = make_snaps()
        excl = {"twse_punish": {"CCC"}, "twse_notice": set(), "tpex_disposal": set(), "full_delivery": None}
        sectors = {"AAA": "半導體", "EEE": "半導體", "BBB": "航運", "CCC": "半導體", "DDD": "航運"}
        cfg = json.loads(json.dumps(CFG)); cfg["criteria"]["amp5_min"] = 3.0
        cfg.setdefault("long", {})["w_inst"] = 1.5            # 測加分機制（正式設定法人不加分）
        res = screen.run_screen(cfg, snaps, excl, sectors, "2026-12-08")
        syms = [p["symbol"] for p in res["picks"]]
        self.assertEqual(sorted(syms), ["AAA", "EEE"], res["funnel"])
        a = next(p for p in res["picks"] if p["symbol"] == "AAA")
        self.assertEqual(a["rank"], 1)                       # 外資買超 + 族群帶頭 → 排第一
        self.assertIn("族群帶頭", a["tags"]); self.assertIn("外資買超", a["tags"])
        self.assertEqual(a["entryPrice"], 106.5)             # 昨高 106 + 一檔 0.5
        self.assertLess(a["stopPrice"], a["entryPrice"]); self.assertGreater(a["targetPrice"], a["entryPrice"])
        self.assertGreaterEqual(a["riskReward"], cfg["price"]["rr_min"])
        self.assertEqual(a["stopPrice"], 103.5)              # 106.5 × (1 − 0.7×4%) 往下取檔
        self.assertEqual((a["openMin"], a["openMax"]), (105.0, 108.0))   # 昨收 105 的平盤～+3%
        self.assertEqual(a["openHi"], 106.0)                 # 開到進場價 106.5 以上算跳空不追
        self.assertEqual(a["tradeDate"], "2026-12-08"); self.assertEqual(a["market"], "TWSE")
        labels = dict(res["funnel"]); self.assertEqual(labels["全市場（普通股）"], 5)
        self.assertEqual(labels["通過：成交金額"], 3); self.assertEqual(labels["通過：量能倍數"], 3)
        self.assertEqual(labels["通過：非處置/注意"], 2)
        ex = screen.explain(cfg, "CCC", snaps, excl, sectors); self.assertIn("❌ 非處置/注意", ex); self.assertIn("twse_punish", ex)
        ex = screen.explain(cfg, "BBB", snaps, excl, sectors); self.assertIn("❌ 量能倍數", ex)
        self.assertIn("不在", screen.explain(cfg, "9999", snaps, excl, sectors))

    def test_limit_down_and_rr(self):
        snaps = make_snaps()
        snaps[-1]["quotes"]["DDD"] = q("DDD", 54, 60, 54, 4_000_000, 4e8, 60)  # 成交額夠了，但跌停
        res = screen.run_screen(CFG, snaps, {}, {}, "2026-12-08")
        self.assertNotIn("DDD", [p["symbol"] for p in res["picks"]])
        self.assertIn("❌ 昨日未跌停", screen.explain(CFG, "DDD", snaps, {}, {}))

    def test_daytrade_allowed_and_extras(self):
        snaps = make_snaps()
        sectors = {"AAA": "半導體", "EEE": "半導體"}
        cfg = json.loads(json.dumps(CFG)); cfg["criteria"]["amp5_min"] = 3.0
        ext = {"AAA": {"dt": True, "revYoY": 35.0}, "EEE": {"dt": False}}
        res = screen.run_screen(cfg, snaps, {}, sectors, "2026-12-08", ext)
        self.assertNotIn("EEE", [p["symbol"] for p in res["picks"]])                  # 不可現股當沖 → 剔除
        a = next(p for p in res["picks"] if p["symbol"] == "AAA")
        self.assertIn("營收成長", a["tags"]); self.assertIn("月營收年增35%", a["reason"])
        lo, hi = a["posMax"]; self.assertGreater(lo, 0); self.assertAlmostEqual(hi, lo * 2, delta=1)
        self.assertIn("❌ 可現股當沖", screen.explain(cfg, "EEE", snaps, {}, sectors, ext))
        self.assertIn("✅ 可現股當沖: 無資料", screen.explain(cfg, "AAA", snaps, {}, sectors, {}))   # 沒資料不擋
        self.assertEqual(screen.dt_check({"dt": True, "dts": True}, short=True), ("暫停先賣後買", False))
        self.assertEqual(screen.dt_check({"dt": True, "dts": True}), ("可", True))

    def test_short_weak_patterns(self):
        sc = screen.short_cfg({})
        Q = lambda c, h, l, v, pc: {"close": c, "high": h, "low": l, "volume": v, "prev_close": pc}
        # 收弱
        self.assertEqual(screen.weak_pattern(Q(97, 100, 96.5, 10, 100), [], -3.0, 0.14, sc), "收弱")
        # 放量不漲：前一天 +7%，昨天量更大、+0.5%、收在下半
        prev = Q(107, 107, 101, 100, 100)
        self.assertEqual(screen.weak_pattern(Q(107.5, 110, 106, 150, 107), [prev], 0.47, 0.375, sc), "放量不漲")
        self.assertIsNone(screen.weak_pattern(Q(107.5, 110, 106, 80, 107), [prev], 0.47, 0.375, sc))   # 量沒放大
        # 假突破：前 20 日高 105，盤中 108 收 103
        look = [Q(100, 105 if i == 10 else 102, 98, 10, 100) for i in range(20)]
        self.assertEqual(screen.weak_pattern(Q(103, 108, 102, 30, 102), look[-5:], 0.98, 0.17, sc, look), "假突破")
        self.assertIsNone(screen.weak_pattern(Q(106, 108, 102, 30, 102), look[-5:], 3.9, 0.67, sc, look))    # 收在高點上方＝真突破

    def test_quotes_fallback_when_openapi_stale(self):
        old_ff, old_bd = S.fetch_first, S.fetch_by_date
        S.fetch_first = lambda st, cfg, key, **k: ([{"Code": "2330", "Name": "台積電", "HighestPrice": "2", "LowestPrice": "1", "ClosingPrice": "1.5",
                                                     "TradeVolume": "10", "TradeValue": "15", "Date": "1151208"}], "u", None)
        S.fetch_by_date = lambda run, cfg, market, d: {"2330": {"code": "2330", "close": 9.0}} if d.isoformat() == "2026-12-09" else {}
        try:
            cfg = json.loads(json.dumps(CFG)); cfg["endpoints"]["twse_quotes_by_date"] = ["x"]
            run = Run("t")
            out = S.fetch_quotes(run, cfg, "twse", "2026-12-09")
            self.assertEqual(out["2330"]["close"], 9.0)
            self.assertEqual(run.steps[0].status, "warn")
        finally:
            S.fetch_first, S.fetch_by_date = old_ff, old_bd

    def test_outputs_and_notify_text(self):
        snaps = make_snaps()
        res = screen.run_screen(CFG, snaps, {}, {"AAA": "半導體"}, "2026-12-08")
        run = Run("screen"); run.funnel = res["funnel"]
        with run.step("bad") as st: st.fail("x")
        output.write_outputs("2026-12-08", res, None, ["測試警示"])
        self.assertTrue(os.path.exists("docs/index.html")); data = json.load(open("docs/picks.json", encoding="utf-8"))
        self.assertTrue(data["picks"]); txt = output.notify_text("2026-12-08", res, None, ["測試警示"], run)
        self.assertIn("進 ", txt); self.assertIn("🔧", txt); self.assertIn("**當沖候選", txt); self.assertNotIn("<b>", txt)
        output.write_outputs("2026-12-08", res, "歷史快照不足", [])
        self.assertIn("今天資料不足、暫不出候選", open("docs/index.html", encoding="utf-8").read())
        self.assertIn("今天資料不足", output.notify_text("2026-12-08", None, "歷史快照不足", [], run))

    def test_discord_chunks_and_missing_webhook(self):
        long_text = "\n".join(f"第{i}行 " + "x" * 100 for i in range(60))
        chunks = output._chunks(long_text)
        self.assertGreater(len(chunks), 1)
        for c in chunks: self.assertLessEqual(len(c), 1900)
        self.assertEqual("\n".join(chunks), long_text)
        self.assertEqual(output._chunks("a" * 5000), ["a" * 1900, "a" * 1900, "a" * 1200])
        run = Run("screen")
        old = os.environ.pop("DISCORD_WEBHOOK_URL", None)
        try:
            self.assertFalse(output.send_discord(run, "hi"))
        finally:
            if old is not None: os.environ["DISCORD_WEBHOOK_URL"] = old

    def test_debug_report_and_secret_redaction(self):
        run = Run("unit")
        with run.step("a") as st: st.warn("url https://api.telegram.org/bot123:ABCdef_ghi/sendMessage"); st.hint("試試看")
        with run.step("dc") as st: st.warn("hook https://discord.com/api/webhooks/123456789/DCTOKENsecret-abc_123")
        with run.step("b", critical=True) as st: raise StepError("壞了 token=SECRET123")
        run.funnel = [("全部", 5)]; run.write()
        js = open("docs/debug-unit.json", encoding="utf-8").read(); page = open("docs/debug-unit.html", encoding="utf-8").read()
        for t in (js, page): self.assertNotIn("ABCdef_ghi", t); self.assertNotIn("SECRET123", t); self.assertNotIn("DCTOKENsecret", t)
        self.assertIn("篩選漏斗", page); self.assertTrue(os.path.exists("docs/debug.html"))
        self.assertEqual(len(run.failed_critical()), 1); self.assertEqual(len(run.problems()), 3)

    def test_store_roundtrip_and_prune(self):
        for i in range(5):
            store.save({"date": f"2026-12-0{i + 1}", "fingerprint": "x", "quotes": {}, "inst": {}}, keep=3)
        self.assertEqual(store.dates(), ["2026-12-03", "2026-12-04", "2026-12-05"])
        self.assertEqual(store.latest_before("2026-12-05")["date"], "2026-12-04")
        self.assertTrue(os.path.exists(os.path.join("data", "snapshots", "2026-12-05.json.gz")))

    def test_store_legacy_migrate_and_corrupt(self):
        os.makedirs(os.path.join("data", "snapshots"))
        with open(os.path.join("data", "snapshots", "2026-12-01.json"), "w", encoding="utf-8") as f:
            json.dump({"date": "2026-12-01", "quotes": {"2330": {"close": 100}}, "inst": {}}, f)
        with open(os.path.join("data", "snapshots", "2026-12-02.json"), "w", encoding="utf-8") as f:
            f.write("{壞掉的 json")
        self.assertEqual(store.load("2026-12-01")["quotes"]["2330"]["close"], 100)   # 舊格式可讀
        self.assertIsNone(store.load("2026-12-02"))                                  # 壞檔回 None 不掛掉
        self.assertEqual(store.migrate_legacy(), 1)                                  # 只轉好的那天
        self.assertTrue(os.path.exists(os.path.join("data", "snapshots", "2026-12-01.json.gz")))
        self.assertFalse(os.path.exists(os.path.join("data", "snapshots", "2026-12-01.json")))
        self.assertEqual(store.load("2026-12-01")["date"], "2026-12-01")
        self.assertEqual(store.dates(), ["2026-12-01", "2026-12-02"])

    def test_backfill_parse_mi_index(self):
        payload = {"stat": "OK", "tables": [
            {"title": "x", "fields": ["指數", "收盤指數"], "data": [["a", "1"]]},
            {"title": "每日收盤行情", "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌(+/-)", "漲跌價差"],
             "data": [["2330", "台積電", "1,000", "10", "600,000", "600", "610", "598", "595", "<p style= color:green>-</p>", "5.00"],
                      ["2317", "鴻海", "2,000", "20", "200,000", "100", "103", "99", "102", "<p style= color:red>+</p>", "2.00"]]}]}
        old = S.get_json; S.get_json = lambda st, url, cfg: payload
        try:
            from datetime import date
            cfg = json.loads(json.dumps(CFG)); cfg["min_rows"] = {"twse": 1}
            out = S.fetch_by_date(Run("t"), cfg, "twse", date(2026, 12, 4))
        finally:
            S.get_json = old
        self.assertEqual(out["2330"]["prev_close"], 600.0); self.assertEqual(out["2317"]["prev_close"], 100.0)
        self.assertEqual(out["2330"]["value"], 600000.0)

    def test_trading_date(self):
        def fake(st, cfg, key, **fmt):
            return [{"日期": "115/12/04"}, {"日期": "115/12/07"}], "u", {}
        old = S.fetch_first; S.fetch_first = fake
        try:
            from datetime import date
            self.assertEqual(S.get_trading_date(Run("t"), CFG, today=date(2026, 12, 7)), "2026-12-07")
            # 月統計還停在 12/07，但 12/08 的收盤行情已經有了 → 用 12/08；沒有 → 維持 12/07
            oldb = S.fetch_by_date
            S.fetch_by_date = lambda run, cfg, mk, d: {str(i): {} for i in range(900)}
            self.assertEqual(S.get_trading_date(Run("t"), CFG, today=date(2026, 12, 8)), "2026-12-08")
            S.fetch_by_date = lambda run, cfg, mk, d: {}
            self.assertEqual(S.get_trading_date(Run("t"), CFG, today=date(2026, 12, 8)), "2026-12-07")
            S.fetch_by_date = oldb
        finally:
            S.fetch_first = old


if __name__ == "__main__":
    unittest.main(verbosity=2)


class InstByDate(unittest.TestCase):
    def test_live_quotes(self):
        from dt import live as L
        mon = L.Monitor({}, L.live_cfg({}))
        mon.feed_quote(L.parse_msg({"c": "2330", "z": "1050", "y": "1000", "o": "1010", "h": "1060", "l": "1005", "v": "12345", "t": "10:01:02"}))
        self.assertEqual(mon.quotes["2330"]["p"], 1050.0)
        self.assertEqual(mon.quotes["2330"]["chg"], 5.0)
        mon.feed_quote(L.parse_msg({"c": "1101", "z": "-", "y": "24.2"}))
        self.assertNotIn("1101", mon.quotes)  # 無成交價不記錄

    def test_twse_t86_by_name(self):
        obj = {"stat": "OK", "fields": ["證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
                                        "外陸資買賣超股數(不含外資自營商)", "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
                                        "投信買進股數", "投信賣出股數", "投信買賣超股數", "自營商買賣超股數"],
               "data": [["2330", "台積電", "1", "2", "-1,000", "0", "0", "0", "5", "0", "5,000", "0"]]}
        old = S.get_json; S.get_json = lambda st, url, cfg: obj
        try:
            out = S.fetch_inst_twse_by_date(Run("t"), {}, "2026-08-03")
        finally:
            S.get_json = old
        self.assertEqual(out["2330"], {"foreign": -1000.0, "trust": 5000.0})
