"""命令行入口：带实时进度条的证据包构建。

用法：
    uv run python -m backend.evidence.cli <GitHub仓库URL | 本地目录>
示例：
    uv run python -m backend.evidence.cli https://github.com/karpathy/nanoGPT
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from .adapters import REGISTRY
from .models import Severity, ToolStatus
from .pack import build_evidence_pack, load_config

console = Console()
SEVERITY_STYLE = {
    Severity.INFO: "green",
    Severity.WARNING: "yellow",
    Severity.CRITICAL: "bold red",
}


async def _run(target: str) -> int:
    project_root = Path(__file__).resolve().parents[2]
    load_dotenv(project_root / ".env")
    config = load_config(project_root)

    tool_names = list(REGISTRY) + ["repo_signals", "git"]
    with Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.fields[tool]}"),
        BarColumn(bar_width=24),
        TextColumn("{task.fields[msg]}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    ) as progress:
        tasks = {
            name: progress.add_task("", tool=name, msg="等待", total=None)
            for name in tool_names
        }

        def on_progress(tool: str, msg: str) -> None:
            if tool in tasks:
                progress.update(tasks[tool], msg=msg[:60])

        pack = await build_evidence_pack(
            target,
            project_root=project_root,
            config=config,
            github_token=os.getenv("GITHUB_TOKEN"),
            progress=on_progress,
        )
        for name in tool_names:
            progress.update(tasks[name], completed=1, total=1)

    # ---- 结果表 ----
    table = Table(title="证据包 Evidence Pack", show_lines=False)
    table.add_column("工具", style="cyan")
    table.add_column("状态")
    table.add_column("结论摘要", overflow="fold")
    table.add_column("级别")
    for item in pack.items:
        sev = SEVERITY_STYLE[item.severity]
        status = {"done": "✅", "failed": "❌", "skipped": "⏭"}.get(item.status, "…")
        table.add_row(
            item.tool, status, item.summary or item.error or "",
            f"[{sev}]{item.severity}[/{sev}]",
        )
    console.print(table)
    console.print(f"\n[bold]证据包已存档：[/]{pack.report_path}")
    return 0


def main() -> None:
    if len(sys.argv) < 2:
        console.print("[red]用法：python -m backend.evidence.cli <目标>")
        raise SystemExit(2)
    raise SystemExit(asyncio.run(_run(sys.argv[1])))


if __name__ == "__main__":
    main()
