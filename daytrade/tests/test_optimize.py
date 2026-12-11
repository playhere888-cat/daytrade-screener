from dt import optimize


def st(avg, n, years):
    return {"avg": avg, "n": n, "years": {y: {"avg": a, "n": k} for y, (a, k) in years.items()}}


def test_better_requires_gain_every_year_and_enough_trades():
    base = st(-0.6, 400, {"2024": (-0.9, 150), "2025": (-0.6, 150), "2026": (-0.2, 100)})
    assert optimize._better(st(-0.4, 300, {"2024": (-0.8, 100), "2025": (-0.5, 100), "2026": (-0.1, 100)}), base)
    assert not optimize._better(st(-0.55, 300, {"2024": (-0.8, 100), "2025": (-0.5, 100), "2026": (-0.1, 100)}), base)  # 進步不到 0.1
    assert not optimize._better(st(-0.3, 300, {"2024": (-1.0, 100), "2025": (-0.1, 100), "2026": (0.2, 100)}), base)    # 2024 變差
    assert not optimize._better(st(-0.3, 100, {"2024": (-0.8, 30), "2025": (-0.5, 40), "2026": (-0.1, 30)}), base)      # 筆數太少


def test_stats_and_variants():
    s = optimize._stats([("2025-01-02", 1.0), ("2025-06-01", -1.0), ("2026-01-05", 2.0)], "2026-01-01")
    assert s["n"] == 3 and s["years"]["2025"]["n"] == 2 and s["recent"]["n"] == 1 and s["win"] == 67
    cfg = {"criteria": {"vol_ratio_min": 2.0, "amp5_min": 3.0, "max_picks": 8, "avg_days": 5}, "long": {}, "short": {}}
    vs = optimize._variants(cfg)
    assert {v[0] for v in vs} == {"long", "short"} and all("." in v[1] for v in vs)
    c2 = optimize._apply(cfg, "criteria.max_picks", 5)
    assert c2["criteria"]["max_picks"] == 5 and cfg["criteria"]["max_picks"] == 8


def test_trade_pct_pessimistic_stop():
    rc = {"shares": 1000, "fee_rate": 0.001425, "fee_discount": 0.6, "fee_min": 20, "tax_rate": 0.0015}
    from dt import review
    rc = {**review.review_cfg({}), **rc}
    r = {"net": 2000, "result": "target", "entry": 100.0, "stop": 98.0, "low": 97.5, "high": 104.0}
    p = optimize._trade_pct(r, rc, short=False)
    assert -2.5 < p < 2.0   # 推估賺、悲觀賠，取平均
    assert optimize._trade_pct({"result": "miss"}, rc, short=False) is None
