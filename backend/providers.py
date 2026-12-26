"""模型接入层：统一调用 OpenAI 兼容端点。

DeepSeek / Moonshot(Kimi) / DashScope(通义) / OpenRouter 全部兼容
OpenAI Chat Completions 协议，因此只需要这一个薄封装，不引重型 SDK。
新增厂商 = 在 PROVIDERS 加一行 + .env 加一把 key。
"""
from __future__ import annotations

import os
from typing import Optional

import httpx

PROVIDERS: dict[str, dict] = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "key_env": "MOONSHOT_API_KEY",
        # kimi-k3 系列是推理模型，不接受 temperature 参数（传了会 400）
        "send_temperature": False,
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
    },
}


def available_providers() -> list[str]:
    """返回当前已配置 key 的厂商列表。"""
    return [name for name, spec in PROVIDERS.items() if os.getenv(spec["key_env"])]


async def chat(
    provider: str,
    model: str,
    messages: list[dict],
    *,
    temperature: float = 0.3,
    timeout: float = 300.0,
) -> tuple[str, dict]:
    """发起一次对话补全，返回 (文本内容, token 用量)。

    usage 形如 {"prompt_tokens": n, "completion_tokens": n, "total_tokens": n}，
    厂商未返回时为空 dict。
    """
    spec = PROVIDERS[provider]
    key = os.getenv(spec["key_env"])
    if not key:
        raise RuntimeError(f"未配置 {spec['key_env']}（在 .env 中填入）")
    payload: dict = {
        "model": model,
        "messages": messages,
    }
    if spec.get("send_temperature", True):
        payload["temperature"] = temperature
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(
            f"{spec['base_url']}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json=payload,
        )
        r.raise_for_status()
        data = r.json()
        content = data["choices"][0]["message"]["content"] or ""
        return content, data.get("usage") or {}


# ---------------------------------------------------------------- 余额查询

# 各厂商余额接口（DashScope 无公开余额 API，只能去百炼控制台看）
# Moonshot 国内站与国际站账号隔离：哪边开的 key 只能查哪边，混用返回 401，
# 因此给两个候选端点依次尝试。
BALANCE_URLS = {
    "deepseek": ["https://api.deepseek.com/user/balance"],
    "moonshot": [
        "https://api.moonshot.cn/v1/users/me/balance",
        "https://api.moonshot.ai/v1/users/me/balance",
    ],
}


def _parse_balance(provider: str, data: dict) -> str:
    """把各厂商的余额响应解析成一行可读文本。"""
    if provider == "deepseek":
        infos = data.get("balance_infos") or []
        if infos:
            b = infos[0]
            return (f"{b.get('total_balance', '?')} {b.get('currency', 'CNY')}"
                    f"（赠送 {b.get('granted_balance', '?')}）")
    if provider == "moonshot":
        d = data.get("data") or {}
        if "available_balance" in d:
            return (f"{d['available_balance']} 元"
                    f"（现金 {d.get('cash_balance', '?')}）")
    return str(data)[:80]


async def balance(provider: str, timeout: float = 15.0) -> Optional[str]:
    """查询厂商账户余额。返回文本；不支持的厂商返回 None，失败返回错误说明。

    有多个候选端点的厂商（如 Moonshot 国内/国际站）会依次尝试，
    全部 401 时提示 key 与站点不匹配。
    """
    urls = BALANCE_URLS.get(provider)
    if not urls:
        return None
    spec = PROVIDERS[provider]
    key = os.getenv(spec["key_env"])
    if not key:
        return "未配置 key"
    saw_unauthorized = False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            for url in urls:
                r = await client.get(
                    url, headers={"Authorization": f"Bearer {key}"})
                if r.status_code == 200:
                    return _parse_balance(provider, r.json())
                if r.status_code == 401:
                    saw_unauthorized = True
                    continue
                return f"查询失败 HTTP {r.status_code}"
    except Exception as e:  # noqa: BLE001
        return f"查询异常：{type(e).__name__}"
    if saw_unauthorized:
        return "查询失败 HTTP 401（key 与站点不匹配，请去对应平台控制台查看）"
    return "查询失败"
