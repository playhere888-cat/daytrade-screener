import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dt import disposal, sources as S, store
from dt.debug import Run, StepError

CFG = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json"), encoding="utf-8"))

TW_PUNISH = {"stat": "OK", "fields": ["編號", "公布日期", "證券代號", "證券名稱", "累計", "處置條件", "處置起迄時間", "處置措施", "處置內容", "備註"],
             "data": [[1, "115/12/03", "2313", "華通", 1, "連續三次", "115/12/04～115/12/10", "第一次處置", "ａ以人工管制之撮合終端機執行撮合作業（約每二分鐘撮合一次）。", ""],
                      [2, "115/12/01", "6225", "天瀚", 1, "最近十個營業日已有六次", "115/12/02～115/12/08", "第一次處置", "（約每十分鐘撮合一次）", ""],
                      [3, "115/12/02", "3653", "健策", 1, "連續三次", "115/12/03～115/12/09", "第二次處置", "約每二十分鐘撮合一次", ""]]}
TP_DISP = [{"Date": "1151208", "SecuritiesCompanyCode": "3529", "CompanyName": "力旺", "DispositionPeriod": "1151209~1151215",
            "DispositionReasons": "連續3個營業日", "DisposalCondition": "(1)以人工管制之撮合終端機執行撮合作業(約每2分鐘撮合一次)"},
           {"Date": "1151208", "SecuritiesCompanyCode": "4577", "CompanyName": "達航科技", "DispositionPeriod": "1151209~1151215",
            "DispositionReasons": "連續3個營業日", "DisposalCondition": "且最近30個營業日內曾發布處置。(約每5分鐘撮合一次)"}]
TW_NOTICE = {"stat": "OK", "fields": ["編號", "證券代號", "證券名稱", "累計次數", "注意交易資訊", "日期", "收盤價", "本益比"],
             "data": [[1, "1111", "甲", "2", "x", "115.12.07", "1", "1"], [1, "1111", "甲", "2", "x", "115.12.08", "1", "1"],
                      [2, "6225", "天瀚", "1", "x", "115.12.01", "1", "1"], [3, "030039", "權證", "1", "x", "115.12.08", "1", "1"]]}
TP_NOTICE = {"tables": [{"fields": ["編號", "證券代號", "證券名稱", "累計", "注意交易資訊", "公告日期", "收盤價", "本益比", "link"],
                         "data": [[1, "2222", "乙", 1, "x", "115/12/04", "1", "1", ""], [1, "2222", "乙", 1, "x", "115/12/08", "1", "1", ""]]}]}
TW_RISK = {"stat": "OK", "fields": ["編號", "證券代號", "證券名稱", "近期達本公司「公布注意交易資訊」標準之情形"],
           "data": [[1, "1111", "甲", "115年12月7日至115年12月8日連續二次"], [2, "074198", "權證", "連續二次"]]}
TP_RISK = {"tables": [{"fields": ["編號", "證券代號", "證券名稱", "近期達本公司「公布注意交易資訊」標準之情形"], "data": []}]}
FAKE = {"twse_punish": TW_PUNISH, "tpex_disposal": TP_DISP, "twse_punish_hist": TW_PUNISH, "tpex_disposal_hist": {"tables": []},
        "twse_notice_hist": TW_NOTICE, "tpex_notice_hist": TP_NOTICE, "twse_risk": TW_RISK, "tpex_risk": TP_RISK}
DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]


class TDisp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.cwd = os.getcwd(); os.chdir(self.d)
        self.old = (disposal.fetch_first, S.get_json)

        def ff(st, cfg, key, allow_empty=False, **kw):
            obj = FAKE.get(key)
            if obj is None:
                raise StepError("fake fail " + key)
            return S.extract_rows(obj), "http://fake/" + key, obj
        disposal.fetch_first = ff
        S.get_json = lambda st, url, cfg: next(v for k, v in FAKE.items() if k in url)
        store.save({"date": "2026-12-08", "fingerprint": "x", "quotes": {"1111": {"name": "甲"}, "2222": {"name": "乙"}}, "inst": {}}, keep=5)

    def tearDown(self):
        disposal.fetch_first, S.get_json = self.old
        os.chdir(self.cwd)

    def test_helpers(self):
        self.assertEqual(disposal.parse_period("115/12/04～115/12/10"), ("2026-12-04", "2026-12-10"))
        self.assertEqual(disposal.parse_period("1151209~1151215"), ("2026-12-09", "2026-12-15"))
        self.assertEqual(disposal.parse_period("2026-12-04~2026-12-10"), ("2026-12-04", "2026-12-10"))
        self.assertEqual(disposal.parse_period("115/12/04-115/12/10"), ("2026-12-04", "2026-12-10"))
        self.assertEqual(disposal.parse_period("亂寫"), (None, None))
        self.assertEqual(disposal.match_minutes("約每二十分鐘撮合一次"), 20)
        self.assertEqual(disposal.match_minutes("(約每2分鐘撮合一次)"), 2)
        self.assertEqual(disposal.match_minutes("約每十分鐘"), 10)
        self.assertIsNone(disposal.match_minutes("無"))
        self.assertEqual(S.roc_date("115.12.03"), "2026-12-03")
        st = disposal.notice_stats({"A": {"2026-12-07", "2026-12-08", "2026-12-02"}}, DAYS)["A"]
        self.assertEqual((st["today"], st["cons"], st["c10"]), (True, 2, 3))

    def test_build(self):
        run = Run("t")
        d = disposal.build(run, CFG, "2026-12-09", "2026-12-08", DAYS)
        act = {x["code"]: x for x in d["active"]}
        self.assertEqual(sorted(act), ["2313", "3529", "3653", "4577"])        # 天瀚 12/08 已出關
        self.assertEqual(act["2313"]["minutes"], 2); self.assertEqual(act["3653"]["minutes"], 20)
        self.assertEqual(act["3653"]["level"], 2); self.assertEqual(act["4577"]["level"], 2); self.assertEqual(act["3529"]["level"], 1)
        self.assertEqual(act["2313"]["daysLeft"], 2)                          # 12/09、12/10
        self.assertEqual([x["code"] for x in d["exited"]], ["6225"])
        self.assertEqual([x["code"] for x in d["risk"]], ["1111"])            # 權證不算
        self.assertEqual(d["risk"][0]["earliest"], "2026-12-10")
        self.assertNotIn("6225", d["notice"])                                  # 處置前的注意已用掉，不再累計
        self.assertEqual(d["notice"]["2222"]["cons"], 1); self.assertEqual(d["notice"]["2222"]["c10"], 2)
        self.assertEqual({x["code"] for x in d["noticed"]}, {"1111", "2222"})

    def test_fetch_list_filters_by_date(self):
        run = Run("t")
        cfg = {"endpoints": {"twse_punish": ["http://x/twse_punish"]}, "field_aliases": CFG["field_aliases"]}
        res = S.fetch_list(run, cfg, "twse_punish", on_date="2026-12-09")
        self.assertEqual(res, {"2313", "3653"})                               # 天瀚已出關不排除
        self.assertEqual(S.fetch_list(run, cfg, "twse_punish"), {"2313", "3653", "6225"})


if __name__ == "__main__":
    unittest.main()
