"""輸出：候選網頁、picks.json、Discord 通知（webhook）。"""
import html
import json
import os
import urllib.request
from datetime import datetime

from .debug import TZ, redact  # noqa: F401
from . import review

DISCLAIMER = "僅依公開資料與固定規則計算，不是投資建議；進場價為「昨高上方一檔」，未使用今日試撮價。"


def pages_url():
    if os.environ.get("PAGES_URL"):
        return os.environ["PAGES_URL"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        o, n = repo.split("/", 1)
        return f"https://{o}.github.io/{n}/"
    return ""


def write_outputs(trade_date, result, reason, warnings, out_dir="docs"):
    os.makedirs(out_dir, exist_ok=True)
    try:  # 覆蓋前先把上一份候選存檔，盤後檢討要用
        with open(os.path.join(out_dir, "picks.json"), encoding="utf-8") as f:
            review.archive_picks(json.load(f))
    except (OSError, ValueError):
        pass
    picks = result["picks"] if result and not reason else []
    shorts = (result.get("shorts") or {}).get("picks", []) if result and not reason else []
    with open(os.path.join(out_dir, "picks.json"), "w", encoding="utf-8") as f:
        json.dump({"tradeDate": trade_date, "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"), "reason": reason, "warnings": warnings, "picks": picks, "shorts": shorts,
                   "gap": (result or {}).get("gap") if not reason else None,
                   "outlookFilter": (result or {}).get("outlook_filter")},
                  f, ensure_ascii=False, indent=1)
    e = html.escape
    if picks:
        rows = "".join(
            f"<tr><td>{p['rank']}</td><td>{e(p['symbol'])}</td><td>{e(p['name'])}</td><td>{e(p['market'])}</td>"
            f"<td>{e(p['sector'])}</td><td>{p['volumeRatio']}</td><td class='en'>{p['entryPrice']}</td><td>{p['stopPrice']}</td>"
            f"<td>{p['targetPrice']}</td><td>{p['riskReward']}</td><td>{e(p['reason'])}</td></tr>" for p in picks)
        body = ("<div class='wrap'><table><tr><th>#</th><th>代號</th><th>名稱</th><th>市場</th><th>族群</th><th>量能倍數</th>"
                f"<th>進場</th><th>停損</th><th>目標</th><th>風報比</th><th>理由</th></tr>{rows}</table></div>")
    else:
        body = f"<p class='big'>今天資料不足、暫不出候選。</p><p>{e(reason or '沒有任何一檔通過全部條件')}</p>"
    if shorts:
        srows = "".join(
            f"<tr><td>{p['rank']}</td><td>{e(p['symbol'])}</td><td>{e(p['name'])}</td><td>{e(p['market'])}</td>"
            f"<td>{e(p['sector'])}</td><td>{p['volumeRatio']}</td><td class='en'>{p['entryPrice']}</td><td>{p['stopPrice']}</td>"
            f"<td>{p['targetPrice']}</td><td>{p['riskReward']}</td><td>{e(p['reason'])}</td></tr>" for p in shorts)
        body += ("<h2>做空候選（先賣後買）</h2><div class='wrap'><table><tr><th>#</th><th>代號</th><th>名稱</th><th>市場</th><th>族群</th>"
                 f"<th>量能倍數</th><th>空進</th><th>停損</th><th>目標</th><th>風報比</th><th>理由</th></tr>{srows}</table></div>")
    warn = "".join(f"<li>{e(w)}</li>" for w in warnings)
    page = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>當沖候選 {e(trade_date)}</title>
