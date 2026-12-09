import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dt import extra
from dt.debug import Run, StepError

CFG = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json"), encoding="utf-8"))

FAKE = {
    "twse_valuation": [{"Date": "1151208", "Code": "2330", "PEratio": "21.68", "DividendYield": "1.03", "PBratio": "7.89"},
                       {"Date": "1151208", "Code": "1101", "PEratio": "0.00", "DividendYield": "3.28", "PBratio": "0.78"}],
    "tpex_valuation": [{"Date": "1151208", "SecuritiesCompanyCode": "6166", "PriceEarningRatio": "18.14", "YieldRatio": "1.17", "PriceBookRatio": "2.93"}],
    "twse_margin": [{"股票代號": "2330", "融資前日餘額": "27059", "融資今日餘額": "27218", "融券前日餘額": "", "融券今日餘額": ""},
                    {"股票代號": "2317", "融資前日餘額": "46249", "融資今日餘額": "45984", "融券前日餘額": "551", "融券今日餘額": "606"}],
    "tpex_margin": None,  # 模擬來源失敗
    "twse_daytrade": [{"Date": "1151209", "Code": "2330", "Suspension": "Y"}, {"Date": "1151209", "Code": "2317", "Suspension": ""}],
    "tpex_daytrade": [{"資料日期": "1151209", "證券代號": "6166", "暫停現股賣出後現款買進當沖註記": ""}],
    "twse_revenue": [{"資料年月": "11510", "公司代號": "2330", "營業收入-當月營收": "586890000", "營業收入-上月比較增減(%)": "14.66",
                      "營業收入-去年同月增減(%)": "-5.5", "累計營業收入-前期比較增減(%)": "43.29"}],
    "tpex_revenue": [],
    "twse_eps": [{"年度": "115", "季別": "3", "公司代號": "2330", "基本每股盈餘(元)": "18.5"}],
    "tpex_eps": [{"Year": "115", "季別": "3", "SecuritiesCompanyCode": "6166", "基本每股盈餘": "-0.4"}],
    "twse_sector": [{"公司代號": "2330", "實收資本額": "259324000000", "普通股每股面額": "新台幣                 10.0000元"}],
    "tpex_sector": [{"SecuritiesCompanyCode": "6166", "Paidin.Capital.NTDollars": "2178000000"}],
}
TDCC = ("資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%\n"
        "20261204,2330,15,1500,100,84.17\n20261204,2330,17,3343339,200,100.00\n"
        "20261204,6166,15,20,1,66.57\n20261204,6166,17,14827,2,100.00\n20261204,00878,15,1,1,10.00\n")
TDCC2 = TDCC.replace("20261204", "20261211").replace("84.17", "85.00").replace("3343339", "3300000")


class TExtra(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.cwd = os.getcwd(); os.chdir(self.d)
        self.old = (extra.fetch_first, extra.http_get)
        self.tdcc = TDCC

        def ff(st, cfg, key, **kw):
            rows = FAKE.get(key)
            if not rows:
                raise StepError(f"fake fail {key}")
            return rows, "http://fake/" + key, rows
        extra.fetch_first = ff
        extra.http_get = lambda st, url, cfg: self.tdcc.encode("utf-8")

    def tearDown(self):
        extra.fetch_first, extra.http_get = self.old
        os.chdir(self.cwd)

    def test_fetch_extra_merges_sources(self):
        run = Run("extra")
        d = extra.fetch_extra(run, CFG)
        s = d["stocks"]
        self.assertEqual(s["2330"]["pe"], 21.68); self.assertNotIn("pe", s["1101"])   # 本益比 0 視為沒有
        self.assertEqual(s["2330"]["ss"], 0.0); self.assertEqual(s["2330"]["mgChg"], 159.0)  # 停券：融券空白＝0
        self.assertAlmostEqual(s["2317"]["msr"], 1.32)
        self.assertTrue(s["2330"]["dt"]); self.assertTrue(s["2330"]["dts"]); self.assertFalse(s["2317"]["dts"])
        self.assertFalse(s["1101"]["dt"])                                     # 不在當沖名單
        self.assertEqual(s["2330"]["rev"], 5868.9); self.assertEqual(s["2330"]["revYoY"], -5.5)
        self.assertEqual(s["6166"]["eps"], -0.4); self.assertEqual(s["2330"]["cap"], 2593.24); self.assertEqual(s["2330"]["sh"], 25932400)
        self.assertEqual(s["2330"]["big"], 84.17); self.assertEqual(s["2330"]["holders"], 3343339)
        self.assertNotIn("00878", s); self.assertNotIn("bigChg", s["2330"])
        self.assertEqual(d["asof"]["revenue"], "2026-10"); self.assertEqual(d["asof"]["eps"], "2026Q3")
        self.assertEqual(d["asof"]["tdcc"], "2026-12-04")
        failed = [st.name for st in run.steps if st.status == "error"]
        self.assertIn("extra:tpex_margin", failed)                           # 單一來源失敗不影響其他
        self.assertTrue(os.path.exists("data/extra.json"))

    def test_tdcc_week_over_week(self):
        extra.fetch_extra(Run("extra"), CFG)
        self.tdcc = TDCC2
        d = extra.fetch_extra(Run("extra"), CFG)
        self.assertEqual(d["stocks"]["2330"]["bigChg"], 0.83)
        self.assertAlmostEqual(d["stocks"]["2330"]["holdersChg"], -1.3, places=1)
        self.assertEqual(d["asof"]["tdccPrev"], "2026-12-04")
        self.assertEqual(len(json.load(open("data/tdcc.json", encoding="utf-8"))["weeks"]), 2)


if __name__ == "__main__":
    unittest.main()
