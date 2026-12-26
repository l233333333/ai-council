"""工具适配器：每个适配器调用一个成熟开源工具，把结果归纳成 EvidenceItem。

设计原则：工具是社区里验证过的（ScanCode/OSV/Semgrep/Scorecard 等），
这里只写最薄的调用与解析胶水，不重复实现任何扫描逻辑。
"""
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional

from .models import EvidenceItem, Severity, ToolStatus
from .runner import ProgressFn, ToolError, run_tool


@dataclass
class ToolContext:
    """一次扫描的上下文：目标、目录、配置。"""

    target: Path                    # 待扫描的本地目录
    raw_dir: Path                   # 原始输出目录
    project_root: Path              # 项目根（定位 tools/ 与 tools-node/）
    config: dict = field(default_factory=dict)
    repo_url: Optional[str] = None  # 若是 git 仓库，保留 URL（Scorecard 用）
    progress: Optional[ProgressFn] = None

    def tool_cmd(self, name: str) -> list[str]:
        spec = (self.config.get("tools") or {}).get(name) or {}
        cmd = [spec.get("cmd", name)]
        cmd += spec.get("args") or []
        out = [
            str(self.project_root / c)
            if c.startswith(("tools/", "tools-node/")) else c
            for c in cmd
        ]
        # 宿主环境（如 Trae 拉起的 MCP 进程）PATH 可能不含项目 venv，
        # 优先锁定 .venv/Scripts 下的可执行文件，避免"找不到工具"
        first = Path(out[0])
        if not first.is_absolute():
            venv_exe = self.project_root / ".venv" / "Scripts" / f"{out[0]}.exe"
            if venv_exe.exists():
                out[0] = str(venv_exe)
        return out


Adapter = Callable[[ToolContext], Coroutine[Any, Any, EvidenceItem]]

# 扫描排除目录：虚拟环境、git 元数据、node_modules、以及 data/ 下
# 缓存的第三方仓库副本——它们不属于「待审代码」。
# 真实教训：scancode 扫进 data/cache 的克隆副本，单工具超时 900s、
# 整场审计拖到 15 分钟，还往证据包里注入了大量缓存代码的噪音。
EXCLUDE_DIRS = (".venv", ".git", "node_modules", "tools-node", "data")


def _semgrep_excludes() -> list[str]:
    """Semgrep 的 --exclude 参数（匹配路径中的目录名）。"""
    args: list[str] = []
    for d in EXCLUDE_DIRS:
        args += ["--exclude", d]
    return args


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8", errors="replace"))


# ---------------------------------------------------------------- 各工具适配器

# 大体积二进制（扫描器 exe、dll 等）：license 扫描它们既慢又没有意义
# （检出的全是编译内嵌的第三方模块声明，与待审代码无关）。
# 真实教训：tools/ 下两个共 150MB 的扫描器 exe 让 scancode 跑了 8 分钟。
_SKIP_BINARY_SUFFIX = {".exe", ".dll", ".so", ".dylib", ".bin"}
_SKIP_BINARY_SIZE = 10 * 1024 * 1024  # 10MB


def _is_skippable_binary(p: Path) -> bool:
    try:
        return (p.suffix.lower() in _SKIP_BINARY_SUFFIX
                or p.stat().st_size > _SKIP_BINARY_SIZE)
    except OSError:
        return False


def _stage_for_scancode(ctx: ToolContext):
    """scancode v33 的 --ignore 在 Windows 上整体失效（带通配符崩溃、
    裸目录名不匹配），多输入模式同样有资源树 bug。因此改为：目标里若
    有排除目录或 .env，就把「干净部分」拷进临时镜像目录再扫描。
    返回 (待扫目录, 临时目录句柄或 None)。
    """
    entries = [p for p in ctx.target.iterdir()
               if p.name not in EXCLUDE_DIRS and p.name != ".env"
               and not (p.is_file() and _is_skippable_binary(p))]
    if len(entries) == len(list(ctx.target.iterdir())):
        return ctx.target, None  # 没有需要排除的内容，直接扫原目录
    tmp = tempfile.TemporaryDirectory(prefix="scancode-stage-")
    stage = Path(tmp.name)
    for p in entries:
        dest = stage / p.name
        if p.is_dir():
            shutil.copytree(
                p, dest,
                ignore=lambda d, names: [
                    n for n in names
                    if n in EXCLUDE_DIRS
                    or (Path(d, n).is_file()
                        and _is_skippable_binary(Path(d, n)))
                ])
        else:
            shutil.copy2(p, dest)
    return stage, tmp


