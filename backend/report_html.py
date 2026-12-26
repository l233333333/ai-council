"""把委员会审计报告渲染成独立 HTML 页面（无需前端构建，单文件可直接打开）。

用法：
    from .report_html import render_report_html
    html = render_report_html(audit_dict, evidence_dict_or_none)

结构：各段落由独立的小函数构建（行/卡片/折叠区），render_report_html 只组装。
"""
from __future__ import annotations

import html
import json
from typing import Optional

GRADE_META = {
    "green": ("通过", "#16a34a", "#dcfce7"),
    "yellow": ("存疑", "#ca8a04", "#fef9c3"),
    "red": ("风险", "#dc2626", "#fee2e2"),
}
GRADE_ORDER = {"green": 0, "yellow": 1, "red": 2}

_HEALTH_KEYS = [
    ("stars", "Star 数"), ("contributors", "贡献者数"),
    ("code_ratio", "代码占比"), ("has_tests", "有测试"),
    ("has_ci", "有 CI"), ("license", "许可证"),
    ("file_count", "文件数"), ("pushed_at", "最近推送"),
    ("archived", "已归档"), ("looks_like_ml", "疑似 ML 项目"),
]


def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


def _grade_badge(grade: str) -> str:
    g = (grade or "").lower()
    label, fg, bg = GRADE_META.get(g, ("未知", "#6b7280", "#f3f4f6"))
    return (f'<span class="badge" style="color:{fg};background:{bg};'
            f'border:1px solid {fg}">{_esc(g)} · {label}</span>')


def _worst_grade(dimensions: dict) -> str:
    worst = "green"
    for v in (dimensions or {}).values():
        g = (v.get("grade") or "").lower()
        if GRADE_ORDER.get(g, 1) > GRADE_ORDER.get(worst, 0):
            worst = g
    return worst


# ---------------------------------------------------------------- 证据汇总行

def _fmt_health_value(key: str, v) -> str:
    if isinstance(v, bool):
        return "✅" if v else "❌"
    if key == "code_ratio" and isinstance(v, (int, float)):
        return f"{v:.0%}"
    return v


def _health_rows(health: dict) -> list[tuple[str, object]]:
    return [(label, _fmt_health_value(key, health[key]))
            for key, label in _HEALTH_KEYS if key in health]


def _tool_rows(items: list) -> list[tuple[str, str]]:
    rows = []
    for t in items or []:
        if not isinstance(t, dict):
            continue
        sev = t.get("severity") or ""
        tag = f"[{t.get('status', '?')}{('/' + sev) if sev else ''}]"
        summary = t.get("summary") or t.get("error") or ""
        rows.append((f"工具 {t.get('tool', '?')}", f"{tag} {summary}"))
    return rows


def _evidence_summary(evidence: Optional[dict]) -> str:
    """从证据包里挑关键硬指标，没证据包就只显示工具列表。"""
    if not evidence:
        return '<p class="muted">未找到对应证据包。</p>'
    health = (evidence.get("signals") or {}).get("repo_health") or {}
    rows = _health_rows(health)
    if evidence.get("commit_hash"):
        rows.append(("Commit", evidence["commit_hash"][:12]))
    rows += _tool_rows(evidence.get("items"))

    body = "".join(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>"
                   for k, v in rows)
    flags = health.get("red_flags") or []
    if flags:
        body += ("<tr><th>红旗信号</th><td class='flag'>"
                 + "<br>".join(_esc(f) for f in flags) + "</td></tr>")
    return f"<table class='kv'>{body}</table>"


# ---------------------------------------------------------------- 页面段落

