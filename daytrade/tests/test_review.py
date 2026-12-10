from dt import review

RC = review.review_cfg({})
P = {"symbol": "1111", "name": "測", "entryPrice": 100.0, "stopPrice": 98.0, "targetPrice": 104.0}


def q(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c}


def test_long_paths():
    assert review.simulate(P, q(101, 105, 100, 103), RC)["result"] == "gap"
    assert review.simulate(P, q(99, 99.5, 97, 98), RC)["result"] == "miss"
    t = review.simulate(P, q(99, 105, 99, 103), RC)
    assert t["result"] == "target" and t["exit"] == 104.0 and t["gross"] == 4000
    assert 0 < t["net"] < 4000
    s = review.simulate(P, q(99, 101, 97, 98.5), RC)
    assert s["result"] == "stop" and s["exit"] == 98.0 and s["net"] < -2000
    assert review.simulate(P, q(99, 105, 97, 100), RC)["result"] == "both"
    c = review.simulate(P, q(99, 102, 99, 101.5), RC)
    assert c["result"] == "close" and c["exit"] == 101.5 and c["pct"] == 1.5


def test_short_paths():
    S = {"symbol": "2", "name": "空", "entryPrice": 50.0, "stopPrice": 51.0, "targetPrice": 48.0}
    assert review.simulate(S, q(49.5, 50, 47, 48), RC, short=True)["result"] == "gap"
    t = review.simulate(S, q(50.5, 50.8, 47.5, 48.2), RC, short=True)
    assert t["result"] == "target" and t["gross"] == 2000 and t["pct"] == 4.0
    assert review.simulate(S, q(50.5, 51.2, 49.8, 50), RC, short=True)["result"] == "stop"
    assert review.simulate(S, None, RC, short=True)["result"] == "nodata"


def test_cost_and_summary():
    # 100 元買、104 元賣：手續費 100000×0.001425×0.6=85.5→86、104000→89，稅 156
    assert review._cost(100000, 104000, RC) == 86 + 89 + 156
    rows = [review.simulate(P, q(99, 105, 99, 103), RC), review.simulate(P, q(101, 105, 100, 103), RC)]
    s = review._sum(rows)
    assert s["n"] == 2 and s["trades"] == 1 and s["skip"] == 1 and s["winRate"] == 100
