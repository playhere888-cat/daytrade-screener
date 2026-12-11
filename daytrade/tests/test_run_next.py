import json
from types import SimpleNamespace

import run as R


def test_next_trading_day():
    cfg = {"skip_dates": ["2026-12-14"]}
    assert R.next_trading_day("2026-12-10", cfg) == "2026-12-11"
    assert R.next_trading_day("2026-12-11", cfg) == "2026-12-15"   # 跳過週末與休市


def test_notified_marker(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert R.notified_date() is None
    R.mark_notified("2026-12-11")
    assert R.notified_date() == "2026-12-11"


def test_screen_next_skips_when_snapshot_stale(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from datetime import datetime
    from dt.debug import TZ
    monkeypatch.setattr(R.store, "dates", lambda: ["2026-12-09"])
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 10, 21, 40, tzinfo=TZ)
    monkeypatch.setattr(R, "datetime", FakeDT)
    called = []
    monkeypatch.setattr(R.screen, "run_screen", lambda *a, **k: called.append(1))
    args = SimpleNamespace(date=None, next=True, no_notify=True, skip_if_done=False)
    assert R.cmd_screen({"skip_dates": []}, args) == 0
    assert not called                       # 12/10 收盤快照還沒存 → 不會拿 12/09 去選 12/10


def test_afternoon_uses_exchange_by_market_case(tmp_path, monkeypatch):
    """快照的 market 是大寫 TWSE/TPEX：上市要用 tse_ 查 MIS，存回去也要大寫。"""
    from dt import live, store
    monkeypatch.chdir(tmp_path)
    prev = {"date": "2026-12-10", "quotes": {"2330": {"market": "TWSE"}, "6488": {"market": "TPEX"}}}
    monkeypatch.setattr(R.S, "get_trading_date", lambda run, cfg: "2026-12-11")
    monkeypatch.setattr(store, "load", lambda d: None)
    monkeypatch.setattr(store, "latest_before", lambda d: prev)
    asked, saved = [], []

    class FakeMis:
        def fetch(self, ex):
            asked.extend(ex)
            return None, [{"c": "2330" if i == 0 else str(9000 + i), "n": "台積電", "ex": "tse", "z": "2010", "y": "2110",
                           "o": "2050", "h": "2060", "l": "2000", "v": "50000"} for i in range(900)]
    monkeypatch.setattr(live, "Mis", FakeMis)
    monkeypatch.setattr(store, "save", lambda snap, keep: saved.append(snap))
    monkeypatch.setattr(R, "cmd_screen", lambda cfg, args: 0)
    R.cmd_afternoon({}, None)
    assert "tse_2330.tw" in asked and "otc_6488.tw" in asked
    assert saved and saved[0]["quotes"]["2330"]["market"] == "TWSE"
