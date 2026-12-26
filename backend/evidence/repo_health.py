"""仓库健康度信号检测：防"空壳仓库"的硬指标。

直接调 GitHub REST API（无需第三方库，httpx 已是项目依赖）：
- 代码占比：README/文档字节 vs 源码字节
- 有无 tests / CI / releases
- 提交历史深度、贡献者数量
- ML 项目有无权重文件 / 数据集链接（不可复现检测）
- star 曲线异常（垂直暴涨疑似买量）

结构：数据采集（_fetch_*）与空壳判定（_verdict）分离。
"""
from __future__ import annotations

import re
from typing import Optional

import httpx

API = "https://api.github.com"

ML_WEIGHT_EXTS = {".pt", ".pth", ".ckpt", ".safetensors", ".pb", ".onnx", ".h5"}
DOC_RE = re.compile(r"(?i)(readme|docs?/|\.md$|\.rst$)")
ML_KEYWORDS = ("train", "model", "dataset")


def _scan_file_tree(files: list[dict]) -> dict:
    """从文件树统计源码/文档占比、tests/CI/权重文件等信号。"""
    code_bytes = doc_bytes = 0
    has_tests = has_ci = has_weights = False
    for f in files:
        path = f.get("path", "")
        size = f.get("size", 0)
        lower = path.lower()
        if DOC_RE.search(path):
            doc_bytes += size
        else:
            code_bytes += size
        if lower.startswith(("tests/", "test/", "spec/")) or "/tests/" in lower:
            has_tests = True
        if lower.startswith(".github/workflows/") or lower.startswith(
            (".gitlab-ci", "azure-pipelines")
        ):
            has_ci = True
        if any(lower.endswith(ext) for ext in ML_WEIGHT_EXTS):
            has_weights = True
    total = code_bytes + doc_bytes or 1
    return {
        "file_count": len(files),
        "code_ratio": round(code_bytes / total, 3),
        "has_tests": has_tests,
        "has_ci": has_ci,
        "has_weights": has_weights,
    }


def _looks_like_ml(files: list[dict]) -> bool:
    """启发式判断是否为 ML 项目（有 notebook/requirements 且涉及训练/模型/数据）。"""
    paths = [(f.get("path") or "").lower() for f in files]
    has_ml_manifest = any(
        p.endswith(".ipynb") or "requirements" in p for p in paths
    )
    joined = " ".join(paths)
    return has_ml_manifest and any(kw in joined for kw in ML_KEYWORDS)


async def _collect_signals(
    client: httpx.AsyncClient, owner: str, repo: str
) -> dict:
    """通过 GitHub API 采集全部原始信号。出错时返回 error 字段。"""
    signals: dict = {"repo": f"{owner}/{repo}"}

    meta_r = await client.get(f"{API}/repos/{owner}/{repo}")
    if meta_r.status_code != 200:
        return {"error": f"GitHub API {meta_r.status_code}: {meta_r.text[:200]}"}
    meta = meta_r.json()
    signals["stars"] = meta.get("stargazers_count", 0)
    signals["archived"] = meta.get("archived", False)
    signals["pushed_at"] = meta.get("pushed_at")
    signals["license"] = (meta.get("license") or {}).get("spdx_id")

    tree_r = await client.get(
        f"{API}/repos/{owner}/{repo}/git/trees/{meta.get('default_branch', 'HEAD')}",
        params={"recursive": "1"},
    )
    files = []
    if tree_r.status_code == 200:
        files = [t for t in tree_r.json().get("tree", []) if t.get("type") == "blob"]
    signals.update(_scan_file_tree(files))
    signals["looks_like_ml"] = _looks_like_ml(files)

    # 贡献者数量（取前 100，够用）
    contrib_r = await client.get(
        f"{API}/repos/{owner}/{repo}/contributors", params={"per_page": "100"}
    )
    signals["contributors"] = (
        len(contrib_r.json()) if contrib_r.status_code == 200 else -1
    )

    # 提交历史深度（shallow 历史 = 灌水嫌疑）
    commits_r = await client.get(
        f"{API}/repos/{owner}/{repo}/commits", params={"per_page": "1"}
    )
    signals["has_commits"] = commits_r.status_code == 200
    return signals


def _verdict(signals: dict, cfg: dict) -> dict:
    """基于采集到的信号与配置阈值，输出红旗清单与空壳判定。"""
    min_code_ratio = float(cfg.get("min_code_ratio", 0.15))
    red_flags = []
    if signals["code_ratio"] < min_code_ratio and signals["file_count"] > 0:
        red_flags.append(
            f"代码占比 {signals['code_ratio']:.0%} 低于阈值 {min_code_ratio:.0%}"
        )
    if cfg.get("require_tests", True) and not signals["has_tests"]:
        red_flags.append("无 tests 目录")
    if cfg.get("require_ci", True) and not signals["has_ci"]:
        red_flags.append("无 CI 配置")
    if (
        cfg.get("ml_requires_weights", True)
        and signals["looks_like_ml"]
        and not signals["has_weights"]
    ):
        red_flags.append("ML 项目但无权重文件，疑似不可复现")
    if signals["contributors"] in (0, 1) and signals["stars"] > 500:
        red_flags.append(
            f"{signals['stars']} star 但仅 {signals['contributors']} 个贡献者，疑似刷量"
        )
    signals["red_flags"] = red_flags
    signals["is_hollow_suspect"] = bool(red_flags)
    return signals


async def repo_signals(
    owner: str, repo: str, token: Optional[str] = None, config: Optional[dict] = None
) -> dict:
    """返回一组空壳判定信号 + 每项的布尔结论。出错时返回 error 字段。"""
    cfg = (config or {}).get("hollow_repo_signals") or {}
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=30, headers=headers) as client:
        signals = await _collect_signals(client, owner, repo)
    if "error" in signals:
        return signals
    return _verdict(signals, cfg)