async def scancode(ctx: ToolContext) -> EvidenceItem:
    """ScanCode：license / 版权 / 包清点和来源片段。"""
    item = EvidenceItem(tool="scancode", dimensions=["provenance", "risk"])
    raw = ctx.raw_dir / "scancode.json"
    scan_dir, tmp = _stage_for_scancode(ctx)
    cmd = (ctx.tool_cmd("scancode")
           + ["-clp", "--json-pp", str(raw.absolute()),
              "--processes", "4", str(scan_dir)])
    try:
        _, code, dur = await run_tool("scancode", cmd, raw, progress=ctx.progress)
        data = _read_json(raw)
        summary = data.get("summary", {}) or {}
        detections = data.get("license_detections") or []
        license_count = len(detections)
        pkg_count = len(data.get("package_data") or [])
        # v33 新版输出格式里 declared_license_expression 常为空，
        # 退而求其次：取检出次数最多的 license 表达式
        main_license = summary.get("declared_license_expression")
        if not main_license and detections:
            from collections import Counter
            main_license = Counter(
                d.get("license_expression") for d in detections
            ).most_common(1)[0][0]
        item.status = ToolStatus.DONE
        item.findings = license_count
        item.summary = (f"检出 {license_count} 个 license、{pkg_count} 个包声明；"
                        f"主要 license：{main_license or '未知'}")
        item.duration_s = dur
    except (ToolError, Exception) as e:  # noqa: BLE001
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    finally:
        if tmp is not None:
            tmp.cleanup()
    return item


async def osv_scanner(ctx: ToolContext) -> EvidenceItem:
    """OSV-Scanner：比对依赖与 OSV 漏洞库（已知 CVE）。"""
    item = EvidenceItem(tool="osv_scanner", dimensions=["security"])
    raw = ctx.raw_dir / "osv.json"
    cmd = ctx.tool_cmd("osv_scanner") + [
        "scan", "source", "-r", "--format", "json", str(ctx.target),
    ]
    try:
        _, code, dur = await run_tool("osv_scanner", cmd, raw, progress=ctx.progress)
        vulns = 0
        try:
            data = _read_json(raw)
            for res in data.get("results") or []:
                for pkg in res.get("packages") or []:
                    vulns += len(pkg.get("vulnerabilities") or [])
        except Exception:  # noqa: BLE001
            pass
        item.status = ToolStatus.DONE
        item.findings = vulns
        item.summary = f"依赖中共发现 {vulns} 个已知漏洞（OSV 库）"
        item.severity = Severity.CRITICAL if vulns else Severity.INFO
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


async def semgrep(ctx: ToolContext) -> EvidenceItem:
    """Semgrep：危险代码模式（注入、硬编码密钥等）。"""
    item = EvidenceItem(tool="semgrep", dimensions=["security", "quality"])
    raw = ctx.raw_dir / "semgrep.json"
    cmd = (ctx.tool_cmd("semgrep")
           + ["scan", "--config", "auto", "--json", "-o", str(raw)]
           + _semgrep_excludes()
           + [str(ctx.target)])
    try:
        _, code, dur = await run_tool("semgrep", cmd, raw, progress=ctx.progress)
        results = (_read_json(raw).get("results") or []) if raw.exists() else []
        errors = [r for r in results
                  if (r.get("extra", {}).get("severity") or "").upper() == "ERROR"]
        item.status = ToolStatus.DONE
        item.findings = len(results)
        # 逐条列出规则 ID + 位置，让评委能直接核验，而不是只看到一个数字
        detail = "；".join(
            f"[{(r.get('extra', {}).get('severity') or '?').upper()}] "
            f"{r.get('check_id', '?')} @ "
            f"{r.get('path', '?')}:{r.get('start', {}).get('line', '?')}"
            for r in results[:5]
        )
        item.summary = (f"命中 {len(results)} 条规则，其中高危 {len(errors)} 条"
                        + (f"：{detail}" if detail else ""))
        item.severity = (Severity.CRITICAL if errors
                         else Severity.WARNING if results else Severity.INFO)
        item.raw_path = str(raw) if raw.exists() else None
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


