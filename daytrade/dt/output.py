"""輸出：候選網頁、picks.json、Telegram 通知。"""
import html
import json
import os
import urllib.parse
import urllib.request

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
        json.dump({"tradeDate": trade_date, "reason": reason, "warnings": warnings, "picks": picks, "shorts": shorts},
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


def telegram_text(trade_date, result, reason, warnings, run, debug_link=True):
    e = html.escape
    L = [f"<b>當沖候選 {e(trade_date)}</b>" + (f"（資料日 {e(result['latest_date'])}）" if result else "")]
    if reason or not (result and result["picks"]):
        L.append("今天資料不足、暫不出候選。" if reason else "今天沒有任何一檔通過全部條件。")
        if reason:
            L.append(e(reason))
    else:
        for p in result["picks"]:
            L.append(f"\n<b>{p['rank']}. {e(p['symbol'])} {e(p['name'])}</b> {e(p['sector'])}"
                     f"\n進 {p['entryPrice']} ／ 損 {p['stopPrice']} ／ 標 {p['targetPrice']}｜風報比 {p['riskReward']}"
                     + (f"\n開盤在 {p['openMin']:g}～{p.get('openHi', p['openMax']):g} 才做（開低不做；開到進場價以上算跳空不追）" if p.get("openMin") is not None else "")
                     + f"\n{e(p['reason'])}" + (f"\n單筆上限約 {p['posMax'][0]:,}～{p['posMax'][1]:,} 萬" if p.get("posMax") else ""))
    shorts = (result.get("shorts") or {}).get("picks", []) if result and not reason else []
    if shorts:
        L.append("\n<b>── 做空候選（先賣後買）──</b>")
        for p in shorts:
            L.append(f"\n<b>{p['rank']}. {e(p['symbol'])} {e(p['name'])}</b> {e(p['sector'])}"
                     f"\n空 {p['entryPrice']} ／ 損 {p['stopPrice']} ／ 標 {p['targetPrice']}｜風報比 {p['riskReward']}"
                     f"\n{e(p['reason'])}")
        L.append("⚠️ 已排除不可當沖、暫停先賣後買的股票；平盤以下能否放空、借券請自行確認。")
    if warnings:
        L.append("\n⚠️ " + "\n⚠️ ".join(e(w) for w in warnings))
    probs = run.problems()
    if probs:
        L.append(f"\n🔧 除錯：{e(run.summary())}（" + "、".join(e(s.name) for s in probs[:6]) + "）")
    url = pages_url()
    if url:
        L.append(f'\n<a href="{e(url)}">完整候選</a>' + (f'　<a href="{e(url)}debug-{run.name}.html">除錯報告</a>' if debug_link else ""))
    L.append("\n" + e(DISCLAIMER))
    return "\n".join(L)[:3900]


def send_telegram(run, text):
    with run.step("telegram") as st:
        token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
        if not (token and chat):
            st.warn("沒有設定 TG_BOT_TOKEN / TG_CHAT_ID，略過通知", "到 repo Settings → Secrets 新增")
            return False
        data = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": "true"}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20)
            st.info("結果", "已送出")
            return True
        except Exception as ex:  # noqa: BLE001
            body = getattr(ex, "read", lambda: b"")()[:300]
            st.fail(f"Telegram 失敗: {redact(repr(ex))} {redact(body)}",
                    "401=token 錯；400 chat not found=chat id 錯或還沒對 bot 說過話；400 can't parse=訊息含非法 HTML")
            return False
