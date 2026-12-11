"""除錯工具：記錄每個步驟的狀態／耗時／錯誤／欄位對應／篩選漏斗，輸出 JSON 與 HTML 報告。"""
import glob
import html
import json
import os
import re
import time
import traceback
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")
ICON = {"ok": "✅", "warn": "⚠️", "error": "❌"}
_SECRET = re.compile(r"(bot\d+:)[A-Za-z0-9_\-]+|(token=)[^&\s]+", re.I)


_DISCORD_HOOK = re.compile(r"(discord(?:app)?\.com/api/webhooks/\d+/)[\w.\-]+")


def redact(s):
    """任何寫進 log / 報告 / 通知的文字都先遮掉 token（含 Discord webhook 網址的 token 段）。"""
    s = _DISCORD_HOOK.sub(r"\1***", str(s))
    return _SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "***", s)


class StepError(Exception):
    """步驟失敗（已知原因）。"""


def die(st, msg, hint=None):
    st.fail(msg, hint)
    raise StepError(msg)


class Step:
    def __init__(self, run, name, critical=False):
        self.run, self.name, self.critical = run, name, critical
        self.status, self.error, self.ms = "ok", None, 0
        self.infos, self.warnings, self.hints = {}, [], []

    def info(self, k, v):
        self.infos[k] = v

    def hint(self, h):
        if h and h not in self.hints:
            self.hints.append(h)

    def warn(self, msg, hint=None):
        self.warnings.append(redact(msg))
        self.hint(hint)
        if self.status == "ok":
            self.status = "warn"

    def fail(self, msg, hint=None):
        self.error, self.status = redact(msg), "error"
        self.hint(hint)

    @property
    def ok(self):
        return self.status != "error"

    def __enter__(self):
        self._t0 = time.time()
        return self

    def __exit__(self, et, ev, tb):
        self.ms = int((time.time() - self._t0) * 1000)
        if ev is not None:
            self.status = "error"
            if isinstance(ev, StepError):
                self.error = self.error or redact(str(ev))
            else:  # 非預期錯誤：保留 traceback，方便直接定位程式行
                self.error = redact("".join(traceback.format_exception(et, ev, tb))[-1800:])
                self.hint("非預期例外：看上面 traceback 最後幾行的檔名與行號")
        self.run._finish(self)
        return True  # 吞掉例外，讓後續步驟繼續；呼叫端用 st.ok 判斷

    def to_dict(self):
        return {"name": self.name, "status": self.status, "critical": self.critical, "ms": self.ms,
                "infos": self.infos, "warnings": self.warnings, "error": self.error, "hints": self.hints}


