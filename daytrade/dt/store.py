"""快照存取：data/snapshots/YYYY-MM-DD.json.gz（每個交易日一份全市場收盤＋法人）。

gzip 壓縮約可省 84% 空間（888KB → 146KB），repo 與 clone 都快很多。
舊的 .json 仍可讀；migrate_legacy() 會把舊檔轉成 .json.gz（snapshot／screen 執行時自動做，
由 Actions 的 commit 步驟一起推上來）。load() 有同程序快取：同一輪執行裡 overview／web／review
會重複讀同一批快照，快取以檔案 mtime+size 為鍵，檔案一變就失效。
注意：load() 回傳快取物件本身，呼叫端若要改內容請改完呼叫 save()（現有呼叫端都是這樣）。
"""
import gzip
import hashlib
import json
import os

SNAP_DIR = os.path.join("data", "snapshots")
_cache = {}   # abspath -> (mtime_ns, size, snap)


def _path(d):
    return os.path.join(SNAP_DIR, f"{d}.json.gz")


def _legacy_path(d):
    return os.path.join(SNAP_DIR, f"{d}.json")


def _existing(d):
    """該日期實際存在的檔案（新格式優先），沒有回 None。"""
    for p in (_path(d), _legacy_path(d)):
        if os.path.exists(p):
            return p
    return None


def dates():
    if not os.path.isdir(SNAP_DIR):
        return []
    out = set()
    for f in os.listdir(SNAP_DIR):
        if f.endswith(".json.gz"):
            out.add(f[:-8])
        elif f.endswith(".json"):
            out.add(f[:-5])
    return sorted(out)


def load(d):
    p = _existing(d)
    if not p:
        return None
    try:
        st = os.stat(p)
    except OSError:
        return None
    key = os.path.abspath(p)
    hit = _cache.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        opener = gzip.open if p.endswith(".gz") else open
        with opener(p, "rt", encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError, EOFError):
        return None   # 檔案壞了就當這天沒有，不要讓整個 screen／snapshot 掛掉
    _cache[key] = (st.st_mtime_ns, st.st_size, snap)
    return snap


def load_last(n):
    return [load(d) for d in dates()[-n:]]


def latest_before(d):
    ds = [x for x in dates() if x < d]
    return load(ds[-1]) if ds else None


def fingerprint(quotes):
    items = sorted((c, r["close"], r["volume"]) for c, r in quotes.items())
    return hashlib.md5(json.dumps(items).encode()).hexdigest()


def save(snap, keep=15):
    keep = max(1, keep)
    os.makedirs(SNAP_DIR, exist_ok=True)
    raw = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with open(_path(snap["date"]), "wb") as f:
        f.write(gzip.compress(raw, compresslevel=6, mtime=0))
    legacy = _legacy_path(snap["date"])
    if os.path.exists(legacy):
        os.remove(legacy)
    st = os.stat(_path(snap["date"]))
    _cache[os.path.abspath(_path(snap["date"]))] = (st.st_mtime_ns, st.st_size, snap)
    for d in dates()[:-keep]:
        for p in (_path(d), _legacy_path(d)):
            if os.path.exists(p):
                os.remove(p)
            _cache.pop(os.path.abspath(p), None)


def migrate_legacy():
    """把舊的 .json 快照轉成 .json.gz；回傳轉換天數。壞掉的檔案留著不動（load 會跳過）。"""
    if not os.path.isdir(SNAP_DIR):
        return 0
    n = 0
    for f in sorted(os.listdir(SNAP_DIR)):
        if not f.endswith(".json"):
            continue
        d, src = f[:-5], os.path.join(SNAP_DIR, f)
        try:
            with open(src, "rb") as fh:
                raw = fh.read()
            json.loads(raw)   # 先確認可解析，壞檔不要轉
            with open(_path(d), "wb") as fh:
                fh.write(gzip.compress(raw, compresslevel=6, mtime=0))
            os.remove(src)
            _cache.pop(os.path.abspath(src), None)
            n += 1
        except (OSError, ValueError):
            continue
    return n