async def lizard(ctx: ToolContext) -> EvidenceItem:
    """lizard：圈复杂度 / 代码规模统计。"""
    item = EvidenceItem(tool="lizard", dimensions=["quality"])
    raw = ctx.raw_dir / "lizard.csv"
    cmd = ctx.tool_cmd("lizard") + [str(ctx.target), "--csv"]
    try:
        _, code, dur = await run_tool("lizard", cmd, raw, progress=ctx.progress)
        lines = raw.read_text(encoding="utf-8", errors="replace").splitlines()
        rows = [l.split(",") for l in lines if l and l[0].isdigit()]
        # CSV: Nloc,CCN,token,PARAM,length,location,file,function,long_name,start,end
        ccns, nlocs = [], []
        for r in rows:
            try:
                nlocs.append(int(r[0])); ccns.append(float(r[1]))
            except (ValueError, IndexError):
                continue
        avg_ccn = sum(ccns) / len(ccns) if ccns else 0.0
        hot = sum(1 for c in ccns if c > 15)
        item.status = ToolStatus.DONE
        item.findings = hot
        item.summary = (f"{len(ccns)} 个函数，平均圈复杂度 {avg_ccn:.1f}，"
                        f"超复杂函数(>15) {hot} 个，总代码行 {sum(nlocs)}")
        item.severity = Severity.WARNING if hot else Severity.INFO
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


async def jscpd(ctx: ToolContext) -> EvidenceItem:
    """jscpd：复制粘贴/重复代码率。"""
    item = EvidenceItem(tool="jscpd", dimensions=["quality", "provenance"])
    out_dir = ctx.raw_dir / "jscpd"
    raw = out_dir / "jscpd-report.json"
    tools_node = ctx.project_root / "tools-node"
    cmd = ctx.tool_cmd("jscpd") + [
        str(ctx.target.resolve()), "--reporters", "json",
        "--output", str(out_dir.resolve()),
        "--ignore", "**/node_modules/**,**/.git/**,**/dist/**,**/.venv/**",
    ]
    try:
        _, code, dur = await run_tool("jscpd", cmd, out_dir / "stdout.log",
                                      cwd=tools_node, progress=ctx.progress)
        pct = 0.0
        if raw.exists():
            stats = _read_json(raw).get("statistics", {}).get("total", {})
            pct = float(stats.get("percentage") or 0.0)
        item.status = ToolStatus.DONE
        item.findings = round(pct)
        item.summary = f"重复代码率 {pct:.1f}%（>10% 偏高，可能大量搬运）"
        item.severity = Severity.WARNING if pct > 10 else Severity.INFO
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


async def guarddog(ctx: ToolContext) -> EvidenceItem:
    """GuardDog：依赖里的恶意包（typosquatting、可疑安装脚本）。"""
    item = EvidenceItem(tool="guarddog", dimensions=["risk", "security"])
    raw = ctx.raw_dir / "guarddog.json"
    manifest_path: Optional[Path] = None
    ecosystem = None
    manifest_name = None
    for name, eco in (("requirements.txt", "pypi"), ("package.json", "npm")):
        if (ctx.target / name).exists():
            manifest_path, ecosystem, manifest_name = ctx.target / name, eco, name
            break
    if manifest_path is None and (
            (ctx.target / "uv.lock").exists()
            or (ctx.target / "pyproject.toml").exists()):
        # uv 项目没有 requirements.txt，从 lockfile 导出再核验。
        # 真实教训：委员会连续多轮把「guarddog 跳过」当作依赖治理缺口，
        # 与 OSV 检出 12 漏洞形成「矛盾证据」——补上导出后两类工具各归其位。
        export = ctx.raw_dir / "requirements-export.txt"
        try:
            # 注意：stdout 日志必须和 --output-file 分开——同一个文件句柄
            # 被 Python 和 uv 同时打开会让 uv 写文件失败（Windows 实测退出码 2）。
            _, code, _ = await run_tool(
                "uv",
                ["uv", "export", "--format", "requirements-txt",
                 "--no-hashes", "--no-dev", "--no-emit-project",
                 "--output-file", str(export.absolute())],
                ctx.raw_dir / "uv-export.log",
                cwd=ctx.target, progress=ctx.progress)
            if code == 0 and export.exists() and export.stat().st_size:
                manifest_path, ecosystem = export, "pypi"
                manifest_name = "uv.lock（导出核验）"
        except ToolError:
            pass  # 导出失败按无清单处理
    if manifest_path is None:
        item.status = ToolStatus.SKIPPED
        item.summary = "无 requirements.txt / package.json / uv.lock，跳过"
        return item
    cmd = ctx.tool_cmd("guarddog") + [
        ecosystem, "verify", str(manifest_path), "--output-format", "json",
    ]
    try:
        _, code, dur = await run_tool("guarddog", cmd, raw, progress=ctx.progress)
        text = raw.read_text(encoding="utf-8", errors="replace")
        issues = text.count('"rule"') or text.count("finding")
        item.status = ToolStatus.DONE
        item.findings = issues
        item.summary = f"按 {manifest_name} 核验依赖，发现 {issues} 条可疑项"
        item.severity = Severity.CRITICAL if issues else Severity.INFO
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


