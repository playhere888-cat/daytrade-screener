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
    s = review.simulate(P, q(99.5, 101, 97.5, 97.8), RC)      # 開→高(進場)→低(停損)
    assert s["result"] == "stop" and s["exit"] == 98.0 and s["net"] < -2000
    # 開盤靠近低點：先走低（還沒進場，不算停損）→ 再拉上去進場、到目標
    w = review.simulate(P, q(99, 105, 97, 100), RC)
    assert w["result"] == "target" and w["amb"]
    # 開盤靠近高點：先上去進場 → 再殺到停損
    assert review.simulate(P, q(99.8, 104.5, 97, 100), RC)["result"] == "target"
    assert review.simulate(P, q(99.8, 100.5, 97, 99), RC)["result"] == "stop"
    c = review.simulate(P, q(99, 102, 99, 101.5), RC)
    assert c["result"] == "close" and c["exit"] == 101.5 and c["pct"] == 1.5


def test_short_paths():
    S = {"symbol": "2", "name": "空", "entryPrice": 50.0, "stopPrice": 51.0, "targetPrice": 48.0}
    assert review.simulate(S, q(49.5, 50, 47, 48), RC, short=True)["result"] == "gap"
    t = review.simulate(S, q(50.5, 50.8, 47.5, 48.2), RC, short=True)
    assert t["result"] == "target" and t["gross"] == 2000 and t["pct"] == 4.0
    assert review.simulate(S, q(50.5, 51.2, 49.8, 50), RC, short=True)["result"] == "stop"
    assert review.simulate(S, None, RC, short=True)["result"] == "nodata"


def test_open_filter():
    p = {**P, "openMin": 99.0, "openMax": 101.0}
    assert review.simulate(p, q(98.5, 105, 98, 104), RC)["result"] == "openskip"
    assert review.simulate(p, q(99.5, 105, 99, 104), RC)["result"] == "target"
    assert review.simulate(p, q(100.5, 105, 100, 104), RC)["result"] == "gap"   # 預設：跳空不追


def test_gap_entry_open_variant():
    rc = {**RC, "gap_entry": "open"}
    p = {**P, "openMin": 99.0, "openMax": 101.0, "prevClose": 99.0}
    r = review.simulate(p, q(100.5, 105, 100, 104), rc)      # 開盤進場，停損目標平移 +0.5
    assert r["result"] == "target" and r["gapEntry"] and r["entry"] == 100.5 and r["exit"] == 104.5
    s = review.simulate(p, q(100.5, 101, 98.2, 99), rc)       # 開→高→低：碰平移後停損 98.5
    assert s["result"] == "stop" and s["exit"] == 98.5
    assert review.simulate(p, q(101.5, 105, 100, 104), rc)["result"] == "openskip"


def test_cost_and_summary():
    # 100 元買、104 元賣：手續費 100000×0.001425×0.6=85.5→86、104000→89，稅 156
    assert review._cost(100000, 104000, RC) == 86 + 89 + 156
    rows = [review.simulate(P, q(99, 105, 99, 103), RC), review.simulate(P, q(101, 105, 100, 103), RC)]
    s = review._sum(rows)
    assert s["n"] == 2 and s["trades"] == 1 and s["skip"] == 1 and s["winRate"] == 100


def test_provisional_then_final(tmp_path, monkeypatch):
    import json, os
    monkeypatch.chdir(tmp_path)
    os.makedirs("docs/data")
    doc = {"tradeDate": "2026-12-10", "picks": [dict(P, rank=1)], "shorts": []}
    d = review.provisional({}, doc, {"1111": q(99, 105, 99, 103)}, out_dir="docs")
    assert d["provisional"] and d["sum"]["trades"] == 1
    cur = json.load(open("docs/data/review.json"))
    assert cur["days"][0]["date"] == "2026-12-10" and cur["days"][0]["provisional"]
    # 正式版（收盤快照）產生後，build() 只留正式版
    monkeypatch.setattr(review.store, "dates", lambda: ["2026-12-10"])
    monkeypatch.setattr(review.store, "load", lambda d: {"quotes": {"1111": q(99, 105, 99, 103)}})
    json.dump(doc, open("docs/picks.json", "w"))
    out = review.build({}, out_dir="docs")
    assert len(out["days"]) == 1 and not out["days"][0].get("provisional")
    # 沒有正式版的日子，暫定版保留
    review.provisional({}, dict(doc, tradeDate="2026-12-11"), {"1111": q(99, 105, 99, 103)}, out_dir="docs")
    out = review.build({}, out_dir="docs")
    assert [x["date"] for x in out["days"]] == ["2026-12-11", "2026-12-10"]


