"""AI Council 命令行入口：端到端委员会审查。

用法：
    uv run python -m backend.cli audit <GitHub仓库URL | 本地目录>
示例：
    uv run python -m backend.cli audit backend
    uv run python -m backend.cli audit https://github.com/karpathy/nanoGPT

流程：阶段0 工具取证 → 代码摘要 → 阶段1 独立审查 → 阶段2 匿名质证 → 阶段3 主席裁决
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from .council_audit import Member, resolve_council, run_council_audit
from .digest import build_code_digest
from .evidence import build_evidence_pack, load_config
from .providers import PROVIDERS

console = Console()
GRADE_STYLE = {"green": "green", "yellow": "yellow", "red": "bold red"}


def _load_members(config: dict, profile: str | None = None) -> tuple[list[Member], Member | None]:
    """从 council.yaml 按档位读取委员会成员，只保留已配 key 的厂商。"""
    council = resolve_council(config, profile)
    members: list[Member] = []
    for m in council.get("members") or []:
        spec = PROVIDERS.get(m["provider"]) or {}
        if os.getenv(spec.get("key_env", "")):
            members.append(Member(id=m["id"], provider=m["provider"],
                                  model=m["model"], roles=m.get("roles") or []))
        else:
            console.print(f"[yellow]跳过 {m['id']}（未配置 {spec.get('key_env')}）")
    chairman_id = council.get("chairman")
    chairman = next((m for m in members if m.id == chairman_id),
                    members[0] if members else None)
    return members, chairman


async def _audit(target: str, profile: str | None = None) -> int:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    config = load_config(project_root)
    reports_dir = project_root / "data" / "reports"

    members, chairman = _load_members(config, profile)
    if not members:
        console.print("[red]没有任何可用的委员会成员（请在 .env 配置至少一家的 key）")
        return 2
    active = profile or config.get("default_profile") or "legacy"
    console.print(f"[bold]委员会（{active} 档）：[/]{', '.join(f'{m.id}({m.model})' for m in members)}"
                  f"（主席：{chairman.id}）\n")

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.fields[stage]}"),
        BarColumn(bar_width=24),
        TextColumn("{task.fields[msg]}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    ) as progress:
        t_ev = progress.add_task("", stage="阶段0 工具取证", msg="启动", total=None)
        t_council = progress.add_task("", stage="阶段1-3 委员会", msg="等待", total=None)

        def ev_progress(tool: str, msg: str) -> None:
            progress.update(t_ev, msg=f"{tool}: {msg[:50]}")

        def council_progress(stage: str, msg: str) -> None:
            progress.update(t_council, msg=msg[:60])

        pack = await build_evidence_pack(
            target, project_root=project_root, config=config,
            github_token=os.getenv("GITHUB_TOKEN"), progress=ev_progress,
        )
        progress.update(t_ev, completed=1, total=1, msg="完成")

        resolved = Path(pack.signals["resolved_path"])
        digest = build_code_digest(resolved)
        progress.update(t_council, msg="独立审查中…")

        result = await run_council_audit(
            target, pack.model_dump_json(), digest,
            members, chairman,
            evidence_path=pack.report_path,
            reports_dir=reports_dir,
            progress=council_progress,
        )
        progress.update(t_council, completed=1, total=1, msg="完成")

    s3 = result.stage3
    _print_report_table(s3)
    _print_usage(result)
    await _print_balances(members)
    _print_flags_and_summary(result, s3)
    _write_html_report(result, pack)

    console.print(f"\n[bold]完整留档：[/]{result.transcript_path}")
    return 0


def _print_report_table(s3: dict) -> None:
    """六维度评级表。"""
    table = Table(title="委员会审计报告", show_lines=True)
    table.add_column("维度", style="cyan")
    table.add_column("评级")
    table.add_column("依据", overflow="fold")
    for dim, v in (s3.get("dimensions") or {}).items():
        grade = (v.get("grade") or "?").lower()
        style = GRADE_STYLE.get(grade, "white")
        table.add_row(dim, f"[{style}]{grade}[/{style}]", v.get("reason", ""))
    console.print(table)


def _print_usage(result) -> None:
    """按委员的 token 用量表。"""
    if not result.usage:
        return
    ut = Table(title="Token 用量（按委员）", show_lines=False)
    ut.add_column("委员", style="cyan")
    ut.add_column("调用", justify="right")
    ut.add_column("输入", justify="right")
    ut.add_column("输出", justify="right")
    ut.add_column("合计", justify="right")
    total_all = 0
    for mid, u in result.usage.items():
        total_all += u.get("total_tokens", 0)
        ut.add_row(mid, str(u.get("calls", 0)),
                   f"{u.get('prompt_tokens', 0):,}",
                   f"{u.get('completion_tokens', 0):,}",
                   f"{u.get('total_tokens', 0):,}")
    ut.add_row("[bold]合计[/]", "", "", "", f"[bold]{total_all:,}[/]")
    console.print(ut)


async def _print_balances(members) -> None:
    """三家厂商账户余额表。"""
    from .providers import balance as query_balance

    balances = await asyncio.gather(
        *(query_balance(m.provider) for m in members))
    bt = Table(title="账户余额", show_lines=False)
    bt.add_column("厂商", style="cyan")
    bt.add_column("余额")
    for m, b in zip(members, balances):
        bt.add_row(f"{m.id}（{m.provider}）",
                   b if b is not None else "不支持查询（请去控制台）")
    console.print(bt)


def _print_flags_and_summary(result, s3: dict) -> None:
    """关键结论红旗 + 小白总结。"""
    flags = []
    if s3.get("is_handwritten_suspect"):
        flags.append("⚠️ 疑似手搓代码（非源自成熟开源社区）")
    if s3.get("is_hollow_suspect"):
        flags.append("⚠️ 疑似空壳仓库")
    if result.member_errors:
        flags.append("🚫 缺席委员："
                     + "；".join(f"{k}（{v}）"
                                for k, v in result.member_errors.items()))
    if s3.get("disagreements"):
        flags.append("💬 委员会存在分歧：" + "；".join(map(str, s3["disagreements"])))
    if flags:
        console.print(Panel("\n".join(flags), title="关键结论", border_style="yellow"))

    console.print(Panel(s3.get("plain_summary", "（无总结）"),
                        title=f"小白总结（置信度：{s3.get('confidence', '?')}）",
                        border_style="green"))


def _write_html_report(result, pack) -> None:
    """把本次审计渲染成 HTML 报告页。"""
    import json as _json

    from .report_html import render_report_html

    evidence = None
    if pack.report_path and Path(pack.report_path).exists():
        evidence = _json.loads(Path(pack.report_path).read_text(encoding="utf-8"))
    if result.transcript_path:
        html_path = Path(result.transcript_path).with_suffix(".html")
        html_path.write_text(
            render_report_html(result.__dict__, evidence), encoding="utf-8")
        console.print(f"[bold]HTML 报告：[/]{html_path}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="ai-council")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_audit = sub.add_parser("audit", help="对目标做委员会审查")
    p_audit.add_argument("target", help="GitHub 仓库 URL 或本地目录")
    p_audit.add_argument("--profile", default=None,
                         help="委员会档位：daily（默认，经济档）/ delivery（旗舰档）")
    sub.add_parser("balance", help="查询各厂商账户余额")
    args = parser.parse_args()

    if args.cmd == "audit":
        raise SystemExit(asyncio.run(_audit(args.target, args.profile)))
    if args.cmd == "balance":
        raise SystemExit(asyncio.run(_balance()))


async def _balance() -> int:
    """独立余额查询：uv run python -m backend.cli balance"""
    from .providers import PROVIDERS, balance as query_balance

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    table = Table(title="各厂商账户余额", show_lines=False)
    table.add_column("厂商", style="cyan")
    table.add_column("余额")
    names = [n for n in PROVIDERS if os.getenv(PROVIDERS[n]["key_env"])]
    results = await asyncio.gather(*(query_balance(n) for n in names))
    for n, b in zip(names, results):
        table.add_row(n, b if b is not None else "不支持查询（请去控制台）")
    console.print(table)
    return 0


if __name__ == "__main__":
    main()
