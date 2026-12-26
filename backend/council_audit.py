"""委员会审查编排：四阶段审计流程。

阶段 0  工具取证（evidence.build_evidence_pack，无 AI 参与，纯硬证据）
阶段 1  独立审查 —— 各家模型拿同一份证据包，独立给结论（互不可见）
阶段 2  匿名质证 —— 结论匿名化后交叉互评，防止抱团
阶段 3  主席裁决 —— Chairman 综合证据 + 各方意见，输出审计报告

全程对话记录与证据包一起存档（data/reports/），可回溯审计。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from .providers import chat

# ---------------------------------------------------------------- prompts

STAGE1_PROMPT = """你是一位独立的代码审查委员，负责维度：{roles}。

下面是一份关于审查目标的「证据包」（由自动化扫描工具产出，属于硬证据），
以及目标代码的结构摘要。请你基于证据独立判断，不得揣测其他评审者的意见。

【目标】{target}
【证据包】
{evidence}

【代码摘要】
{code_digest}

请以 JSON 输出你的审查结论（只输出 JSON，不要多余文字）：
{{
  "verdicts": {{
    "来源审查": {{"grade": "green|yellow|red", "reason": "一句话依据"}},
    "仓库健康": {{"grade": "green|yellow|red", "reason": "一句话依据"}},
    "安全漏洞": {{"grade": "green|yellow|red", "reason": "一句话依据"}},
    "代码质量": {{"grade": "green|yellow|red", "reason": "一句话依据"}},
    "选型意义": {{"grade": "green|yellow|red", "reason": "一句话依据"}},
    "综合风险": {{"grade": "green|yellow|red", "reason": "一句话依据"}}
  }},
  "is_handwritten_suspect": true或false,
  "overall": "一段话总结（100字内）"
}}
判定纪律：
- is_handwritten_suspect=true 仅当你有"代码系手搓/AI 生成"的正面证据
  （如特征片段在公开仓库完全搜不到、代码风格异常且无社区痕迹）；
- 若只是来源工具缺失/被跳过、无法验证来源，填 false，
  并在"来源审查"维度给 yellow 或 red，reason 注明"来源未验证"——
  "没证据"不等于"是手搓"。
只评价你负责的维度时给出确定判断，其余维度可基于证据给出参考意见。"""

STAGE2_PROMPT = """你是评审委员之一。下面是几位匿名评审对同一目标的审查结论（已隐去身份），
请你逐条质证：指出哪些结论与证据矛盾、哪些是过度判断、哪些遗漏了关键风险。
最后给出你对各匿名结论的采信排序。

【原始证据包】
{evidence}

【匿名评审结论】
{reviews}

以 JSON 输出：
{{
  "challenges": [{{"target": "评审A", "issue": "问题", "severity": "high|medium|low"}}],
  "ranking": ["评审X", "评审Y", ...],
  "notes": "一段话说明"
}}"""

STAGE3_PROMPT = """你是评审委员会主席。你拿到了：
1. 自动化工具的硬证据包
2. 各位委员的独立审查结论
3. 委员之间的匿名质证意见

请综合所有材料，出具最终审计报告。要求：
- 每个维度给出 green/yellow/red 评级和一句话依据
- 明确回答：这份代码是否疑似"手搓"（而非源自成熟开源社区）。
  判定纪律：仅当有正面证据（特征片段在公开仓库搜不到、无社区痕迹且风格异常）
  才判 true；若只是来源工具缺失/被跳过导致无法验证，判 false，
  并在"来源审查"维度降级注明"来源未验证"——"没证据"不等于"是手搓"
- 若是仓库审查：明确回答是否疑似"空壳仓库"
- 分歧点必须披露，不得和稀泥
- 最后给出一段不超过 150 字的「小白总结」，用大白话告诉非专业用户结论

【证据包】
{evidence}

【独立审查】
{reviews}

【质证意见】
{critiques}