def _usage_html(usage: dict) -> str:
    """token 用量表：每个委员的调用次数与输入/输出/合计。"""
    if not usage:
        return '<p class="muted">无用量记录。</p>'
    rows, total_all = [], 0
    for mid, u in usage.items():
        total_all += u.get("total_tokens", 0)
        rows.append(
            f"<tr><th>{_esc(mid)}</th>"
            f"<td>{u.get('calls', 0)} 次 ｜ 输入 {u.get('prompt_tokens', 0):,}"
            f" ｜ 输出 {u.get('completion_tokens', 0):,}"
            f" ｜ 合计 <b>{u.get('total_tokens', 0):,}</b></td></tr>")
    rows.append(f"<tr><th>合计</th><td><b>{total_all:,}</b> tokens</td></tr>")
    return f"<table class='kv'>{''.join(rows)}</table>"


def _member_errors_html(errors: dict) -> str:
    """缺席委员警示横幅（调用失败的委员必须显式披露，不许静默缺席）。"""
    if not errors:
        return ""
    items = "".join(f"<li><b>{_esc(mid)}</b>：{_esc(reason)}</li>"
                    for mid, reason in errors.items())
    return (f"<div class='summary' style='border-left-color:#dc2626'>"
            f"<strong>🚫 缺席委员（结论未含其意见）</strong>"
            f"<ul style='margin:8px 0 0'>{items}</ul></div>")

def _suspect_badges(s3: dict) -> str:
    badges = []
    if s3.get("is_handwritten_suspect"):
        badges.append('<span class="suspect">⚠️ 疑似手搓代码</span>')
    if s3.get("is_hollow_suspect"):
        badges.append('<span class="suspect">⚠️ 疑似空壳仓库</span>')
    if not badges:
        badges.append('<span class="clean">✅ 未见手搓 / 空壳嫌疑</span>')
    return "".join(badges)


def _dim_cards(dims: dict) -> str:
    return "".join(
        f"""<div class="card">
  <div class="card-head"><h3>{_esc(dim)}</h3>{_grade_badge(v.get("grade"))}</div>
  <p>{_esc(v.get("reason"))}</p>
</div>"""
        for dim, v in dims.items())


def _disagreements_html(disagreements: list) -> str:
    if not disagreements:
        return '<p class="muted">委员会无分歧。</p>'
    return "<ol>" + "".join(f"<li>{_esc(d)}</li>"
                            for d in disagreements) + "</ol>"


def _json_details(title: str, payload: dict) -> str:
    return (f"<details><summary>{title}</summary>"
            f"<pre>{_esc(json.dumps(payload, ensure_ascii=False, indent=2))}"
            f"</pre></details>")


def _stage1_html(stage1: dict) -> str:
    html_parts = []
    for mid, v in (stage1 or {}).items():
        flag = " — ⚠️判手搓" if v.get("is_handwritten_suspect") else ""
        html_parts.append(_json_details(f"评审 {_esc(mid)}{flag}", v))
    return "".join(html_parts)


def _stage2_html(stage2: dict) -> str:
    html_parts = []
    for mid, v in (stage2 or {}).items():
        if mid == "_anonymization":
            continue
        html_parts.append(_json_details(f"质证 {_esc(mid)}", v))
    return "".join(html_parts)


