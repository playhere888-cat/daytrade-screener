import unittest

from dt import review


def q(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c}


class JudgeTest(unittest.TestCase):
    def test_long(self):
        self.assertEqual(review.judge(q(39.95, 41.9, 38.6, 40.5), 41.7, 40.4, 43.5, "long")[0], "void")
        self.assertEqual(review.judge(q(164, 166.5, 159, 160.5), 168, 163, 175, "long")[0], "miss")
        r = review.judge(q(95.4, 102, 94.8, 95.3), 97.5, 94.5, 102, "long")
        self.assertEqual((r[0], r[2], r[3]), ("target", 97.5, 4.62))
        self.assertEqual(review.judge(q(100, 101, 95, 96), 100.5, 96, 105, "long")[0], "stop")
        self.assertEqual(review.judge(q(100, 106, 95, 96), 100.5, 96, 105, "long")[0], "both")
        r = review.judge(q(101, 102, 100.2, 101.5), 100.5, 99, 105, "long")  # 開盤已高於進場價 → 用開盤價
        self.assertEqual((r[0], r[2]), ("close", 101))

    def test_short(self):
        self.assertEqual(review.judge(q(110, 111, 100, 101), 105, 108, 100, "short")[0], "void")
        self.assertEqual(review.judge(q(106, 107, 105.5, 106), 105, 108, 100, "short")[0], "miss")
        r = review.judge(q(106, 107, 99, 101), 105, 108, 100, "short")
        self.assertEqual((r[0], r[3]), ("target", 4.76))


if __name__ == "__main__":
    unittest.main()