async def scorecard(ctx: ToolContext) -> EvidenceItem:
    """OpenSSF Scorecard：仓库维护/供应链健康度（需 GITHUB_TOKEN）。"""
    import os

    item = EvidenceItem(tool="scorecard", dimensions=["repo_health", "risk"])
    if not ctx.repo_url:
        item.status = ToolStatus.SKIPPED
        item.summary = "本地目录无仓库地址，跳过（Scorecard 只评 git 仓库）"
        return item
    token = os.getenv("GITHUB_AUTH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token:
        item.status = ToolStatus.SKIPPED
        item.summary = "未配置 GITHUB_TOKEN，跳过（配置后可评仓库健康度）"
        return item
    os.environ.setdefault("GITHUB_AUTH_TOKEN", token)
    raw = ctx.raw_dir / "scorecard.json"
    cmd = ctx.tool_cmd("scorecard") + ["--repo", ctx.repo_url, "--format", "json"]
    try:
        _, code, dur = await run_tool("scorecard", cmd, raw, progress=ctx.progress)
        data = _read_json(raw)
        checks = {c["name"]: c.get("score", -1) for c in data.get("checks") or []}
        low = {k: v for k, v in checks.items() if 0 <= v < 5}
        item.status = ToolStatus.DONE
        item.findings = len(low)
        item.summary = (f"总分 {data.get('score', '?')}/10；"
                        f"低分检查项：{', '.join(low) if low else '无'}")
        item.severity = Severity.WARNING if low else Severity.INFO
        item.duration_s = dur
    except ToolError as e:
        item.status, item.error, item.severity = ToolStatus.FAILED, str(e), Severity.WARNING
    return item


# ---------------------------------------------------------------- 代码来源反查

_CODE_EXTS = {".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java",
              ".c", ".h", ".cpp", ".rb", ".php", ".cs", ".kt", ".swift"}
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build",
              "__pycache__", ".tox", "target", "vendor",
              # 文档/配置目录的行是 Sphinx 配置而非"代码"，反查无意义
              "docs", "doc", "documentation", "site", "website"}
_SKIP_FILES = {"conf.py", "settings.py", "setup.py", "conftest.py"}


def _candidate_files(target: Path, max_files: int = 200) -> list[Path]:
    """枚举候选源码文件：限扩展名、排除文档/配置目录与配置文件。"""
    files = [p for p in target.rglob("*")
             if p.is_file() and p.suffix.lower() in _CODE_EXTS
             and p.name.lower() not in _SKIP_FILES
             and not any(part in _SKIP_DIRS for part in p.parts)]
    return files[:max_files]


def _line_score(s: str) -> float:
    """给一行代码的"辨识度"打分，0 表示不可用（不进入候选）。

    辨识度 = 字母量（封顶）+ 符号加分 + snake_case 长标识符加分。
    snake_case 标识符是社区代码的强指纹（如 _loads_unsafe_impl）。
    """
    import re

    if not (35 <= len(s) <= 90):
        return 0.0
    if s.startswith(("#", "//", "/*", "*", "<!--", "\"\"\"")):
        return 0.0
    # 查询要包在双引号里：含双引号的行会破坏查询
    if '"' in s:
        return 0.0
    if not re.search(r"[a-zA-Z_]", s) or not re.search(r"[=({']", s):
        return 0.0
    alpha = sum(c.isalpha() for c in s)
    symbol = sum(not c.isalnum() and not c.isspace() for c in s)
    ident_bonus = 20 * len(re.findall(r"[a-z]+_[a-z_]+", s))
    return min(alpha, 60) + symbol * 1.5 + ident_bonus


