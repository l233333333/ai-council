# AI Council（多 AI 代码审查委员会）

> 基于 [karpathy/llm-council](https://github.com/karpathy/llm-council) 底座扩展：
> 把"多 LLM 互评"机制用于**代码审查**——用一组互不干预的 AI 组成委员会，
> 交叉验证代码是否真正源自开源社区（而非手搓），防止后期难以维护。

## 快速上手（三步）

```bash
# ① 克隆并安装 Python 工具链（uv 会自动建 .venv，含 semgrep/lizard/guarddog/scancode）
git clone https://github.com/l233333333/ai-council.git
cd ai-council
uv sync

# ② 安装 JS 工具（jscpd），并补两个独立二进制（见下）
cd tools-node && npm install && cd ..

# ③ 配置 API key
cp .env.example .env   # 然后编辑 .env 填入各厂商 key
```

两个独立二进制（Windows，不进 pip/npm，需手动放进 `tools/`）：

| 工具 | 下载地址 | 放置 |
|-|-|-|
| osv-scanner | https://github.com/google/osv-scanner/releases | `tools/osv-scanner.exe` |
| OpenSSF scorecard | https://github.com/ossf/scorecard/releases | `tools/scorecard.exe` |

验证（30 秒，全绿即就绪）：

```bash
uv run python -m backend.cli balance      # 能查到各家余额 = key 配好了
uv run python -m backend.evidence.cli .   # 免费工具自检，8 个工具应有结果
```

接入 Trae / IDE：`.trae/mcp.json` 里 `command` 是 uv 的绝对路径（按生成机器写的），换机器时改成你机器上 `uv.exe` 的实际路径（`where uv` 可查），重启 IDE 后即可用自然语言说「审 backend」。

## 为什么

手搓代码的隐患：没有上游、没有 CVE 通报、没有 Dependabot，出了问题搜不到解决方案。
成熟开源代码则有社区背书：issue 有人答、漏洞有人修、用法有人写。
本工具用**工具硬证据 + 多 AI 交叉质证**来区分这两者。

## 审查流程（四阶段）

- **阶段 0 · 工具取证**（无 AI 参与）：七个成熟开源工具产出硬指标
  - `scancode` license/版权清点 · `semgrep` 危险模式 · `lizard` 圈复杂度
  - `jscpd` 重复代码率 · `osv-scanner` 已知漏洞 · `scorecard` 仓库健康度
  - `guarddog` 恶意依赖 · `repo_signals` 空壳信号（代码占比/测试/CI/权重文件）
  - `github_search` 特征代码片段反查 GitHub 公开仓库（搜到=源自社区的铁证）
- **阶段 1 · 独立评审**：各委员互不可见，按分工维度独立下结论
- **阶段 2 · 匿名质证**：匿名化后互相挑战，防止"给熟人面子"
- **阶段 3 · 主席裁决**：综合证据与质证出最终报告，披露分歧

## 用法

```bash
# 审查 GitHub 仓库（默认 daily 经济档）
uv run python -m backend.cli audit https://github.com/pallets/itsdangerous

# 审查本地目录（比如怀疑是手搓的代码）
uv run python -m backend.cli audit path/to/code

# 交付前终审（delivery 旗舰档：deepseek-v4-pro + kimi-k3 + qwen-plus）
uv run python -m backend.cli audit --profile delivery path/to/code
```

两档委员会（成本纪律，详见 `docs/REVIEW_POLICY.md`）：

| 档位 | 阵容 | 单次成本 | 用途 |
|-|-|-|-|
| `daily`（默认） | deepseek-flash + GLM-5.3-Flash + qwen-flash | ~0.05 元 | 日常里程碑自查 |
| `delivery` | deepseek-v4-pro + kimi-k3 + qwen-plus | ~1.8 元 | 交付前终审 |

产出（`data/reports/`）：
- `audit-*.json` 四阶段全程留档
- `audit-*.html` 可视化报告页（浏览器直接打开）
- `evidence-*.json` 阶段 0 工具证据包

## 成本与节奏（重要）

审查分两层，成本完全不同，按节奏使用：

| 层 | 内容 | 成本 | 什么时候用 |
|-|-|-|-|
| 免费体检（阶段 0） | 八个工具硬指标扫描，零 AI | 免费 | **日常**：改完代码随手扫 |
| 委员会会审（阶段 1-3） | 三家模型交叉质证 + 主席裁决 | 约 2 分钱/次 | **里程碑**：交付前 / 加依赖后 / 大重构后 / 定期体检 |

日常免费体检的两种方式：

```bash
# 命令行：只跑工具扫描，不启动任何 AI
uv run python -m backend.evidence.cli <目标>
```

或在 Trae / IDE 里说「**扫描一下 backend**」（走 `evidence_scan` MCP 工具），
同样零 token。说「**审 backend**」才会启动委员会（花 token）。

## 配置

`council.yaml` 定义委员会成员、角色分工、空壳判定阈值（配置即代码）。
API key 只放 `.env`（已 gitignore）：

```bash
DEEPSEEK_API_KEY=sk-...
MOONSHOT_API_KEY=sk-...
DASHSCOPE_API_KEY=sk-...
GITHUB_TOKEN=ghp_...        # 可选，启用 scorecard / github_search
```

## 已知风险与跟踪

`uv.lock` 当前有 12 个 OSV 已知漏洞（2026-12-26 复核）。
**归属与可达性分析**（回应委员会终审提出的「归属未验证」）：

| 包 | 漏洞数 | 依赖链 | 运行时可达性 | 处置 |
|-|-|-|-|
| mcp | 5 | fastmcp-slim → mcp | **可达**（MCP 服务器本体） | 接受风险，跟踪 mcp 2.x |
| dnspython | 2 | email-validator | 不可达（代码无邮箱校验路径） | 低风险接受 |
| soupsieve | 3 | scancode-toolkit（**dev 工具依赖**，不在运行时导出中） | 不可达 | 低风险接受 |
| wcmatch | 2 | 同上 | 不可达 | 低风险接受 |

结论：12 个漏洞中 7 个不在运行时依赖闭包内、2 个所在代码路径不可达，
真实暴露面是 mcp 的 5 个（已被 fastmcp 主版本约束挡住升级）。
接受风险并持续跟踪：每次 `uv lock --upgrade` 后重跑
`./tools/osv-scanner.exe scan source --format json -L uv.lock` 复核。

## 如何添加新委员（新模型厂商）

委员会的价值在于**意见独立**——不同公司、不同训练数据的模型凑在一起，
才可能在一家误判时被其他家抓出来（真实案例：qwen 曾把静态分析命中
误判为"已确认漏洞"，被 deepseek 和 kimi 在匿名质证中联手纠正）。
想加第四、第五个委员（混元、智谱、文心……），只需三步，不用改流程代码：

### 第 1 步：`.env` 加 key

```bash
HUNYUAN_API_KEY=sk-...     # 名字自定，第 2 步要用
```

### 第 2 步：`backend/providers.py` 的 `PROVIDERS` 加一条

```python
"hunyuan": {
    "base_url": "https://api.hunyuan.cloud.tencent.com/v1",  # 厂商的 OpenAI 兼容端点
    "key_env": "HUNYUAN_API_KEY",
},
```

前提只有一个：厂商提供 **OpenAI Chat Completions 兼容接口**（国内主流厂商
DeepSeek / Moonshot / 阿里 / 腾讯 / 智谱全都兼容）。若该厂商模型不接受
`temperature` 参数（如 kimi-k3 这类推理模型），再加一行 `"send_temperature": False`。

可选：若该厂商有余额查询接口，在 `BALANCE_URLS` 里补上，`cli balance` 和
审计报告会自动带上。

### 第 3 步：`council.yaml` 加成员

```yaml
members:
  - id: hunyuan
    provider: hunyuan
    model: hunyuan-turbos-latest    # 该厂商的模型名
    roles: [repo_health, risk]      # 从六个维度里挑 1-2 个分工
```

六个维度：`provenance`（来源）、`repo_health`（仓库健康）、`security`（安全）、
`quality`（质量）、`selection`（选型）、`risk`（综合风险）。
角色是"侧重分工"不是限制——每家都会对全部维度下结论，角色只决定它
重点看哪些工具证据。主席由 `chairman:` 指定，建议保留推理最强的模型。

### 验证（30 秒）

```bash
uv run python -m backend.cli balance   # 能看到新厂商=接入成功
uv run python -m backend.cli audit backend   # 满员跑一次
```

跑完看 token 用量表：新委员那行有数字 = 正式上任；如果报告顶部出现
红色「缺席委员」横幅，说明 key 或模型名有问题，横幅里会写原因。

## MCP / Trae 插件

`backend/mcp_server.py` 暴露 `evidence_scan` 与 `council_audit` 两个 MCP 工具。
Trae 通过 `.trae/mcp.json` 挂载（指向 `uv run --directory <项目路径> python -m backend.mcp_server`），
其他支持 MCP 的 IDE（WorkBuddy Code、Cursor 等）同理配置即可调用。

---

以下为原 llm-council 说明：

# LLM Council

![llmcouncil](header.jpg)

The idea of this repo is that instead of asking a question to your favorite LLM provider (e.g. OpenAI GPT 5.1, Google Gemini 3.0 Pro, Anthropic Claude Sonnet 4.5, xAI Grok 4, eg.c), you can group them into your "LLM Council". This repo is a simple, local web app that essentially looks like ChatGPT except it uses OpenRouter to send your query to multiple LLMs, it then asks them to review and rank each other's work, and finally a Chairman LLM produces the final response.

In a bit more detail, here is what happens when you submit a query:

1. **Stage 1: First opinions**. The user query is given to all LLMs individually, and the responses are collected. The individual responses are shown in a "tab view", so that the user can inspect them all one by one.
2. **Stage 2: Review**. Each individual LLM is given the responses of the other LLMs. Under the hood, the LLM identities are anonymized so that the LLM can't play favorites when judging their outputs. The LLM is asked to rank them in accuracy and insight.
3. **Stage 3: Final response**. The designated Chairman of the LLM Council takes all of the model's responses and compiles them into a single final answer that is presented to the user.

## Vibe Code Alert

This project was 99% vibe coded as a fun Saturday hack because I wanted to explore and evaluate a number of LLMs side by side in the process of [reading books together with LLMs](https://x.com/karpathy/status/1990577951671509438). It's nice and useful to see multiple responses side by side, and also the cross-opinions of all LLMs on each other's outputs. I'm not going to support it in any way, it's provided here as is for other people's inspiration and I don't intend to improve it. Code is ephemeral now and libraries are over, ask your LLM to change it in whatever way you like.

## Setup

### 1. Install Dependencies

The project uses [uv](https://docs.astral.sh/uv/) for project management.

**Backend:**
```bash
uv sync
```

**Frontend:**
```bash
cd frontend
npm install
cd ..
```

### 2. Configure API Key

Create a `.env` file in the project root:

```bash
OPENROUTER_API_KEY=sk-or-v1-...
```

Get your API key at [openrouter.ai](https://openrouter.ai/). Make sure to purchase the credits you need, or sign up for automatic top up.

### 3. Configure Models (Optional)

Edit `backend/config.py` to customize the council:

```python
COUNCIL_MODELS = [
    "openai/gpt-5.1",
    "google/gemini-3-pro-preview",
    "anthropic/claude-sonnet-4.5",
    "x-ai/grok-4",
]

CHAIRMAN_MODEL = "google/gemini-3-pro-preview"
```

## Running the Application

**Option 1: Use the start script**
```bash
./start.sh
```

**Option 2: Run manually**

Terminal 1 (Backend):
```bash
uv run python -m backend.main
```

Terminal 2 (Frontend):
```bash
cd frontend
npm run dev
```

Then open http://localhost:5173 in your browser.

## Tech Stack

- **Backend:** FastAPI (Python 3.10+), async httpx, OpenRouter API
- **Frontend:** React + Vite, react-markdown for rendering
- **Storage:** JSON files in `data/conversations/`
- **Package Management:** uv for Python, npm for JavaScript
