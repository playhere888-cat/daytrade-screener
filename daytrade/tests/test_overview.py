import unittest

from dt import overview


class OverviewTest(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(overview._iso("115/12/01"), "2026-12-01")

    def test_insti_twse(self):
        rows = [["自營商(自行買賣)", "0", "0", "1,000,000,000"], ["自營商(避險)", "0", "0", "500,000,000"],
                ["投信", "0", "0", "-5,000,000,000"], ["外資及陸資(不含外資自營商)", "0", "0", "-25,000,000,000"],
                ["外資自營商", "0", "0", "0"], ["合計", "0", "0", "-28,500,000,000"]]
        self.assertEqual(overview._insti_twse(rows), {"f": -250.0, "i": -50.0, "d": 15.0, "t": -285.0})

    def test_insti_tpex(self):
        rows = [["外資及陸資合計", "0", "0", "1,600,000,000"], ["　外資及陸資(不含自營商)", "0", "0", "1,600,000,000"],
                ["投信", "0", "0", "3,000,000,000"], ["自營商合計", "0", "0", "-200,000,000"]]
        self.assertEqual(overview._insti_tpex(rows), {"f": 16.0, "i": 30.0, "d": -2.0, "t": 44.0})

    def test_inst_rows_twse(self):
        from unittest import mock
        obj = {"fields": ["證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
                          "外陸資買賣超股數(不含外資自營商)", "外資自營商買賣超股數", "投信買進股數", "投信賣出股數", "投信買賣超股數",
                          "自營商買賣超股數", "自營商買進股數(自行買賣)", "三大法人買賣超股數"],
               "data": [["2330", "台積電 ", "0", "0", "-1,000,000", "0", "0", "0", "200,000", "-50,000", "0", "-850,000"]]}
        with mock.patch.object(overview, "get_json", return_value=obj):
            self.assertEqual(overview._inst_rows_twse(None, {}, "2026-12-08"),
                             {"2330": ["台積電", "TWSE", -1000000, 200000, -50000]})

    def test_months(self):
        self.assertEqual(overview._months("2026-02-10"), ["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01"])


if __name__ == "__main__":
    unittest.main()