def _pick_distinctive_lines(target: Path, limit: int = 5) -> list[str]:
    """从源码里挑"有辨识度"的行，用作 GitHub 代码搜索的指纹。

    手搓/AI 生成的代码在公开仓库里搜不到相同片段；
    源自社区的代码则能搜到（哪怕被改名搬运）。
    """
    candidates: list[tuple[float, str]] = []
    for path in _candidate_files(target):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            s = line.strip()
            score = _line_score(s)
            if score > 0:
                candidates.append((score, s))
    candidates.sort(key=lambda t: -t[0])
    picked, seen_prefix = [], set()
    for _, s in candidates:
        key = s[:20]
        if key in seen_prefix:          # 避免选到同一簇相似行
            continue
        seen_prefix.add(key)
        picked.append(s)
        if len(picked) >= limit:
            break
    return picked


async def _query_snippets(
    client, snippets: list[str]
) -> list[dict]:
    """逐个反查特征片段，返回查询记录（含命中数与示例仓库）。

    代码搜索限流 10 次/分钟，查询间隔 7 秒；触发 403 即停止。
    """
    import asyncio

    queries: list[dict] = []
    for i, snip in enumerate(snippets):
        if i:
            await asyncio.sleep(7)
        r = await client.get(
            "https://api.github.com/search/code",
            params={"q": f'"{snip}"', "per_page": "3"})
        if r.status_code == 403:    # 触发限流就停
            queries.append({"snippet": snip[:60], "error": "rate_limited"})
            break
        if r.status_code != 200:
            queries.append({"snippet": snip[:60],
                            "error": f"HTTP {r.status_code}"})
            continue
        data = r.json()
        repos = sorted({
            (it.get("repository") or {}).get("full_name", "")
            for it in data.get("items") or []
        } - {""})
        queries.append({"snippet": snip[:60],
                        "total": data.get("total_count", 0),
                        "repos": repos[:3]})
    return queries


async def github_search(ctx: ToolContext) -> EvidenceItem:
    """GitHub 代码搜索：把特征代码片段反查公开仓库，验证是否源自社区。

    需要 GITHUB_TOKEN（代码搜索 API 强制鉴权，10 次/分钟，最多查 5 条）。
    """
    import os

    import httpx

    item = EvidenceItem(tool="github_search", dimensions=["provenance"])
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GITHUB_AUTH_TOKEN")
    if not token:
        item.status = ToolStatus.SKIPPED
        item.summary = "未配置 GITHUB_TOKEN，跳过代码来源反查"
        return item

    snippets = _pick_distinctive_lines(ctx.target)
    if not snippets:
        item.status = ToolStatus.SKIPPED
        item.summary = "未找到可反查的特征代码片段"
        return item

    headers = {"Accept": "application/vnd.github+json",
               "Authorization": f"Bearer {token}"}
    raw = ctx.raw_dir / "github_search.json"
    try:
        async with httpx.AsyncClient(timeout=30, headers=headers) as client:
            queries = await _query_snippets(client, snippets)
        raw.write_text(json.dumps(queries, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        item.raw_path = str(raw)
        valid = [q for q in queries if "total" in q]
        hits = sum(1 for q in valid if q["total"] > 0)
        item.status = ToolStatus.DONE
        item.findings = hits
        item.summary = (f"{hits}/{len(valid)} 个特征代码片段能在 GitHub 公开仓库"
                        f"中搜到（搜到=强烈指向社区来源，搜不到=疑似手搓）")
        item.severity = (Severity.INFO if valid and hits * 2 >= len(valid)
                         else Severity.WARNING)
    except Exception as e:  # noqa: BLE001
        item.status, item.error, item.severity = (
            ToolStatus.FAILED, str(e), Severity.WARNING)
    return item


REGISTRY: dict[str, Adapter] = {
    "scancode": scancode,
    "osv_scanner": osv_scanner,
    "semgrep": semgrep,
    "lizard": lizard,
    "jscpd": jscpd,
    "guarddog": guarddog,
    "scorecard": scorecard,
    "github_search": github_search,
}