class Run:
    def __init__(self, name):
        self.name = name
        self.t0 = datetime.now(TZ)
        self.run_id = self.t0.strftime("%Y%m%d-%H%M%S")
        self.steps, self.funnel, self.notes = [], [], []
        self._raw_n = 0
        self.verbose = os.environ.get("DEBUG") == "1"

    def step(self, name, critical=False):
        return Step(self, name, critical)

    def note(self, msg):
        self.notes.append(redact(msg))
        print("📝", redact(msg))

    def save_raw(self, label, body):
        """原始回應存到 debug/raw/<run_id>/，Actions 會當成 artifact 上傳。"""
        try:
            self._raw_n += 1
            d = os.path.join("debug", "raw", self.run_id)
            os.makedirs(d, exist_ok=True)
            safe = re.sub(r"[^\w.-]+", "_", label)[:60]
            with open(os.path.join(d, f"{self._raw_n:02d}-{safe}.txt"), "wb") as f:
                f.write(body[:3_000_000])
        except OSError:
            pass

    def _finish(self, st):
        self.steps.append(st)
        print(f"{ICON[st.status]} {st.name} ({st.ms}ms)")
        if st.status != "ok" or self.verbose:
            for k, v in st.infos.items():
                print(f"     {k}: {v}")
            for w in st.warnings:
                print(f"     ⚠ {w}")
            if st.error:
                print("     ✗ " + st.error.replace("\n", "\n       "))
            for h in st.hints:
                print(f"     💡 {h}")

    def problems(self):
        return [s for s in self.steps if s.status != "ok"]

    def failed_critical(self):
        return [s for s in self.steps if s.status == "error" and s.critical]

    def summary(self):
        c = {k: sum(1 for s in self.steps if s.status == k) for k in ICON}
        return f"✅{c['ok']} ⚠️{c['warn']} ❌{c['error']}"

    def to_dict(self):
        return {"run": self.name, "run_id": self.run_id, "started": self.t0.isoformat(),
                "summary": self.summary(), "notes": self.notes, "funnel": self.funnel,
                "steps": [s.to_dict() for s in self.steps]}

    def render_html(self):
        e = html.escape
        gh = ""
        if os.environ.get("GITHUB_RUN_ID") and os.environ.get("GITHUB_REPOSITORY"):
            url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
            gh = f'<p>原始回應與完整 log：<a href="{e(url)}">GitHub Actions 這次執行（Artifacts 內有 debug-raw）</a></p>'
        rows = []
        for s in self.steps:
            det = ""
            if s.error:
                det += f"<pre class='err'>{e(s.error)}</pre>"
            det += "".join(f"<div class='w'>⚠ {e(w)}</div>" for w in s.warnings)
            det += "".join(f"<div class='h'>💡 {e(h)}</div>" for h in s.hints)
            if s.infos:
                det += "<pre>" + e(json.dumps(s.infos, ensure_ascii=False, indent=1, default=str)) + "</pre>"
            rows.append(f"<tr class='{s.status}'><td>{ICON[s.status]}</td><td>{e(s.name)}"
                        f"{' <b>(關鍵)</b>' if s.critical else ''}</td><td>{s.ms} ms</td>"
                        f"<td><details {'open' if s.status != 'ok' else ''}><summary>細節</summary>{det}</details></td></tr>")
        funnel = ""
        if self.funnel:
            funnel = "<h2>篩選漏斗</h2><table>" + "".join(
                f"<tr><td>{e(str(l))}</td><td>{n}</td></tr>" for l, n in self.funnel) + "</table>"
        notes = "".join(f"<li>{e(n)}</li>" for n in self.notes)
        return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>debug {e(self.name)}</title>
<style>:root{{--bg:#f6f7f9;--c:#fff;--t:#1c1e21;--m:#7a808a}}
@media(prefers-color-scheme:dark){{:root{{--bg:#111318;--c:#1a1d24;--t:#e8eaee;--m:#8b919c}}}}
body{{margin:0;background:var(--bg);color:var(--t);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:960px;margin:0 auto;padding:20px 14px 40px}}table{{width:100%;border-collapse:collapse;background:var(--c)}}
td{{padding:6px 10px;border-bottom:1px solid #8883;vertical-align:top}}tr.error td{{background:#ff4d4f22}}tr.warn td{{background:#faad1422}}
pre{{white-space:pre-wrap;word-break:break-all;font-size:12px;margin:4px 0}}.err{{color:#ff4d4f}}.h{{color:#2f9e44}}.w{{color:#d98e04}}</style></head>
<body><main><h1>除錯報告：{e(self.name)}</h1><p>{e(self.t0.strftime('%Y-%m-%d %H:%M:%S'))}（台灣時間）　{e(self.summary())}</p>{gh}
{('<h2>備註</h2><ul>' + notes + '</ul>') if notes else ''}
<table><tr><td></td><td>步驟</td><td>耗時</td><td>內容</td></tr>{''.join(rows)}</table>{funnel}
<p><a href="debug.html">所有除錯報告</a>　<a href="index.html">候選頁</a></p></main></body></html>"""

    def write(self, out_dir="docs"):
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, f"debug-{self.name}.json"), "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(out_dir, f"debug-{self.name}.html"), "w", encoding="utf-8") as f:
            f.write(self.render_html())
        links = "".join(f'<li><a href="{os.path.basename(p)}">{os.path.basename(p)[6:-5]}</a></li>'
                        for p in sorted(glob.glob(os.path.join(out_dir, "debug-*.html"))))
        with open(os.path.join(out_dir, "debug.html"), "w", encoding="utf-8") as f:
            f.write(f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    f'<title>debug</title><h1>除錯報告</h1><ul>{links}</ul><p><a href="index.html">候選頁</a></p>')
