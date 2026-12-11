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
