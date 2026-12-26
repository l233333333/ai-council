"""数据模型：证据包与单条证据。

证据包（EvidencePack）是阶段 0 的产物：所有工具扫描出的硬证据，
之后会连同代码一起喂给委员会各家模型做独立审查。
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class ToolStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class Severity(str, Enum):
    INFO = "info"        # 正常
    WARNING = "warning"  # 有发现，需要人工看一眼
    CRITICAL = "critical"  # 高危（空壳仓库、恶意包、已知漏洞等）


class EvidenceItem(BaseModel):
    """单个工具跑出的一份证据。"""

    tool: str
    dimensions: list[str] = Field(default_factory=list)
    status: ToolStatus = ToolStatus.PENDING
    summary: str = ""
    findings: int = 0
    severity: Severity = Severity.INFO
    raw_path: Optional[str] = None   # 原始输出文件（JSON/文本），可溯源
    duration_s: float = 0.0
    error: Optional[str] = None


class EvidencePack(BaseModel):
    """一次审查的完整证据包。"""

    target: str                                # 仓库 URL / 本地路径 / 片段标识
    target_kind: str = "local_dir"             # git_repo | local_dir | snippet
    commit_hash: Optional[str] = None          # 缓存键：同一 commit 不重扫
    created_at: datetime = Field(default_factory=datetime.now)
    items: list[EvidenceItem] = Field(default_factory=list)
    signals: dict = Field(default_factory=dict)  # 聚合信号（空壳判定等）
    report_path: Optional[str] = None
