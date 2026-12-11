import json, os, sys, tempfile, unittest
from datetime import datetime, timedelta
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dt import live
from dt.debug import TZ

LC = live.live_cfg({})


def msg(code, z, v, y=100.0, b="99.5_", a="100.5_"):
    return {"c": code, "n": code, "z": z, "v": str(v), "y": str(y), "b": b, "a": a}


class FakeClock:
    def __init__(self, t): self.t = t
    def now(self): return self.t
    def sleep(self, s): self.t += timedelta(seconds=s)


class FakeMis:
    def __init__(self, clock, script): self.clock, self.script, self.calls, self.ready = clock, script, [], True
    def fetch(self, exch):
        self.calls.append(self.clock.now())
        return b"{}", self.script(self.clock.now())


class TLive(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.cwd = os.getcwd(); os.chdir(self.d)
        os.environ.pop("DISCORD_WEBHOOK_URL", None)

    def tearDown(self):
        os.chdir(self.cwd)

    def T(self):
        return {"AAA": {"name": "A", "side": "long", "entry": 102.0, "stop": 100.0, "target": 105.0, "ex": "tse"}}

    def test_parse_msg_bad_volume_and_mid(self):
        q = live.parse_msg(msg("AAA", "-", "-"))
        self.assertEqual(q["v"], 0); self.assertTrue(q["est"]); self.assertEqual(q["z"], 100.0)
        self.assertFalse(live.parse_msg(msg("AAA", "101", 5))["est"])

    def test_estimated_price_does_not_trigger(self):
        mon = live.Monitor(self.T(), LC)
        q = live.parse_msg(msg("AAA", "-", 0, b="110_", a="111_"))  # 中間價 110.5 > 進場、> +9%
        self.assertEqual(mon.feed(q, 0), [])
        out = mon.feed(live.parse_msg(msg("AAA", "102", 10)), 15)
        self.assertTrue(any("進場價到了" in t for t in out)); self.assertTrue(any("跳空" in t for t in out))

    def test_entry_stop_target_sequence(self):
        mon = live.Monitor(self.T(), LC)
        self.assertEqual(mon.feed(live.parse_msg(msg("AAA", "101", 10)), 0), [])
        self.assertTrue(any("接近" in t for t in mon.feed(live.parse_msg(msg("AAA", "101.6", 11)), 15)))
        out = mon.feed(live.parse_msg(msg("AAA", "102", 12)), 30)
        self.assertTrue(any("進場價到了" in t and "跳空" not in t for t in out))
        self.assertTrue(any("到達目標" in t for t in mon.feed(live.parse_msg(msg("AAA", "105", 13)), 45)))
        self.assertEqual(mon.feed(live.parse_msg(msg("AAA", "105", 13)), 60), [])

    def test_big_trade_ignores_gap(self):
        mon = live.Monitor(self.T(), LC)
        mon.feed(live.parse_msg(msg("AAA", "101", 10)), 0)
        # 10 分鐘沒資料（連線失敗）後累積量大增：不能當成大單
        out = mon.feed(live.parse_msg(msg("AAA", "101", 10 + 1000)), 600)
        self.assertFalse(any("💰" in t for t in out))
        out = mon.feed(live.parse_msg(msg("AAA", "101.5", 10 + 1000 + 600)), 615)  # 15 秒 600 張×101.5 ≈ 6 千萬
        self.assertTrue(any("💰" in t for t in out))

    def test_threshold_scales_with_average_value(self):
        T = {"AAA": {"name": "A", "side": None, "ex": "tse", "avgVal": 2e8},      # 均量 2 億 → 下限 3000 萬
             "BBB": {"name": "B", "side": None, "ex": "tse", "avgVal": 1e11},     # 均量 1000 億 → 上限 5 億
             "CCC": {"name": "C", "side": None, "ex": "tse"}}                     # 沒均量 → 固定 5000 萬
        mon = live.Monitor(T, LC)
        self.assertEqual(mon.thr("AAA", "big"), 3e7)
        self.assertEqual(mon.thr("BBB", "big"), 5e8)
        self.assertEqual(mon.thr("CCC", "big"), 5e7)

    def test_bid_wall_alert_once(self):
        T = {"AAA": {"name": "A", "side": None, "ex": "tse", "avgVal": 2e8}}
        mon = live.Monitor(T, LC)
        m = dict(msg("AAA", "100", 10), b="99.5_99_", g="300_5_", a="100.5_", f="3_")   # 300 張 × 99.5 ≈ 2985 萬 ≥ 2000 萬
        out = mon.feed(live.parse_msg(m), 1000)
        self.assertTrue(any("委買大單" in x for x in out))
        self.assertFalse(any("委買大單" in x for x in mon.feed(live.parse_msg(m), 1015)))   # 同價位 10 分鐘內不重複
        self.assertEqual(mon.events[-1]["type"], "wall")

    # ---- 盤中策略 ----
    def _q(self, z, v, h, l, o=100.0, y=100.0):
        return live.parse_msg({"c": "AAA", "n": "A", "z": str(z), "v": str(v), "y": str(y), "o": str(o), "h": str(h), "l": str(l),
                               "b": "", "a": ""})

    def _ts(self, hh, mm):
        return datetime(2026, 12, 10, hh, mm, tzinfo=TZ).timestamp()

    def _mon(self):
        return live.Monitor({"AAA": {"name": "A", "side": "long", "entry": 200.0, "stop": 190.0, "target": 210.0, "ex": "tse", "avgVal": 2e8}}, LC)

    def test_orb_range_recorded_without_trade_price(self):
        # 開盤前幾分鐘 MIS 常回 z="-"（只有中間價）：區間仍要用當日高低記錄
        mon = self._mon()
        mon.feed(self._q(100, 100, 100, 100), self._ts(9, 0))
        est = live.parse_msg({"c": "AAA", "n": "A", "z": "-", "v": "300", "y": "100", "o": "100", "h": "102", "l": "99",
                              "b": "101_", "a": "101.5_"})
        mon.feed(est, self._ts(9, 3))
        st = mon.state["AAA"]
        self.assertEqual((st["orH"], st["orL"]), (102.0, 99.0))
        mon.feed(self._q(101.8, 310, 102, 99), self._ts(9, 5))
        out = mon.feed(self._q(102.5, 900, 102.5, 99), self._ts(9, 6))
        self.assertTrue(any("ORB" in x and "99～102" in x for x in out), out)

    def test_orb_late_breakout_marked(self):
        mon = self._mon()
        mon.feed(self._q(100, 100, 101, 99), self._ts(9, 1))
        mon.feed(self._q(100.5, 200, 101, 99), self._ts(9, 3))
        mon.feed(self._q(100.8, 210, 101, 99), self._ts(9, 6))
        out = mon.feed(self._q(104, 900, 104, 99), self._ts(9, 7))
        self.assertTrue(any("ORB" in x and "不追" in x for x in out), out)

    def test_orb_breakout_with_volume(self):
        mon = self._mon()
        self.assertEqual(mon.feed(self._q(100, 100, 101, 99), self._ts(9, 1)), [])
        mon.feed(self._q(100.5, 200, 101, 99), self._ts(9, 3))
        self.assertFalse(any("ORB" in x for x in mon.feed(self._q(100.8, 210, 101, 99), self._ts(9, 6))))   # 沒突破
        out = mon.feed(self._q(101.5, 600, 101.5, 99), self._ts(9, 7))
        self.assertTrue(any("ORB" in x and "101" in x for x in out), out)
        self.assertFalse(any("ORB" in x for x in mon.feed(self._q(102, 900, 102, 99), self._ts(9, 8))))       # 只通知一次
        self.assertEqual([e["sig"] for e in mon.events if e["type"] == "sig"], ["ORB"])

    def test_orb_after_open_filter_skip_marked(self):
        mon = live.Monitor({"AAA": {"name": "A", "side": "long", "entry": 200.0, "stop": 190.0, "target": 210.0, "ex": "tse",
                                    "avgVal": 2e8, "openMin": 100.0, "openMax": 103.0}}, LC)
        out = mon.feed(self._q(97, 100, 98, 96, o=97), self._ts(9, 1))      # 開低 −3%：今天不做
        self.assertTrue(any("今天不做" in x for x in out), out)
        mon.feed(self._q(97.5, 200, 98, 96, o=97), self._ts(9, 3))
        mon.feed(self._q(97.8, 210, 98, 96, o=97), self._ts(9, 6))
        out = mon.feed(self._q(98.5, 600, 98.5, 96, o=97), self._ts(9, 7))
        self.assertTrue(any("ORB" in x and "僅參考" in x for x in out), out)
        self.assertTrue(mon.events[-1].get("skip"))

    def test_n_pattern(self):
        mon = self._mon()
        mon.feed(self._q(102.5, 1000, 102.5, 99.5), self._ts(9, 11))
        mon.feed(self._q(101.2, 1100, 102.5, 99.5), self._ts(9, 12))    # 回檔 1.3%，守住均價線
        out = mon.feed(self._q(102.6, 1600, 102.6, 99.5), self._ts(9, 13))
        self.assertTrue(any("N字突破" in x for x in out), out)

    def test_n_pattern_fails_below_vwap(self):
        mon = self._mon()
        mon.feed(self._q(102.5, 1000, 102.5, 99.5, o=101), self._ts(9, 11))
        mon.feed(self._q(100.5, 1100, 102.5, 99.5, o=101), self._ts(9, 12))   # 跌破均價線（約 101）→ 不算回檔守住
        out = mon.feed(self._q(102.6, 1600, 102.6, 99.5, o=101), self._ts(9, 13))
        self.assertFalse(any("N字突破" in x for x in out), out)

    def test_vwap_pullback_hold(self):
        mon = self._mon()
        mon.feed(self._q(101, 1000, 101, 99.5), self._ts(9, 11))
        self.assertEqual([x for x in mon.feed(self._q(100.2, 1010, 101, 99.5), self._ts(9, 12)) if "均價線" in x], [])
        out = mon.feed(self._q(100.9, 1020, 101, 99.5), self._ts(9, 13))
        self.assertTrue(any("回測均價線" in x for x in out), out)

    def test_no_strategy_signal_before_0905(self):
        mon = self._mon()
        mon.feed(self._q(100, 100, 100, 99), self._ts(9, 1))
        out = mon.feed(self._q(103, 5000, 103, 99), self._ts(9, 2))
        self.assertFalse(any(k in x for x in out for k in ("ORB", "N字", "均價線")), out)

    def test_entry_near_limit_warns(self):
        mon = live.Monitor({"AAA": {"name": "A", "side": "long", "entry": 108.0, "stop": 105.0, "target": 109.5, "ex": "tse"}}, LC)
        mon.feed(self._q(107, 10, 107, 100), 0)
        out = mon.feed(self._q(108, 20, 108, 100), 15)
        self.assertTrue(any("進場價到了" in x and "接近漲停" in x for x in out), out)

    # ---- 做空訊號 ----
    def _sq(self, z, v, h=None, l=None, o=100.0, y=100.0, b="", g="", a="", f=""):
        return live.parse_msg({"c": "AAA", "n": "A", "z": str(z), "v": str(v), "y": str(y), "o": str(o), "h": str(h or max(z, o)),
                               "l": str(l or min(z, o)), "b": b, "g": g, "a": a, "f": f})

    def _smon(self):
        return live.Monitor({"AAA": {"name": "A", "side": "short", "entry": 95.0, "stop": 99.0, "target": 92.0, "ex": "tse", "avgVal": 2e8}}, LC)

    def test_short_no_signal_before_0915(self):
        mon = self._smon()
        out = mon.feed(self._sq(99, 1000, b="98.9_98.8_98.7_", g="5_5_5_", a="99_99.1_99.2_", f="500_500_500_"), self._ts(9, 5))
        self.assertEqual([x for x in out if "賣壓" in x], [])

    def test_short_ask_pressure(self):
        mon = self._smon()
        out = mon.feed(self._sq(99, 1000, b="98.9_98.8_98.7_", g="50_40_30_", a="99_99.1_99.2_", f="500_400_300_"), self._ts(9, 20))
        self.assertTrue(any("五檔賣壓" in x for x in out), out)

    def test_short_vwap_reject(self):
        mon = self._smon()
        mon.feed(self._sq(99, 1000), self._ts(9, 20))
        mon.feed(self._sq(99.9, 1010), self._ts(9, 21))
        out = mon.feed(self._sq(99.1, 1020), self._ts(9, 22))
        self.assertTrue(any("過不去" in x for x in out), out)

    def test_short_exhaustion(self):
        mon = self._smon()
        mon.feed(self._sq(103, 1000, h=104), self._ts(9, 20))
        mon.feed(self._sq(103.5, 1100, h=104), self._ts(9, 21))
        out = mon.feed(self._sq(103.2, 3000, h=104), self._ts(9, 22))
        self.assertTrue(any("爆量漲不動" in x for x in out), out)

    def test_short_entry_market_open_low_and_crash(self):
        mon = self._smon()
        mon.index = {"z": 99.0, "y": 100.0, "o": 99.2}          # 大盤開低 0.8%
        mon.feed(self._sq(96, 1000, o=96), self._ts(9, 20))
        out = mon.feed(self._sq(95, 1100, o=96), self._ts(9, 21))
        self.assertTrue(any("進場價到了" in x and "大盤開低" in x for x in out), out)
        mon.feed(self._sq(96, 1200, o=96), self._ts(9, 22))
        out = mon.feed(self._sq(94.4, 1300, o=96), self._ts(9, 23))
        self.assertTrue(any("急殺" in x and "不追空" not in x for x in out), out)

    def test_short_pm_fade_bounce(self):
        mon = self._smon()
        mon.index = {"z": 100.5, "y": 100.0, "o": 101.0}        # 大盤開高走低
        mon.feed(self._sq(97, 1000, o=99), self._ts(12, 1))
        mon.feed(self._sq(97.9, 1010, o=99), self._ts(12, 2))
        out = mon.feed(self._sq(97.4, 1020, o=99), self._ts(12, 3))
        self.assertTrue(any("午盤" in x for x in out), out)
        self.assertFalse(any("午盤" in x for x in mon.feed(self._sq(97.0, 1030, o=99), self._ts(12, 4))))

    def test_index_message_sets_market(self):
        self.assertIn("tse_t00.tw", live.resolve_ex({"AAA": {"ex": "tse"}}))

    def test_run_live_after_close_exits_quietly(self):
        clock = FakeClock(datetime(2026, 12, 9, 14, 21, tzinfo=TZ))
        stats_mis = FakeMis(clock, lambda t: [])
        code = live.run_live({"live": {"watch": ["AAA"]}}, None, sleep=clock.sleep, now_fn=clock.now, mis=stats_mis)
        self.assertEqual(code, 0); self.assertEqual(stats_mis.calls, [])

    def test_run_live_skips_preopen_and_runs(self):
        os.makedirs("docs")
        clock = FakeClock(datetime(2026, 12, 9, 8, 50, tzinfo=TZ))
        state = {"v": 0}
        def script(t):
            state["v"] += 10
            return [msg("AAA", "101", state["v"])]
        mis = FakeMis(clock, script)
        cfg = {"live": {"watch": ["AAA"], "end": "09:05"}}
        code = live.run_live(cfg, None, sleep=clock.sleep, now_fn=clock.now, mis=mis)
        self.assertEqual(code, 0)
        opening = datetime(2026, 12, 9, 9, 0, tzinfo=TZ)
        polls = [t for t in mis.calls[1:]]  # 第一次是 mis_probe
        self.assertTrue(polls and all(t >= opening for t in polls))
        rep = json.load(open("docs/debug-live.json", encoding="utf-8"))
        self.assertEqual(sum(1 for s in rep["steps"] if s["name"] == "heartbeat"), 0)

    def test_run_live_gives_up_when_never_succeeds(self):
        os.makedirs("docs")
        clock = FakeClock(datetime(2026, 12, 9, 9, 0, tzinfo=TZ))
        n = {"i": 0}
        def script(t):
            n["i"] += 1
            if n["i"] == 1:
                return [msg("AAA", "101", 1)]
            raise RuntimeError("HTTP 403")
        mis = FakeMis(clock, script)
        live.run_live({"live": {"watch": ["AAA"], "max_failures": 3}}, None, sleep=clock.sleep, now_fn=clock.now, mis=mis)
        self.assertLess(clock.now(), datetime(2026, 12, 9, 9, 10, tzinfo=TZ))


if __name__ == "__main__":
    unittest.main()


class OpenFilter(unittest.TestCase):
    def test_open_outside_range_skips_entry(self):
        T = {"AAA": {"name": "A", "side": "long", "entry": 106.5, "stop": 103.5, "target": 109.0, "ex": "tse",
                     "openMin": 105.0, "openMax": 108.0}}
        m = live.Monitor(T, LC)
        out = m.feed({"code": "AAA", "name": "A", "z": 104.0, "y": 105.0, "o": 104.0, "v": 10, "est": False}, 1000)
        self.assertTrue(any("今天不做" in x for x in out))
        out = m.feed({"code": "AAA", "name": "A", "z": 107.0, "y": 105.0, "o": 104.0, "v": 20, "est": False}, 1100)
        self.assertFalse(any("進場價到了" in x for x in out))

    def test_open_inside_range_allows_entry(self):
        T = {"AAA": {"name": "A", "side": "long", "entry": 106.5, "stop": 103.5, "target": 109.0, "ex": "tse",
                     "openMin": 105.0, "openMax": 108.0}}
        m = live.Monitor(T, LC)
        out = m.feed({"code": "AAA", "name": "A", "z": 105.5, "y": 105.0, "o": 105.5, "v": 10, "est": False}, 1000)
        self.assertFalse(any("今天不做" in x for x in out))
        out = m.feed({"code": "AAA", "name": "A", "z": 106.5, "y": 105.0, "o": 105.5, "v": 20, "est": False}, 1100)
        self.assertTrue(any("進場價到了" in x for x in out))


class OpenAuctionAndGap(unittest.TestCase):
    def _q(self, z, v, o=None, y=100.0):
        d = {"c": "AAA", "n": "A", "z": str(z), "v": str(v), "y": str(y), "h": str(z), "l": str(z), "b": "", "a": ""}
        if o is not None:
            d["o"] = str(o)
        return live.parse_msg(d)

    def test_opening_auction_not_big_trade(self):
        m = live.Monitor({"AAA": {"name": "A", "side": None, "ex": "tse"}}, LC)
        m.feed(self._q(100, 0), 1000)                 # 試撮：還沒有成交量
        out = m.feed(self._q(100, 50000, o=100), 1015)  # 09:00 集合競價 5 萬張
        self.assertFalse(any("近60秒成交" in x for x in out), out)
        out = m.feed(self._q(100.5, 80000, o=100), 1030)  # 開盤後真的大量成交
        self.assertTrue(any("近60秒成交" in x for x in out), out)

    def test_gap_open_marks_reference_only(self):
        T = {"AAA": {"name": "A", "side": "long", "entry": 101.0, "stop": 98.0, "target": 104.0, "ex": "tse"}}
        m = live.Monitor(T, LC)
        out = m.feed(self._q(101.5, 10, o=101.5), 1000)
        self.assertTrue(any("依規則不追" in x and "+1.5%" in x for x in out), out)
        out = m.feed(self._q(104.5, 20, o=101.5), 1100)
        self.assertTrue(any("到達目標" in x and "僅參考" in x for x in out), out)


class InnerOuter(unittest.TestCase):
    def test_quote_rule(self):
        mk = lambda z, v, b, a: live.parse_msg({"c": "AAA", "n": "A", "z": str(z), "v": str(v), "y": "100", "o": "100", "h": "101", "l": "99",
                                                 "b": f"{b}_", "a": f"{a}_", "g": "10_", "f": "10_"})
        m = live.Monitor({"AAA": {"name": "A", "side": None, "ex": "tse"}}, LC)
        m.feed(mk(100, 100, 99.9, 100), 1000)
        m.feed(mk(100, 200, 99.9, 100), 1015)       # 成交在委賣價 → 外盤
        m.feed(mk(99.9, 300, 99.8, 100), 1030)      # 成交在上一刻委買價 → 內盤
        m.feed(mk(99.9, 400, 99.8, 100), 1045)      # 價不變、在委買委賣之間 → 不明
        self.assertEqual([x[2] for x in m.state["AAA"]["win"]], [1, -1, 0])



class WallMerge(unittest.TestCase):
    def test_walls_merged_and_escalate(self):
        T = {"AAA": {"name": "A", "side": None, "ex": "tse", "avgVal": 2e8}}
        mon = live.Monitor(T, LC)
        m = dict(msg("AAA", "100", 10), b="99.5_", g="5_", a="100.5_101_101.5_", f="300_250_5_")
        out = [x for x in mon.feed(live.parse_msg(m), 1000) if "委賣大單" in x]
        self.assertEqual(len(out), 1)
        self.assertIn("100.5×300張", out[0]); self.assertIn("101×250張", out[0])
        m2 = dict(m, a="101_101.5_", f="320_5_")          # 冷卻中、沒有明顯更大 → 不再發
        self.assertFalse(any("委賣大單" in x for x in mon.feed(live.parse_msg(m2), 1100)))
        m3 = dict(m, a="102_", f="900_")                  # 比上次最大大一倍以上 → 再發
        self.assertTrue(any("委賣大單" in x for x in mon.feed(live.parse_msg(m3), 1200)))


class LastTradePrice(unittest.TestCase):
    def test_pz_used_when_z_missing(self):
        q = live.parse_msg({"c": "AAA", "n": "A", "z": "-", "pz": "120.5", "v": "100", "y": "117", "b": "120_", "a": "121_"})
        self.assertEqual((q["z"], q["est"]), (120.5, False))
        q = live.parse_msg({"c": "AAA", "n": "A", "z": "-", "pz": "-", "v": "100", "y": "117", "b": "120_", "a": "121_"})
        self.assertEqual((q["z"], q["est"]), (120.5, True))


class LiveIndex(unittest.TestCase):
    def test_fut_ticks_and_index_block(self):
        m = live.Monitor({}, LC)
        ts = datetime(2026, 12, 11, 9, 30, 10, tzinfo=TZ).timestamp()
        q = {"name": "台指期", "last": 37000, "ref": 38880, "diff": -1880, "rate": -4.83, "time": "093010", "vol": 1000}
        m.feed_fut(q, ts)
        m.feed_fut(dict(q, last=37100, vol=1500), ts + 30)          # 同分鐘：覆蓋價、量累加
        m.feed_fut(dict(q, last=37200, vol=2000), ts + 70)          # 下一分鐘
        self.assertEqual(m.fut_ticks, [["0930", 37100, 500], ["0931", 37200, 500]])
        m.index = live.parse_msg({"c": "t00", "z": "37262.15", "y": "38880.12", "o": "37000", "h": "37300", "l": "36900", "t": "09:31:00"})
        m.otc = live.parse_msg({"c": "o00", "z": "293.04", "y": "310.26", "o": "295", "h": "296", "l": "290", "t": "09:31:00"})
        blk = m.index_block(ts + 70)
        self.assertEqual(blk["ts"], "09:31:20")
        self.assertEqual(blk["twse"]["z"], 37262.15)
        self.assertEqual(blk["tpex"]["z"], 293.04)
        self.assertEqual(blk["fut"]["last"], 37200)
        self.assertEqual(len(blk["fut"]["ticks"]), 2)
        m.feed_fut(None, ts)                                        # 抓不到不壞
        self.assertEqual(m.fut["last"], 37200)


class FutNight(unittest.TestCase):
    def test_night_end(self):
        f = lambda h, m=0: datetime(2026, 12, 11, h, m, tzinfo=TZ)
        self.assertEqual(live.night_end(f(15, 0)).strftime("%d %H:%M"), "12 05:05")
        self.assertEqual(live.night_end(f(23, 30)).strftime("%d %H:%M"), "12 05:05")
        self.assertEqual(live.night_end(f(2, 0)).strftime("%d %H:%M"), "11 05:05")
        self.assertIsNone(live.night_end(f(11, 0)))
        self.assertIsNone(live.night_end(f(5, 30)))

    def test_futnight_loop_writes_night_index(self):
        import os, tempfile
        clock = [datetime(2026, 12, 11, 15, 0, 0, tzinfo=TZ)]
        def now_fn(): return clock[0]
        def sleep(s): clock[0] += timedelta(seconds=1800)
        q = {"name": "臺指期127", "sym": "TXFA7-M", "sess": "night", "last": 37000, "ref": 37695,
             "diff": -695, "rate": -1.84, "time": "150000", "date": "20261214", "vol": 100}
        old_q, old_seed, old_path = live.fetch_fut_quote, live.seed_fut_ticks, live.EVENTS_PATH
        live.fetch_fut_quote = lambda cfg, sess="day": dict(q)
        live.seed_fut_ticks = lambda cfg, sess="night": ([["1500", 37000, 5]], 100)
        with tempfile.TemporaryDirectory() as td:
            live.EVENTS_PATH = os.path.join(td, "live_events.json")
            try:
                live.run_futnight({}, None, sleep=sleep, now_fn=now_fn)
                doc = json.load(open(live.EVENTS_PATH))
            finally:
                live.fetch_fut_quote, live.seed_fut_ticks, live.EVENTS_PATH = old_q, old_seed, old_path
        self.assertEqual(doc["date"], "2026-12-14")
        self.assertEqual(doc["index"]["fut"]["sess"], "night")
        self.assertEqual(doc["index"]["fut"]["last"], 37000)
        self.assertGreaterEqual(len(doc["index"]["fut"]["ticks"]), 2)


class CloseTime(unittest.TestCase):
    def _ts(self, hh, mm):
        return datetime(2026, 12, 10, hh, mm, tzinfo=TZ).timestamp()

    def test_no_alerts_in_closing_auction_and_no_late_entry(self):
        T = {"AAA": {"name": "A", "side": "long", "entry": 101.0, "stop": 98.0, "target": 104.0, "ex": "tse"}}
        m = live.Monitor(T, LC)
        q = lambda z, v: live.parse_msg({"c": "AAA", "n": "A", "z": str(z), "v": str(v), "y": "100", "o": "100", "h": str(z), "l": "99", "b": "", "a": ""})
        m.feed(q(100, 100), self._ts(12, 59))
        self.assertFalse(any("進場價到了" in x for x in m.feed(q(101.5, 200), self._ts(13, 5))))
        self.assertEqual(m.feed(q(104.5, 99999), self._ts(13, 30)), [])


class FutNightKeepDay(unittest.TestCase):
    def test_keeps_day_events_and_quotes(self):
        import json, os, tempfile
        d = tempfile.mkdtemp()
        cwd = os.getcwd()
        os.chdir(d)
        try:
            os.makedirs(os.path.dirname(live.EVENTS_PATH), exist_ok=True)
            with open(live.EVENTS_PATH, "w", encoding="utf-8") as f:
                json.dump({"date": "2026-12-11", "events": [{"t": "09:10:00", "type": "big"}],
                           "quotes": {"2330": {"p": 2010}}, "index": {"twse": {"z": 36915, "y": 38880}}}, f)
            mon = live.Monitor({}, LC)
            self.assertEqual(live._keep_day_session(mon, datetime(2026, 12, 11, 15, 1, tzinfo=TZ)), "2026-12-11")
            self.assertEqual(len(mon.events), 1); self.assertEqual(mon.quotes["2330"]["p"], 2010)
            self.assertEqual(mon.index_block(0)["twse"]["z"], 36915)
            mon2 = live.Monitor({}, LC)     # 凌晨第三段也保留前一天日盤
            self.assertEqual(live._keep_day_session(mon2, datetime(2026, 12, 12, 3, 0, tzinfo=TZ)), "2026-12-11")
            mon3 = live.Monitor({}, LC)     # 太舊就不留
            self.assertIsNone(live._keep_day_session(mon3, datetime(2026, 12, 20, 15, 0, tzinfo=TZ)))
        finally:
            os.chdir(cwd)


class TMinutes(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DISCORD_WEBHOOK_URL", None)

    def q(self, code, z, o):
        m = msg(code, z, 10); m.update({"o": str(o), "h": str(max(o, float(z))), "l": str(min(o, float(z)))})
        return live.parse_msg(m)

    def test_save_minutes(self):
        import gzip
        d = tempfile.mkdtemp(); cwd = os.getcwd(); os.chdir(d)
        try:
            T = {"FFF": {"name": "F", "side": None, "ex": "tse"}}
            mon = live.Monitor(T, LC)
            t0 = datetime(2026, 12, 11, 9, 0, 10, tzinfo=TZ).timestamp()
            for i, z in enumerate(["100", "101", "99"]):
                mon.feed(self.q("FFF", z, 100), t0 + i * 15)
            p = live.save_minutes(mon, "2026-12-11")
            with gzip.open(p, "rt") as f:
                bars = json.load(f)
            self.assertEqual(bars["FFF"][0][:5], ["0900", 100.0, 101.0, 99.0, 99.0])
            self.assertIsNone(live.save_minutes(live.Monitor({}, LC), "2026-12-12"))
        finally:
            os.chdir(cwd)



class TFlow(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DISCORD_WEBHOOK_URL", None)

    def q(self, code, z, v, o=100.0, b="99.9_", a="100.1_"):
        m = msg(code, str(z), v, b=b, a=a); m.update({"o": str(o), "h": str(max(o, z)), "l": str(min(o, z))})
        return live.parse_msg(m)

    def test_flow_long_short_and_cooldown(self):
        mon = live.Monitor({}, LC)
        mon.uinfo = {"UP": {"avgVal": 2e9}, "DN": {"avgVal": 2e9}, "EX": {"avgVal": 2e9, "x": ["處置"]}, "NS": {"avgVal": 2e9, "dts": True}}
        t0 = datetime(2026, 12, 11, 9, 30, tzinfo=TZ).timestamp()
        for c in mon.uinfo:
            mon.flow(self.q(c, 102 if c != "DN" else 98, 1000, b="101.9_" if c != "DN" else "97.9_", a="102_" if c != "DN" else "98.1_"), t0)
        # 60 秒後：門檻＝2e9×5%＝1 億；UP 多 1500 張×102.5 ≈ 1.5 億 外盤
        r = mon.flow(self.q("UP", 102.5, 2500, b="102.4_", a="102.5_"), t0 + 60)
        self.assertEqual(r[0], "long")
        self.assertEqual(mon.flow(self.q("DN", 97.8, 2500, b="97.8_", a="97.9_"), t0 + 60)[0], "short")
        self.assertIsNone(mon.flow(self.q("EX", 102.5, 2500), t0 + 60))       # 排除股
        self.assertIsNone(mon.flow(self.q("NS", 99, 2500), t0 + 60))          # 漲幅不足／方向不符
        self.assertIsNone(mon.flow(self.q("UP", 103, 4000, b="102.9_", a="103_"), t0 + 120))   # 冷卻中
        self.assertIsNone(mon.flow(self.q("UP", 103, 4100), t0 + 60 * 10))   # 量不夠
        mon.feed_quote(self.q("UP", 104, 5000)); mon.feed_quote(self.q("DN", 97, 5000))
        ev = mon.flow_eval()
        self.assertEqual(ev["long"]["n"], 1); self.assertGreater(ev["long"]["avg"], 0)
        self.assertEqual(ev["short"]["n"], 1)
        self.assertTrue(all("ret" in e for e in mon.events if e["type"] == "flow"))

    def test_flow_skips_open_and_gaps(self):
        mon = live.Monitor({}, LC)
        mon.uinfo = {"UP": {"avgVal": 2e9}}
        t0 = datetime(2026, 12, 11, 9, 1, tzinfo=TZ).timestamp()
        mon.flow(self.q("UP", 102, 1000), t0)
        self.assertIsNone(mon.flow(self.q("UP", 102.5, 3000, b="102.4_", a="102.5_"), t0 + 60))   # 09:05 前
        t1 = datetime(2026, 12, 11, 10, 0, tzinfo=TZ).timestamp()
        self.assertIsNone(mon.flow(self.q("UP", 103, 9000, b="102.9_", a="103_"), t1))           # 距上輪太久：只當基準


class TFlowRun(unittest.TestCase):
    setUp, tearDown = TLive.setUp, TLive.tearDown

    def test_run_live_universe_flow_end_to_end(self):
        os.makedirs(os.path.join("docs", "data"))
        with open(os.path.join("docs", "data", "market.json"), "w") as f:
            json.dump({"stocks": [{"code": "UUU", "name": "U", "mkt": "TWSE", "x": [], "t": [1000] * 5, "e": {"dt": True}}]}, f)
        clock = FakeClock(datetime(2026, 12, 9, 8, 59, tzinfo=TZ))
        n = {"u": 0}
        def script(t):
            n["u"] += 1
            z = 101 + n["u"] * 0.01
            m = msg("UUU", f"{z:.2f}", 1000 + n["u"] * 600, b=f"{z - 0.05:.2f}_", a=f"{z:.2f}_"); m["o"] = "100"; m["h"] = m["z"]; m["l"] = "100"
            return [msg("AAA", "101", n["u"] * 10), m]
        mis = FakeMis(clock, script)
        sent = []
        orig, orig_ev, orig_fut = live.dc_send, live.EVENTS_PATH, live.fetch_fut_quote
        live.dc_send = lambda text, stats: sent.append(text)
        live.fetch_fut_quote = lambda cfg, sess="day": None
        live.EVENTS_PATH = os.path.join(self.d, "docs", "data", "live_events.json")
        try:
            live.run_live({"live": {"watch": ["AAA"], "end": "09:30"}}, None, sleep=clock.sleep, now_fn=clock.now, mis=mis)
        finally:
            live.dc_send, live.EVENTS_PATH, live.fetch_fut_quote = orig, orig_ev, orig_fut
        self.assertTrue(any("大單打入" in s and "UUU" in s for s in sent), sent)
        self.assertTrue(any("今日大單打入訊號結果" in s for s in sent), sent)
        self.assertTrue(os.listdir(os.path.join("data", "flow")))
        self.assertTrue(os.listdir(os.path.join("data", "minutes")))


class RefreshCloseIndex(unittest.TestCase):
    def test_refresh_close_index_same_day_only(self):
        class M:
            def __init__(self, d): self.d = d
            def fetch(self, exch):
                return b"", [{"c": "t00", "z": "36814.39", "y": "38880.12", "t": "13:33:00", "d": self.d},
                             {"c": "o00", "z": "290.70", "y": "310.27", "t": "13:33:00", "d": self.d}]
        mon = live.Monitor({}, LC)
        mon.index = {"z": 36914.6, "y": 38880.12, "t": "13:30:00"}
        self.assertIn("36814.39", live.refresh_close_index(mon, "2026-12-11", M("20261211")))
        self.assertEqual(mon.index["z"], 36814.39); self.assertEqual(mon.otc["z"], 290.70)
        mon2 = live.Monitor({}, LC)
        self.assertIsNone(live.refresh_close_index(mon2, "2026-12-11", M("20261214")))   # 不同天不蓋

        class Bad:
            def fetch(self, exch): raise RuntimeError("x")
        self.assertIsNone(live.refresh_close_index(mon2, "2026-12-11", Bad()))


class TGapWatch(unittest.TestCase):
    def test_scan_picks_and_caps(self):
        gap = {"rules": {"long_gap": -7.0, "long_floor": -9.5, "short_enabled": False, "short_min": 7.0, "short_max": 9.5,
                         "max_per_side": 2, "capital": 1000000},
               "universe": [{"symbol": c, "name": c, "market": "TWSE", "prevClose": 100.0, "canShort": True} for c in ("A", "B", "C", "D")]}
        opens = {"A": "92", "B": "91", "C": "93", "D": "108"}

        class M:
            def fetch(self, exch):
                return b"", [{"c": e.split("_")[1][:-3], "n": "x", "z": opens[e.split("_")[1][:-3]], "o": opens[e.split("_")[1][:-3]],
                              "y": "100", "v": "10"} for e in exch]
        gw = live.GapWatch(gap, None)
        new = gw.scan(M(), datetime(2026, 12, 14, 9, 0, 30, tzinfo=TZ))
        self.assertEqual([p["symbol"] for p in new], ["B", "A"])     # 跌最深的先、最多 2 檔；D 漲（放空停用）
        self.assertTrue(gw.done)
        gap["rules"]["short_enabled"] = True
        new = live.GapWatch(gap, None).scan(M(), datetime(2026, 12, 14, 9, 0, 30, tzinfo=TZ))
        self.assertEqual([p["symbol"] for p in new if p["side"] == "short"], ["D"])
        self.assertIn("開盤跳空做空", live.GapWatch.text([p for p in new if p["side"] == "short"]))
        gap["rules"]["long_enabled"] = False
        new = live.GapWatch(gap, None).scan(M(), datetime(2026, 12, 14, 9, 0, 30, tzinfo=TZ))
        self.assertEqual([p["symbol"] for p in new], ["D"])        # 跌深買進停用：只剩做空
        self.assertEqual(live.GapWatch(None, None).scan(M(), datetime(2026, 12, 14, 9, 1, tzinfo=TZ)), [])


class TIntradayPick(unittest.TestCase):
    def test_pick_strong_weak_once(self):
        lc = live.live_cfg({})
        mon = live.Monitor({}, lc)
        mon.uinfo = {"A": {"avgVal": 1e9, "name": "甲"}, "B": {"avgVal": 1e9, "name": "乙", "dt": True},
                     "C": {"avgVal": 1e9, "name": "丙", "x": True}}
        ts = datetime(2026, 12, 14, 10, 0, tzinfo=TZ).timestamp()   # 已過 60 分（進度 60/270）
        # 成交值 = 3000 張 × 1000 × 105 = 3.15 億 ≥ 10 億 × 60/270 × 1.5 = 3.33 億？不夠 → 不發
        q = {"code": "A", "z": 105.0, "y": 100.0, "o": 101.0, "h": 105.2, "l": 100.5, "v": 3000}
        self.assertIsNone(mon.pick(q, ts))
        q["v"] = 4000
        k, text = mon.pick(q, ts)
        self.assertEqual(k, "long"); self.assertIn("A 甲", text)
        self.assertIsNone(mon.pick(q, ts))                         # 每檔每天一次
        qb = {"code": "B", "z": 95.0, "y": 100.0, "o": 99.0, "h": 99.5, "l": 94.9, "v": 5000}
        self.assertEqual(mon.pick(qb, ts)[0], "short")
        qc = {"code": "C", "z": 105.0, "y": 100.0, "o": 101.0, "h": 105.0, "l": 100.5, "v": 9000}
        self.assertIsNone(mon.pick(qc, ts))                        # 排除股不發
        early = datetime(2026, 12, 14, 9, 10, tzinfo=TZ).timestamp()
        self.assertIsNone(live.Monitor({}, lc).pick(dict(q, code="A"), early))   # 09:30 前不發
        mon.quotes = {"A": {"p": 106.0}, "B": {"p": 94.0}}
        ev = mon.flow_eval("pick")
        self.assertEqual(ev["long"]["n"], 1); self.assertEqual(ev["short"]["n"], 1)
