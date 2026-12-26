"""证据包编排器：并行调度所有工具 + 仓库信号，汇总成 EvidencePack。

流程：
1. 解析目标（git URL → 浅克隆到缓存目录；本地目录；代码片段 → 临时文件）
2. 按 council.yaml 配置并行跑工具（asyncio，带并发上限）
3. 若是 git 仓库，同时跑 repo_signals 空壳检测
4. 聚合 signals，存盘到 data/reports/
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Optional

import yaml

from .adapters import REGISTRY, ToolContext
from .models import EvidenceItem, EvidencePack, Severity, ToolStatus
from .repo_health import API, repo_signals
from .runner import ProgressFn, run_tool

GIT_URL_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([^/]+)/([^/#?]+)")


def load_config(project_root: Path) -> dict:
    cfg_path = project_root / "council.yaml"
    if cfg_path.exists():
        return yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return {}


def _all_tools(config: dict) -> list[str]:
    """从配置的六大维度里收集去重后的工具列表。"""
    tools: list[str] = []
    for dim in (config.get("dimensions") or {}).values():
        for t in dim.get("tools") or []:
            if t in REGISTRY and t not in tools:
                tools.append(t)
    return tools


async def _git_commit_hash(repo_dir: Path) -> Optional[str]:
    if not (repo_dir / ".git").exists():
        return None  # 防止向上误匹配到外层仓库（tarball 解包无 .git）
    raw = repo_dir / ".git_head"
    try:
        _, code, _ = await run_tool(
            "git", ["git", "-C", str(repo_dir), "rev-parse", "HEAD"], raw, timeout=30
        )
        if code == 0:
            return raw.read_text().strip() or None
    except Exception:  # noqa: BLE001
        pass
    finally:
        raw.unlink(missing_ok=True)
    return None


async def _github_head_sha(owner: str, repo: str) -> Optional[str]:
    """通过 GitHub API 拿默认分支 HEAD 的 commit sha（api.github.com 通常可达）。"""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(f"{API}/repos/{owner}/{repo}/commits/HEAD")
            if r.status_code == 200:
                return r.json().get("sha")
    except Exception:  # noqa: BLE001
        pass
    return None


async def _download_tarball(
    urls: list[str], tar_path: Path, progress: Optional[ProgressFn]
) -> None:
    """按顺序尝试多个下载源，每个源重试 3 次（指数退避）。全部失败抛 ToolError。"""
    import asyncio

    import httpx

    last_err: Optional[Exception] = None
    for url in urls:
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(300, connect=30),
                    follow_redirects=True,
                ) as client:
                    async with client.stream("GET", url) as r:
                        if r.status_code != 200:
                            raise ToolError(f"tarball 下载失败 HTTP {r.status_code}")
                        with open(tar_path, "wb") as fh:
                            async for chunk in r.aiter_bytes(1 << 16):
                                fh.write(chunk)
                return  # 下载成功
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                tar_path.unlink(missing_ok=True)  # 删掉不完整的残档
                if progress:
                    progress(
                        "git",
                        f"下载失败（{type(exc).__name__}），第 {attempt + 1}/3 次重试…",
                    )
                await asyncio.sleep(2 ** attempt)
    raise ToolError(f"tarball 下载失败（已重试）：{last_err}")


def _extract_tarball(tar_path: Path, workdir: Path) -> None:
    """解压 tarball 并把顶层 owner-repo-sha/ 目录的内容上移一层。"""
    import tarfile

    workdir.mkdir(parents=True, exist_ok=True)
    # nosemgrep: tarfile-extractall 误报豁免——filter="data"（PEP 706）
    # 已阻止绝对路径、.. 逃逸与恶意软/硬链接。
    with tarfile.open(tar_path) as tf:  # nosemgrep
        tf.extractall(workdir, filter="data")
    children = list(workdir.iterdir())
    if len(children) == 1 and children[0].is_dir():
        inner = children[0]
        for p in inner.iterdir():
            p.rename(workdir / p.name)
        inner.rmdir()
    tar_path.unlink(missing_ok=True)


async def _fetch_repo(
    owner: str, repo: str, workdir: Path, raw_dir: Path, progress: Optional[ProgressFn]
) -> Optional[str]:
    """获取仓库内容：优先 git clone；网络拦截时回退 codeload tarball。

    返回 commit hash（tarball 方式通过 API 获取）。失败抛 ToolError。
    """
    if workdir.exists() and any(workdir.iterdir()):
        return await _git_commit_hash(workdir)

    # 方案 A：git clone（有 .git，后续可做增量）
    _, code, _ = await run_tool(
        "git",
        ["git", "clone", "--depth", "50",
         f"https://github.com/{owner}/{repo}", str(workdir)],
        raw_dir / "git-clone.log",
        timeout=300,
        progress=progress,
    )
    if code == 0 and (workdir / ".git").exists():
        return await _git_commit_hash(workdir)

    # 方案 B：codeload tarball（api.github.com 可达但 git 协议被重置的网络）
    if progress:
        progress("git", "clone 失败，改用 tarball 下载…")
    tar_path = raw_dir / f"{owner}--{repo}.tar.gz"
    # codeload 偶发连接重置：重试 + 双源降级（api.github.com 通常可达）
    urls = [
        f"https://codeload.github.com/{owner}/{repo}/tar.gz/HEAD",
        f"{API}/repos/{owner}/{repo}/tarball",
    ]
    await _download_tarball(urls, tar_path, progress)
    _extract_tarball(tar_path, workdir)
    return await _github_head_sha(owner, repo)


async def build_evidence_pack(
    target: str,
    *,
    project_root: Path,
    config: Optional[dict] = None,
    github_token: Optional[str] = None,
    progress: Optional[ProgressFn] = None,
    max_concurrency: int = 4,
) -> EvidencePack:
    """构建证据包。target 支持 GitHub URL / 本地路径。"""
    config = config or load_config(project_root)
    raw_dir = project_root / "data" / "raw"
    reports_dir = project_root / "data" / "reports"
    cache_dir = project_root / (config.get("cache") or {}).get("dir", "data/cache")
    reports_dir.mkdir(parents=True, exist_ok=True)

    m = GIT_URL_RE.search(target)
    pack = EvidencePack(target=target)
    repo_url: Optional[str] = None

    # ---- 1. 目标落成本地目录 ----
    if m:
        owner, repo = m.group(1), m.group(2).removesuffix(".git")
        repo_url = f"https://github.com/{owner}/{repo}"
        pack.target_kind = "git_repo"
        workdir = Path(cache_dir) / f"{owner}--{repo}"
        if progress:
            progress("git", f"获取 {repo_url} …")
        pack.commit_hash = await _fetch_repo(owner, repo, workdir,
                                             raw_dir, progress)
        target_path = workdir
    else:
        target_path = Path(target)
        if not target_path.exists():
            raise FileNotFoundError(f"目标不存在：{target}")
        pack.commit_hash = await _git_commit_hash(target_path)

    pack.signals["resolved_path"] = str(target_path)
    if pack.target_kind != "git_repo":
        # 防止评委把「子目录未检出」误当「项目级缺失」（真实教训：
        # 审 backend 子目录时被判「无 LICENSE / 无测试 CI」，其实都在项目根）
        pack.signals["scope_note"] = (
            "本次扫描仅覆盖该目录本身；若它是更大项目的子目录，"
            "LICENSE、依赖清单、测试、CI 等项目级文件可能位于上级目录，"
            "「本目录未检出」不能直接等同于「项目缺失」。")

    # ---- 2. 并行跑工具 ----
    ctx = ToolContext(
        target=target_path,
        raw_dir=raw_dir,
        project_root=project_root,
        config=config,
        repo_url=repo_url,
        progress=progress,
    )
    sem = asyncio.Semaphore(max_concurrency)
    tool_names = _all_tools(config)

    async def run_one(name: str) -> EvidenceItem:
        async with sem:
            if progress:
                progress(name, "开始扫描…")
            item = await REGISTRY[name](ctx)
            if progress:
                progress(name, f"完成：{item.summary or item.status}")
            return item

    tasks = [run_one(name) for name in tool_names]

    # ---- 3. git 仓库额外跑空壳信号 ----
    if m:
        async def signals_task() -> EvidenceItem:
            sig = await repo_signals(m.group(1), m.group(2).removesuffix(".git"),
                                     token=github_token, config=config)
            item = EvidenceItem(tool="repo_signals", dimensions=["repo_health"])
            if "error" in sig:
                item.status, item.error, item.severity = (
                    ToolStatus.FAILED, sig["error"], Severity.WARNING)
            else:
                flags = sig.get("red_flags", [])
                item.status = ToolStatus.DONE
                item.findings = len(flags)
                item.summary = ("；".join(flags) if flags
                                else f"仓库健康（代码占比 {sig.get('code_ratio', 0):.0%}）")
                item.severity = (Severity.CRITICAL if sig.get("is_hollow_suspect")
                                 else Severity.INFO)
                pack.signals["repo_health"] = sig
            return item
        tasks.append(signals_task())

    pack.items = list(await asyncio.gather(*tasks))

    # ---- 4. 汇总存盘 ----
    failed = [i.tool for i in pack.items if i.status == ToolStatus.FAILED]
    critical = [i.tool for i in pack.items if i.severity == Severity.CRITICAL]
    pack.signals["summary"] = {
        "tools_run": len(pack.items),
        "failed": failed,
        "critical": critical,
    }
    stamp = pack.created_at.strftime("%Y%m%d-%H%M%S")
    # 仅用于生成报告文件名（非安全用途），但仍用 sha256 避免误报
    name = hashlib.sha256(target.encode()).hexdigest()[:8]
    report_path = reports_dir / f"evidence-{stamp}-{name}.json"
    report_path.write_text(pack.model_dump_json(indent=2), encoding="utf-8")
    pack.report_path = str(report_path)
    return pack
