"""MCP 服务器：把委员会审查能力暴露给任何 MCP 客户端。

Google Antigravity / Claude Code / Codex 等 agent 可直接调用两个工具：
- evidence_scan(target)：阶段0 工具取证（无 AI 参与，纯硬证据）
- council_audit(target)：完整四阶段委员会审查

启动（stdio，供 MCP 宿主拉起）：
    uv run python -m backend.mcp_server
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastmcp import FastMCP

from .council_audit import Member, resolve_council, run_council_audit
from .digest import build_code_digest
from .evidence import build_evidence_pack, load_config
from .providers import PROVIDERS

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

mcp = FastMCP(
    "ai-council",
    instructions=(
        "多 AI 代码审查委员会。流程：自动化工具取证（ScanCode/OSV/Semgrep/"
        "lizard/jscpd/Scorecard 等）→ 多家大模型独立审查 → 匿名质证 → "
        "主席裁决。用于判断代码是否源自成熟开源社区、仓库是否为空壳、"
        "依赖与代码的安全/质量/合规风险。"
    ),
)


def _load_members(config: dict, profile: "str | None" = None) -> tuple[list[Member], "Member | None"]:
    council = resolve_council(config, profile)
    members = [
        Member(id=m["id"], provider=m["provider"], model=m["model"],
               roles=m.get("roles") or [])
        for m in council.get("members") or []
        if os.getenv((PROVIDERS.get(m["provider"]) or {}).get("key_env", ""))
    ]
    chairman_id = council.get("chairman")
    chairman = next((m for m in members if m.id == chairman_id),
                    members[0] if members else None)
    return members, chairman


@mcp.tool()
async def evidence_scan(target: str) -> dict:
    """对目标运行阶段0工具取证（纯硬证据，不调用任何 AI 模型）。

    target 支持 GitHub 仓库 URL（如 https://github.com/owner/repo，
    自动浅克隆并做仓库健康/空壳信号检测）或本地目录路径。
    返回各工具结论摘要与证据包存档路径。
    """
    config = load_config(PROJECT_ROOT)
    pack = await build_evidence_pack(
        target,
        project_root=PROJECT_ROOT,
        config=config,
        github_token=os.getenv("GITHUB_TOKEN"),
    )
    return {
        "target": pack.target,
        "target_kind": pack.target_kind,
        "commit_hash": pack.commit_hash,
        "items": [i.model_dump(exclude={"raw_path"}) for i in pack.items],
        "signals": pack.signals,
        "evidence_pack_path": pack.report_path,
    }


@mcp.tool()
async def council_audit(target: str, profile: str = "daily") -> dict:
    """对目标运行完整四阶段委员会审查（工具取证 + 多模型独立审查 +
    匿名质证 + 主席裁决）。

    profile 为委员会档位：daily（默认，全 Flash 经济档，日常自查用）
    或 delivery（全 Pro 旗舰档，仅在交付前终审时使用，成本约 daily 的 30 倍）。
    返回六个维度的评级（green/yellow/red）、是否疑似手搓代码、
    是否疑似空壳仓库、委员会分歧披露、给非专业用户的大白话总结，
    以及完整留档文件路径。
    """
    config = load_config(PROJECT_ROOT)
    members, chairman = _load_members(config, profile)
    if not members:
        return {"error": "没有可用的委员会成员：请在 .env 中至少配置一家模型的 API key"}

    pack = await build_evidence_pack(
        target,
        project_root=PROJECT_ROOT,
        config=config,
        github_token=os.getenv("GITHUB_TOKEN"),
    )
    digest = build_code_digest(Path(pack.signals["resolved_path"]))
    result = await run_council_audit(
        target,
        pack.model_dump_json(),
        digest,
        members,
        chairman,
        evidence_path=pack.report_path,
        reports_dir=PROJECT_ROOT / "data" / "reports",
    )
    return {
        "verdict": result.stage3,
        "stage1_reviews": result.stage1,
        "stage2_critiques": result.stage2,
        "evidence_pack_path": pack.report_path,
        "transcript_path": result.transcript_path,
    }


if __name__ == "__main__":
    mcp.run()  # 默认 stdio 传输，供 MCP 宿主拉起