<style>:root{{--bg:#f6f7f9;--c:#fff;--t:#1c1e21;--m:#7a808a;--en:#1971c2}}
@media(prefers-color-scheme:dark){{:root{{--bg:#111318;--c:#1a1d24;--t:#e8eaee;--m:#8b919c;--en:#4dabf7}}}}
body{{margin:0;background:var(--bg);color:var(--t);font:13px/1.35 system-ui,"Noto Sans TC",sans-serif}}
main{{max-width:1000px;margin:0 auto;padding:12px 8px 28px}}h1{{font-size:1.25rem;margin:4px 0}}h2{{font-size:1.05rem;margin:14px 0 6px}}
.wrap{{overflow-x:auto}}table{{border-collapse:collapse;background:var(--c);width:100%}}
th,td{{padding:4px 6px;border-bottom:1px solid #8883;white-space:nowrap;text-align:left}}td:last-child{{white-space:normal;min-width:300px;font-size:12px;color:var(--m)}}
td.en{{color:var(--en);font-weight:600}}
.big{{font-size:1.1rem}}.m{{color:var(--m);font-size:12px;margin:4px 0}}.w{{background:#faad1422;padding:6px 10px 6px 24px;border-radius:8px;margin:6px 0}}</style></head>
<body><main><h1>當沖候選　{e(trade_date)}</h1>
<p class="m">資料日：{e(result['latest_date']) if result else '—'}　<a href="debug.html">除錯報告</a></p>
{('<ul class="w">' + warn + '</ul>') if warn else ''}{body}<p class="m">{e(DISCLAIMER)}</p></main></body></html>"""
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)


def _md(s):
    """Discord markdown 跳脫：股名裡的 *（如聖暉*）不要變成斜體標記。"""
    return "".join("\\" + ch if ch in "\\*_`~" else ch for ch in str(s))


def _outlook_line(outlook):
    """大盤預估一行：偏向＋美股隔夜重點（費半/S&P/VIX）＋台指夜盤。"""
    if not outlook:
        return None
    b, us = outlook.get("bias") or {}, outlook.get("us") or {}
    parts = []
    for sym, label in (("^SOX", "費半"), ("^SPX", "S&P"), ("^VIX", "VIX")):
        if sym in us:
            parts.append(f"{label} {us[sym]['chg']:+.2f}%")
    night = outlook.get("night_chg")
    if night is not None:
        parts.append(f"台指夜盤 {night:+.2f}%")
    icon = "🔴" if b.get("score", 0) <= -30 else "🟢" if b.get("score", 0) >= 30 else "🟡"
    return f"{icon} 大盤預估：{b.get('label', '')}（{b.get('score', 0):+.0f}）" + (f"｜{'、'.join(parts)}" if parts else "")


def notify_text(trade_date, result, reason, warnings, run, debug_link=True, outlook=None):
    L = [f"**當沖候選 {_md(trade_date)}**" + (f"（資料日 {_md(result['latest_date'])}）" if result else "")]
    ol = _outlook_line(outlook)
    if ol:
        L.append(ol)
        if (outlook.get("bias") or {}).get("score", 0) <= -30 and result and result.get("picks"):
            L.append("⚠️ 大盤偏空訊號強：做多候選開盤若跌破停損就不要進場（詳見大盤預估頁）")
    g = (result or {}).get("gap") if not reason else None
    if g:
        r = g["rules"]
        L.append(f"🎯 **開盤跳空**｜09:00 開盤後推播：做空（主要）開盤漲 {r['short_min']:g}%～{r['short_max']:g}% → 開盤賣、收盤買回"
                 f"（3 年回測每筆約 −0.6%）；參考：開盤跌 {-r['long_gap']:g}%～{-r['long_floor']:g}% → 開盤買、收盤賣（約 +1.5%～2%）。"
                 f"各最多 {r['max_per_side']} 檔、每檔 1 張，候選池 {len(g['universe'])} 檔。")
    if reason or not (result and result["picks"]):
        L.append("今天資料不足、暫不出候選。" if reason else "今天沒有任何一檔通過全部條件。")
        if reason:
            L.append(_md(reason))
    else:
        L.append("📈 **做多候選（主要）**｜⚠️ 3 年回測每筆平均淨虧約 0.6%，請控制部位")
        for p in result["picks"]:
            L.append(f"\n**{p['rank']}. {_md(p['symbol'])} {_md(p['name'])}** {_md(p['sector'])}"
                     f"\n進 {p['entryPrice']} ／ 損 {p['stopPrice']} ／ 標 {p['targetPrice']}｜風報比 {p['riskReward']}"
                     + (f"\n開盤在 {p['openMin']:g}～{p.get('openHi', p['openMax']):g} 才做（開低不做；開到進場價以上算跳空不追）" if p.get("openMin") is not None else "")
                     + f"\n{_md(p['reason'])}" + (f"\n單筆上限約 {p['posMax'][0]:,}～{p['posMax'][1]:,} 萬" if p.get("posMax") else ""))
    shorts = (result.get("shorts") or {}).get("picks", []) if result and not reason else []
    if shorts:
        L.append("\n**── 參考・舊做空候選（先賣後買）──**\n⚠️ 只供參考：3 年回測每筆平均淨虧約 0.7%")
        for p in shorts:
            L.append(f"\n**{p['rank']}. {_md(p['symbol'])} {_md(p['name'])}** {_md(p['sector'])}"
                     f"\n空 {p['entryPrice']} ／ 損 {p['stopPrice']} ／ 標 {p['targetPrice']}｜風報比 {p['riskReward']}"
                     f"\n{_md(p['reason'])}")
        L.append("⚠️ 已排除不可當沖、暫停先賣後買的股票；平盤以下能否放空、借券請自行確認。")
    if warnings:
        L.append("\n⚠️ " + "\n⚠️ ".join(_md(w) for w in warnings))
    probs = run.problems()
    if probs:
        L.append(f"\n🔧 除錯：{_md(run.summary())}（" + "、".join(_md(s.name) for s in probs[:6]) + "）")
    url = pages_url()
    if url:
        L.append(f"\n完整候選：{url}" + (f"\n除錯報告：{url}debug-{run.name}.html" if debug_link else ""))
    L.append("\n" + DISCLAIMER)
    return "\n".join(L)


def _chunks(text, limit=1900):
    """Discord 單則 content 上限 2000 字：沿換行切成多則，每則不超限。"""
    out, cur = [], ""
    for line in str(text).split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        out.append(cur)
    return out or [""]


def post_discord(text, username="當沖候選", url=None):
    """POST 到 DISCORD_WEBHOOK_URL（或指定 url）；成功回 True，失敗 raise。webhook 網址本身就是密鑰，錯誤訊息要經 redact。"""
    url = url or os.environ.get("DISCORD_WEBHOOK_URL", "")
    for chunk in _chunks(text):
        data = json.dumps({"content": chunk, "username": username}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "daytrade-screener"})
        urllib.request.urlopen(req, timeout=20)
    return True


def send_discord(run, text):
    with run.step("discord") as st:
        if not os.environ.get("DISCORD_WEBHOOK_URL"):
            st.warn("沒有設定 DISCORD_WEBHOOK_URL，略過通知",
                    "Discord 頻道設定 → 整合 → Webhook 建一個，把網址加到 repo Settings → Secrets → Actions")
            return False
        try:
            post_discord(text)
            st.info("結果", "已送出")
            return True
        except Exception as ex:  # noqa: BLE001
            body = getattr(ex, "read", lambda: b"")()[:300]
            st.fail(f"Discord 失敗: {redact(repr(ex))} {redact(body)}",
                    "404=webhook 已刪除或網址錯；401/403=webhook 無效；429=送太頻繁，稍後再試")
            return False
