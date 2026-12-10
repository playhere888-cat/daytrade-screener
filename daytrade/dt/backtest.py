"""回測：用歷史快照逐日跑選股，隔天用開高低收模擬（與盤後檢討同一套規則）。
無法回溯的資料（當日處置名單、可當沖、月營收）視為通過，結果會略為樂觀。"""
import copy
from . import screen, store, review


def run(cfg, sectors, days=None, variant=None, snaps=None):
    cfg = copy.deepcopy(cfg)
    for k, v in (variant or {}).items():          # "criteria.vol_ratio_min": 3 這種寫法
        sec, key = k.split(".", 1)
        cfg.setdefault(sec, {})[key] = v
    cfg.setdefault("short", {})["enabled"] = False
    rc = review.review_cfg(cfg)
    snaps = snaps or [s for s in (store.load(d) for d in store.dates()) if s]
    need = cfg["criteria"]["avg_days"] + 1
    start = max(need - 1, len(snaps) - 1 - days) if days else need - 1
    rows = []
    for i in range(start, len(snaps) - 1):
        res = screen.run_screen(cfg, snaps[:i + 1][-(screen.SHORT_LOOK + 1):], {}, sectors, snaps[i + 1]["date"], {})
        nxt = snaps[i + 1]["quotes"]
        for p in res["picks"]:
            r = review.simulate(p, nxt.get(p["symbol"]), rc)
            r.update(date=snaps[i + 1]["date"], tags=p["tags"], rank=p["rank"], chg=p["changePct"], ratio=p["volumeRatio"])
            rows.append(r)
    return rows


def summary(rows):
    tr = [r for r in rows if "net" in r]
    s = review._sum(rows)
    s["avgNet"] = round(s["net"] / len(tr)) if tr else 0
    s["avgPct"] = round(sum(r["netPct"] for r in tr) / len(tr), 3) if tr else 0
    s["days"] = len({r["date"] for r in rows})
    return s
