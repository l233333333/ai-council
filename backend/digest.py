"""代码摘要生成：给委员会看的"目标速览"。

控制体量：文件树 + 主要代码文件的开头片段，总量约 4000 字符，
避免把无关内容塞进模型上下文（也省钱）。
"""
from __future__ import annotations

from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build",
             "__pycache__", ".next", ".nuxt", "target", ".idea"}
CODE_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java",
             ".c", ".cpp", ".h", ".cs", ".rb", ".php", ".vue", ".sql",
             ".yaml", ".yml", ".toml", ".json", ".sh", ".md"}


def build_code_digest(target: Path, *, max_files: int = 200,
                      excerpt_files: int = 6, excerpt_lines: int = 25,
                      budget: int = 4000) -> str:
    """生成代码摘要：目录树概览 + 最大几个代码文件的头部片段。"""
    files: list[tuple[Path, int]] = []
    for p in sorted(target.rglob("*")):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file():
            files.append((p, p.stat().st_size))

    lines = [f"文件总数：{len(files)}", "目录树（前 {} 条）：".format(max_files)]
    for p, size in files[:max_files]:
        lines.append(f"  {p.relative_to(target)}  ({size}B)")

    code_files = [p for p, s in files
                  if p.suffix.lower() in CODE_EXTS and s > 0]
    code_files.sort(key=lambda p: p.stat().st_size, reverse=True)

    used = sum(len(l) for l in lines)
    for p in code_files[:excerpt_files]:
        header = f"\n--- {p.relative_to(target)} (前{excerpt_lines}行) ---"
        try:
            excerpt = "\n".join(
                p.read_text(encoding="utf-8", errors="replace").splitlines()
                [:excerpt_lines])
        except OSError:
            continue
        block = header + "\n" + excerpt
        if used + len(block) > budget:
            break
        lines.append(block)
        used += len(block)
    return "\n".join(lines)
