import json, os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dt import diary


def F(t, side, price, lots=1, date="2026/12/10", sym="TMF", no=None):
    return {"date": date, "filled_time": t, "symbol": sym, "expiry_date": "202612", "buy_sell": side,
            "filled_price": price, "filled_lots": lots, "filled_no": no or t}


def test_normalize_and_pair_fifo():
    raw = [F("09:18:01.100", "Sell", 39297), F("09:18:40.000", "Buy", 39243),          # 空 +54
           F("09:29:00.000", "Sell", 39277, 2), F("09:37:00.000", "Buy", 39196),       # 空 2 口，先平 1 口 +81
           F("09:37:30.000", "Buy", 39165), F("09:41:00.000", "Buy", 39000)]           # 平第 2 口（+112）、再開 1 口多單
    fills = diary.normalize_fills(raw)
    assert fills[0]["ts"] == "2026-12-10 09:18:01" and fills[0]["side"] == "sell"
    trades, left = diary.pair_trades(fills, 4.6)
    assert [(t["side"], t["pts"]) for t in trades] == [("short", 54), ("short", 81), ("short", 112)]
    assert trades[0]["inTs"] == "2026-12-10 09:18:01" and trades[0]["outPrice"] == 39243
    assert trades[0]["net"] == 49.4 and left == 1
    s = diary.summarize(trades, 4.6)
    assert s == {"trades": 3, "win": 3, "loss": 0, "gross": 247, "net": 233.2, "cost": 4.6}


def test_session_window_and_contract_code():
    assert diary.session_window("2026-12-10", "day") == ("2026-12-10 08:45:00", "2026-12-10 13:45:59")
    assert diary.session_window("2026-12-10", "night") == ("2026-12-10 15:00:00", "2026-12-11 05:00:59")
    assert diary.contract_code("TMF", "202612") == "TMFL6" and diary.contract_code("TXF", "202701") == "TXFA7"


def test_candles_normalize():
    raw = {"data": [{"date": "2026-12-10T09:14:00.000+08:00", "open": 2, "high": 3, "low": 1, "close": 2, "volume": 5},
                    {"date": "2026-12-10T09:13:00.000+08:00", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 4}]}
    c = diary.normalize_candles(raw)
    assert c[0] == ["2026-12-10 09:13", 1, 2, 1, 2, 4] and len(c) == 2


def test_encrypt_roundtrip_and_save_index():
    env = diary.encrypt({"a": "中文", "n": 1}, "pw", 1000)
    assert "中文" not in json.dumps(env) and diary.decrypt(env, "pw") == {"a": "中文", "n": 1}
    try:
        diary.decrypt(env, "wrong")
        assert False, "wrong password must fail"
    except Exception:
        pass
    cfg = {"diary": {"kdf_iter": 1000}}
    fills = diary.normalize_fills([F("09:18:01", "Sell", 100), F("09:20:00", "Buy", 90),
                                   F("16:00:00", "Buy", 50)])   # 夜盤時間的不算進日盤
    e = diary.build_day("2026-12-10", "day", fills, [], cfg)
    assert e["fills"] == 2 and e["summary"]["trades"] == 1 and e["pointValue"] == {"TMF": 10}
    with tempfile.TemporaryDirectory() as d:
        diary.save(e, "pw", cfg, d)
        e2 = dict(e, session="night")
        diary.save(e2, "pw", cfg, d)
        idx = diary.decrypt(json.load(open(os.path.join(d, "index.json"))), "pw")
        assert [x["key"] for x in idx] == ["2026-12-10-night", "2026-12-10-day"]
        raw = open(os.path.join(d, "2026-12-10-day.json")).read()
        assert "TMF" not in raw and diary.decrypt(json.loads(raw), "pw")["summary"]["net"] == 5.4


def test_missing_secrets_skips():
    assert diary.run({}, env={}, log=lambda m: None) is None
    assert "FUBON_API_KEY 或 FUBON_PASSWORD" in diary.secrets_ok({"FUBON_ID": "x"})
