"""通用外部工具执行器：并发子进程、超时控制、原始输出落盘、进度回调。

所有原始输出都写入 data/raw/ 保留，保证每条结论可溯源到具体工具输出。
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path
from typing import Callable, Optional

# (tool_name, message) -> None，由 CLI/Web 层决定怎么显示进度
ProgressFn = Callable[[str, str], None]


class ToolError(RuntimeError):
    pass


def _resolve_cmd(cmd: list[str]) -> list[str]:
    """Windows 下 CreateProcess 无法直接执行 .cmd/.bat shim（如 node/npx），
    先用 shutil.which 解析真实路径，是脚本就用 cmd /c 包一层。"""
    if os.name != "nt" or not cmd:
        return cmd
    resolved = shutil.which(cmd[0])
    if not resolved:
        return cmd
    cmd = [resolved, *cmd[1:]]
    if resolved.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", *cmd]
    return cmd


async def run_tool(
    name: str,
    cmd: list[str],
    raw_path: Path,
    *,
    timeout: int = 900,
    cwd: Optional[Path] = None,
    progress: Optional[ProgressFn] = None,
) -> tuple[Path, int, float]:
    """运行外部工具，stdout 写入 raw_path。

    返回 (raw_path, 退出码, 耗时秒)。部分工具（jscpd/osv/guarddog）
    用非零退出码表示"有发现"，是否算失败由适配器判断，这里不抛错。
    只有启动失败或超时才抛 ToolError。
    """
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    if progress:
        progress(name, "$ " + " ".join(cmd)[:120])
    cmd = _resolve_cmd(cmd)
    t0 = time.monotonic()
    try:
        with open(raw_path, "wb") as fh:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=fh,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
            )
            try:
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise ToolError(f"{name} 超时（>{timeout}s）")
    except FileNotFoundError as e:
        raise ToolError(f"{name} 找不到可执行文件：{cmd[0]}（{e}）")
    duration = time.monotonic() - t0
    if proc.returncode not in (0, 1) and progress:  # 1 通常是"有发现"
        progress(name, f"⚠ 退出码 {proc.returncode}: "
                       f"{(stderr or b'').decode(errors='replace')[:200]}")
    return raw_path, proc.returncode or 0, duration