以 JSON 输出：
{{
  "dimensions": {{"来源审查": {{"grade": "...", "reason": "..."}}, ...}},
  "is_handwritten_suspect": true或false,
  "is_hollow_suspect": true或false,
  "disagreements": ["..."],
  "plain_summary": "小白总结",
  "confidence": "high|medium|low"
}}"""


# ---------------------------------------------------------------- 数据结构

@dataclass
class Member:
    id: str
    provider: str
    model: str
    roles: list[str] = field(default_factory=list)


@dataclass
class AuditResult:
    """一次完整审计的全部留档。"""

    target: str
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    evidence_path: Optional[str] = None
    stage1: dict = field(default_factory=dict)   # member_id -> 结论
    stage2: dict = field(default_factory=dict)   # member_id -> 质证
    stage3: dict = field(default_factory=dict)   # 主席裁决
    usage: dict = field(default_factory=dict)    # member_id -> token 用量
    member_errors: dict = field(default_factory=dict)  # 缺席委员 -> 失败原因
    transcript_path: Optional[str] = None

    def save(self, reports_dir: Path) -> Path:
        reports_dir.mkdir(parents=True, exist_ok=True)
        name = f"audit-{datetime.now():%Y%m%d-%H%M%S}.json"
        path = reports_dir / name
        path.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        self.transcript_path = str(path)
        return path


# ---------------------------------------------------------------- 编排

ROLE_NAMES = {
    "provenance": "来源审查",
    "repo_health": "仓库健康",
    "security": "安全漏洞",
    "quality": "代码质量",
    "selection": "选型意义",
    "risk": "综合风险",
}


def resolve_council(config: dict, profile: Optional[str] = None) -> dict:
    """按档位取委员会配置。缺省用 default_profile；
    老配置（顶层 council 块、无 profiles）原样兼容。"""
    profiles = config.get("profiles") or {}
    if not profiles:
        return config.get("council") or {}
    name = profile or config.get("default_profile") or next(iter(profiles))
    council = profiles.get(name)
    if council is None:
        raise ValueError(
            f"未知档位 {name!r}，可选：{', '.join(profiles)}")
    return council


async def _ask(member: Member, prompt: str, result: "AuditResult",
               retries: int = 1) -> str:
    """调用委员模型，并把 token 用量累计进 result.usage。"""
    for attempt in range(retries + 1):
        try:
            content, usage = await chat(
                member.provider, member.model,
                [{"role": "user", "content": prompt}])
            if usage:
                acc = result.usage.setdefault(member.id, {
                    "calls": 0, "prompt_tokens": 0,
                    "completion_tokens": 0, "total_tokens": 0})
                acc["calls"] += 1
                for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    acc[k] += int(usage.get(k) or 0)
            return content
        except Exception:  # noqa: BLE001
            if attempt == retries:
                raise
            await asyncio.sleep(2 * (attempt + 1))
    return ""  # unreachable


async def _ask_json(member: Member, prompt: str, result: "AuditResult") -> dict:
    """调用委员并解析 JSON；解析失败时把原文发回去让模型自我修复一次。

    真实教训：qwen 的质证输出曾因格式不规范被静默降级为 _parse_error，
    导致该委员的质证环节形同缺席。修复重试能把大部分格式事故救回来。
    """
    raw = await _ask(member, prompt, result)
    parsed = _extract_json(raw)
    if not parsed.get("_parse_error"):
        return parsed
    repair_prompt = (
        "你上一次的输出不是合法 JSON（可能被截断或含有非法字符）。"
        "请把以下内容修复为合法 JSON，只输出修复后的 JSON，不要多余文字：\n\n"
        + raw[:3000])
    fixed = _extract_json(await _ask(member, repair_prompt, result))
    # 修复也失败才认输，保留原始输出供留档排查
    return fixed if not fixed.get("_parse_error") else parsed


def _extract_json(text: str) -> dict:
    """从模型输出里提取 JSON（容错：去除 markdown 围栏）。"""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        return {"_raw": text[:500], "_parse_error": True}
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return {"_raw": text[:500], "_parse_error": True}


async def _stage1(
    members: list[Member], target: str,
    evidence_json: str, code_digest: str,
    result: AuditResult, log,
) -> None:
    """阶段 1：各委员并行独立审查，结果与缺席记录写入 result。"""
    async def one(m: Member) -> tuple[str, dict]:
        roles = "、".join(ROLE_NAMES.get(r, r) for r in m.roles) or "全部维度"
        log("stage1", f"{m.id} 独立审查中（负责：{roles}）…")
        prompt = STAGE1_PROMPT.format(
            roles=roles, target=target,
            evidence=evidence_json[:6000], code_digest=code_digest[:4000],
        )
        verdict = await _ask_json(m, prompt, result)
        log("stage1", f"{m.id} 已提交结论")
        return m.id, verdict

    s1_raw = await asyncio.gather(*(one(m) for m in members),
                                  return_exceptions=True)
    for m, r in zip(members, s1_raw):
        if isinstance(r, Exception):
            result.member_errors[m.id] = f"阶段1调用失败：{str(r)[:200]}"
    if result.member_errors:
        log("stage1", f"⚠ 缺席：{'、'.join(result.member_errors)}（详见报告）")
    result.stage1 = {r[0]: r[1] for r in s1_raw
                     if not isinstance(r, Exception)}
    if not result.stage1:
        raise RuntimeError("阶段1：所有委员都调用失败，请检查 API key")


def _anonymize(stage1: dict) -> tuple[str, dict]:
    """把阶段1结论匿名化为「评审A/B/C…」，返回 (拼接文本, 标签映射)。"""
    labels: dict[str, str] = {}
    items = []
    for i, (mid, verdict) in enumerate(stage1.items()):
        label = f"评审{chr(65 + i)}"
        labels[label] = mid
        items.append(f"【{label}】\n{json.dumps(verdict, ensure_ascii=False)}")
    return "\n\n".join(items), labels


async def _stage2(
    members: list[Member], evidence_json: str,
    result: AuditResult, log,
) -> None:
    """阶段 2：匿名质证——各委员互评阶段1结论（看不到彼此身份）。"""
    anonymized, labels = _anonymize(result.stage1)

    async def one(m: Member) -> tuple[str, dict]:
        log("stage2", f"{m.id} 质证中…")
        prompt = STAGE2_PROMPT.format(
            evidence=evidence_json[:4000], reviews=anonymized,
        )
        critique = await _ask_json(m, prompt, result)
        log("stage2", f"{m.id} 已提交质证")
        return m.id, critique

    s2_raw = await asyncio.gather(*(one(m) for m in members),
                                  return_exceptions=True)
    for m, r in zip(members, s2_raw):
        if isinstance(r, Exception) and m.id not in result.member_errors:
            result.member_errors[m.id] = f"阶段2调用失败：{str(r)[:200]}"
    result.stage2 = {r[0]: r[1] for r in s2_raw
                     if not isinstance(r, Exception)}
    result.stage2["_anonymization"] = labels


async def run_council_audit(
    target: str,
    evidence_json: str,
    code_digest: str,
    members: list[Member],
    chairman: Member,
    *,
    evidence_path: Optional[str] = None,
    reports_dir: Optional[Path] = None,
    progress=None,
) -> AuditResult:
    """执行四阶段委员会审计，返回完整留档。"""
    result = AuditResult(target=target, evidence_path=evidence_path)

    def log(stage: str, msg: str) -> None:
        if progress:
            progress(stage, msg)

    await _stage1(members, target, evidence_json, code_digest, result, log)
    await _stage2(members, evidence_json, result, log)

    # ---- 阶段 3：主席裁决 ----
    log("stage3", f"主席 {chairman.id} 综合裁决中…")
    prompt = STAGE3_PROMPT.format(
        evidence=evidence_json[:4000],
        reviews=json.dumps(result.stage1, ensure_ascii=False)[:4000],
        critiques=json.dumps(result.stage2, ensure_ascii=False)[:4000],
    )
    result.stage3 = await _ask_json(chairman, prompt, result)
    log("stage3", "裁决完成")

    if reports_dir:
        result.save(reports_dir)
    return result
