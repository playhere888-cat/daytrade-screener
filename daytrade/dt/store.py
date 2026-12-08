"""快照存取：data/snapshots/YYYY-MM-DD.json（每個交易日一份全市場收盤＋法人）。"""
import hashlib
import json
import os

SNAP_DIR = os.path.join("data", "snapshots")


def _path(d):
    return os.path.join(SNAP_DIR, f"{d}.json")


def dates():
    if not os.path.isdir(SNAP_DIR):
        return []
    return sorted(f[:-5] for f in os.listdir(SNAP_DIR) if f.endswith(".json"))


def load(d):
    try:
        with open(_path(d), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def load_last(n):
    return [load(d) for d in dates()[-n:]]


def latest_before(d):
    ds = [x for x in dates() if x < d]
    return load(ds[-1]) if ds else None


def fingerprint(quotes):
    items = sorted((c, r["close"], r["volume"]) for c, r in quotes.items())
    return hashlib.md5(json.dumps(items).encode()).hexdigest()


def save(snap, keep=15):
    os.makedirs(SNAP_DIR, exist_ok=True)
    with open(_path(snap["date"]), "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, separators=(",", ":"))
    for d in dates()[:-keep]:
        os.remove(_path(d))