def test_archive_keeps_premarket_version(tmp_path, monkeypatch):
    import json, os
    monkeypatch.chdir(tmp_path)
    am = {"tradeDate": "2026-12-11", "generatedAt": "2026-12-11T08:19:00+08:00", "picks": [{"symbol": "A"}], "shorts": []}
    noon = {"tradeDate": "2026-12-11", "generatedAt": "2026-12-11T12:09:00+08:00", "picks": [], "shorts": [{"symbol": "B"}]}
    review.archive_picks(am)
    review.archive_picks(noon)                     # 盤中重選：不覆蓋盤前名單
    review.archive_picks(noon)
    with open(os.path.join("data", "picks", "2026-12-11.json"), encoding="utf-8") as f:
        assert json.load(f)["picks"] == [{"symbol": "A"}]
    assert os.path.exists(os.path.join("data", "picks", "2026-12-11-1209.json.late"))
    assert review.premarket_picks(noon)["picks"] == [{"symbol": "A"}]
    eve = {"tradeDate": "2026-12-14", "generatedAt": "2026-12-11T18:40:00+08:00", "picks": [{"symbol": "C"}]}
    review.archive_picks(eve)
    review.archive_picks({**eve, "generatedAt": "2026-12-12T06:10:00+08:00", "picks": [{"symbol": "D"}]})   # 盤前重選：覆蓋
    with open(os.path.join("data", "picks", "2026-12-14.json"), encoding="utf-8") as f:
        assert json.load(f)["picks"] == [{"symbol": "D"}]


def test_write_outputs_has_generated_at(tmp_path):
    import json as _j
    from dt import output
    res = {"latest_date": "2026-12-11", "picks": [], "shorts": {"picks": []}}
    output.write_outputs("2026-12-14", res, None, [], out_dir=str(tmp_path))
    d = _j.load(open(tmp_path / "picks.json", encoding="utf-8"))
    assert d["generatedAt"] and "fades" not in d


def test_gap_universe_picks_and_review():
    from dt import screen
    def s(qs): return {"quotes": qs}
    base = {"name": "x", "market": "TWSE", "value": 3e8, "close": 100.0}
    hist = [s({c: dict(base) for c in ("A", "B", "C", "D", "E")}) for _ in range(12)]
    latest = s({c: dict(base) for c in ("A", "B", "C", "D", "E")})
    latest["quotes"]["E"]["close"] = 5.0                     # 太便宜
    g = screen.gap_universe({}, hist + [latest], {"twse_punish": {"D"}}, {"C": {"dt": False}})
    assert [u["symbol"] for u in g["universe"]] == ["A", "B"]
    q = {"A": {"open": 92.0, "high": 96, "low": 91, "close": 95.0}, "B": {"open": 90.0, "high": 91, "low": 90, "close": 90.0}}
    gl, gs = screen.gap_picks(g, q)
    assert gl == [] and gs == []                                # 跌深買進已停用
    g2 = {**g, "rules": {**g["rules"], "long_enabled": True}}
    assert [p["symbol"] for p in screen.gap_picks(g2, q)[0]] == ["A"]   # 開啟時 B 開跌停（-10%）不做
    d = review.review_day({"tradeDate": "2026-12-14", "picks": [], "shorts": [{"symbol": "Z"}], "gap": g}, {"quotes": q}, RC)
    assert d["mode"] == 3 and d["sum"]["n"] == 0 and d["shorts"] == [] and "gapLongs" not in d   # 舊做空、跌深買進都不列
    # 開盤漲 7%～9.5% 做空（主要），開在漲停的不做；主要合計＝做多候選＋跳空做空
    q2 = {"A": {"open": 108.0, "high": 109, "low": 104, "close": 105.0}, "B": {"open": 110.0, "high": 110, "low": 110, "close": 110.0}}
    gl, gs = screen.gap_picks(g, q2)
    assert gl == [] and [p["symbol"] for p in gs] == ["A"]
    d = review.review_day({"tradeDate": "2026-12-14", "picks": [], "shorts": [], "gap": g}, {"quotes": q2}, RC)
    r = d["gapShorts"][0]
    assert r["entry"] == 108.0 and r["exit"] == 105.0 and 2600 < r["net"] < 2700 and d["sum"]["trades"] == 1
