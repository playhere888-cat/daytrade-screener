import os

import pytest

from dt import debug, live

REAL_DOCS = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "docs"))


@pytest.fixture(autouse=True)
def _no_writes_to_real_site(tmp_path, monkeypatch):
    """測試不要改到真正的網站檔（docs/debug-*.html、docs/data/live_events.json）。
    測試自己切到暫存資料夾的不受影響；還在專案資料夾時才改寫到暫存區。"""
    orig = debug.Run.write

    def write(self, out_dir="docs"):
        if os.path.realpath(out_dir) == REAL_DOCS:
            out_dir = str(tmp_path / "docs")
        return orig(self, out_dir)
    monkeypatch.setattr(debug.Run, "write", write)
    if os.path.realpath(os.path.dirname(os.path.dirname(live.EVENTS_PATH))) == REAL_DOCS:
        monkeypatch.setattr(live, "EVENTS_PATH", str(tmp_path / "docs" / "data" / "live_events.json"))