_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  margin: 0; background: #f8fafc; color: #1e293b; }
.wrap { max-width: 960px; margin: 0 auto; padding: 32px 20px 64px; }
header.hero { background: linear-gradient(135deg, #0f172a, #1e3a5f);
  color: #fff; border-radius: 16px; padding: 28px 32px; margin-bottom: 24px; }
header.hero h1 { margin: 0 0 8px; font-size: 22px; word-break: break-all; }
header.hero .sub { opacity: .75; font-size: 13px; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px;
  font-size: 12px; font-weight: 600; }
.suspect { display: inline-block; margin: 4px 8px 0 0; padding: 4px 12px;
  border-radius: 8px; background: #fee2e2; color: #b91c1c; font-weight: 600; }
.clean { display: inline-block; margin-top: 4px; padding: 4px 12px;
  border-radius: 8px; background: #dcfce7; color: #15803d; font-weight: 600; }
.summary { border-left: 4px solid; background: #fff;
  border-radius: 8px; padding: 16px 20px; margin: 20px 0;
  box-shadow: 0 1px 3px rgba(0,0,0,.06); }
.summary .conf { font-size: 12px; color: #64748b; }
.grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(280px,1fr));
  gap: 14px; margin: 20px 0; }
.card { background: #fff; border-radius: 12px; padding: 16px 18px;
  box-shadow: 0 1px 3px rgba(0,0,0,.06); }
.card-head { display: flex; justify-content: space-between; align-items: center;
  gap: 8px; }
.card h3 { margin: 0; font-size: 15px; }
.card p { margin: 10px 0 0; font-size: 13px; line-height: 1.7; color: #475569; }
section { margin-top: 28px; }
section > h2 { font-size: 17px; border-bottom: 2px solid #e2e8f0;
  padding-bottom: 8px; }
table.kv { width: 100%; border-collapse: collapse; background: #fff;
  border-radius: 12px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,.06); }
table.kv th, table.kv td { text-align: left; padding: 8px 14px;
  border-bottom: 1px solid #f1f5f9; font-size: 13px; }
table.kv th { width: 160px; color: #64748b; font-weight: 600; }
.flag { color: #b91c1c; font-weight: 600; }
details { background: #fff; border-radius: 10px; margin: 8px 0;
  padding: 10px 16px; box-shadow: 0 1px 2px rgba(0,0,0,.05); }
summary { cursor: pointer; font-weight: 600; font-size: 14px; }
pre { white-space: pre-wrap; word-break: break-word; font-size: 12px;
  color: #475569; line-height: 1.6; }
.muted { color: #94a3b8; }
ol { padding-left: 20px; } li { margin: 6px 0; line-height: 1.7; font-size: 14px; }
footer { margin-top: 40px; font-size: 12px; color: #94a3b8; text-align: center; }
"""


def render_report_html(audit: dict, evidence: Optional[dict] = None) -> str:
    s3 = audit.get("stage3") or {}
    dims = s3.get("dimensions") or {}
    worst = _worst_grade(dims)
    _, worst_fg, _ = GRADE_META.get(worst, ("", "#6b7280", ""))

    anon = (audit.get("stage2") or {}).get("_anonymization") or {}
    anon_note = "、".join(f"{_esc(k)}={_esc(v)}" for k, v in anon.items())

    conf = _esc(s3.get("confidence", "?"))
    created = _esc(audit.get("created_at", ""))
    target = _esc(audit.get("target", ""))

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI 委员会审查报告 — {target}</title>
<style>{_CSS}</style></head>
<body><div class="wrap">

<header class="hero">
  <h1>🔍 AI 委员会审查报告</h1>
  <div class="sub">审查目标：{target}</div>
  <div class="sub">生成时间：{created} ｜ 置信度：{conf}</div>
  <div>{_suspect_badges(s3)}</div>
</header>

<div class="summary" style="border-left-color:{worst_fg}">
  <strong>小白总结</strong> <span class="conf">（置信度 {conf}）</span>
  <p>{_esc(s3.get("plain_summary", "（无总结）"))}</p>
</div>

{_member_errors_html(audit.get("member_errors") or {})}

<section><h2>六维评级</h2>
<div class="grid">{_dim_cards(dims)}</div></section>

<section><h2>💬 委员会分歧披露</h2>{_disagreements_html(s3.get("disagreements") or [])}</section>

<section><h2>🛠️ 工具取证硬指标（阶段0，无 AI 参与）</h2>
{_evidence_summary(evidence)}</section>

<section><h2>📊 Token 用量</h2>
{_usage_html(audit.get("usage") or {})}</section>

<section><h2>阶段1 · 独立评审原文</h2>
<p class="muted">各位评审互不可见、独立结论。</p>{_stage1_html(audit.get("stage1"))}</section>

<section><h2>阶段2 · 匿名质证</h2>
<p class="muted">匿名映射：{anon_note or "无"}</p>{_stage2_html(audit.get("stage2"))}</section>

<footer>由 ai-council 多 AI 委员会生成 ｜ 工具取证 + 交叉质证 + 主席裁决</footer>
</div></body></html>"""
