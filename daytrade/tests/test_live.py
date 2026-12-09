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
        os.environ.pop("TG_BOT_TOKEN", None); os.environ.pop("TG_CHAT_ID", None)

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
        T = {"AAA": {"name": "A", "side": None, "ex": "tse", "avgVal": 2e8},      # 均量 2 億 → 下限 1000 萬
             "BBB": {"name": "B", "side": None, "ex": "tse", "avgVal": 1e11},     # 均量 1000 億 → 上限 5 億
             "CCC": {"name": "C", "side": None, "ex": "tse"}}                     # 沒均量 → 固定 5000 萬
        mon = live.Monitor(T, LC)
        self.assertEqual(mon.thr("AAA", "big"), 1e7)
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
