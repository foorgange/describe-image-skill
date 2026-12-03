<h1 align="center">describe-image</h1>

<p align="center">为无视觉能力的宿主模型提供图片转述：调用独立视觉模型，将截图、照片和图表转换为文字。</p>

<p align="center">
  <a href="#环境要求"><img src="https://img.shields.io/badge/Python-3.8%2B-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white" alt="Python 3.8 及以上"></a>
  <a href="#工作原理"><img src="https://img.shields.io/badge/dependencies-0-2EA44F?style=flat-square" alt="零第三方依赖"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22C55E?style=flat-square" alt="MIT 许可证"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> · <a href="#使用方法">使用方法</a> · <a href="#宿主支持">宿主支持</a> · <a href="#安全说明">安全说明</a> · <a href="#许可证">许可证</a>
</p>

## 项目简介

describe-image 是一个面向无视觉能力宿主模型的技能。当用户粘贴图片，而宿主只能看到 `[Image: ...]` 或 `[Unsupported Image]` 之类的占位符时，它把图片交给独立的视觉模型，再将返回的文字描述交给宿主模型继续推理。

技能支持本地图片路径、HTTP(S) URL，以及从 Claude Code、opencode、Codex、Gemini CLI 的会话记录或粘贴目录中提取图片。转述脚本只使用 Python 标准库。

## 核心功能

| 能力 | 说明 |
|---|---|
| OpenAI 兼容端点 | 支持任意 `/chat/completions` 兼容服务，并内置常见平台预设 |
| 多种图片来源 | 可显式传入路径或 URL，也可从最近会话和粘贴目录自动提取 |
| 多图与自定义问题 | 一次请求可发送多张图片，也可用 `--prompt` 指定识别问题 |
| 灵活配置 | 环境变量优先于 `config.json`，`config.json` 优先于内置默认值 |
| 宿主路由记忆 | 运行脚本时幂等写入已存在宿主的识图路由规则 |

## 快速开始

### 环境要求

| 项目 | 要求 |
|---|---|
| Python | Python 3.8 及以上 |
| Python 依赖 | 无第三方依赖 |
| 视觉模型 | 一个可访问的 OpenAI 兼容端点，或本地 Ollama |
| 宿主 | 支持加载 `SKILL.md` 的 Claude Code、opencode、Codex、Gemini CLI 或其他宿主 |

### 安装

以 Claude Code 为例，把仓库克隆到技能目录：

```powershell
New-Item -ItemType Directory -Force "$HOME\.claude\skills" | Out-Null
git clone https://github.com/foorgange/describe-image-skill.git "$HOME\.claude\skills\describe-image"
cd "$HOME\.claude\skills\describe-image"
```

其他宿主应把同一目录放入其实际扫描的技能目录。常见位置如下，但是否自动加载取决于宿主版本：

| 宿主 | 技能目录 |
|---|---|
| Claude Code | `~/.claude/skills/describe-image` |
| opencode | `~/.config/opencode/skills/describe-image` |
| Codex | `~/.codex/skills/describe-image` |
| Gemini CLI | `~/.gemini/skills/describe-image` |

### 配置

首次运行配置向导：

```powershell
python describe_image.py --setup
```

向导会依次询问视觉模型平台、Base URL、模型名、API Key 和 `max_tokens`。API Key 输入不回显；选择 Ollama 时不需要 Key。配置写入技能目录下的 `config.json`。

也可以用环境变量覆盖配置：

```powershell
$env:DESCRIBE_IMAGE_BASE_URL = "https://api.siliconflow.cn/v1"
$env:DESCRIBE_IMAGE_API_KEY = "<api-key>"
$env:DESCRIBE_IMAGE_MODEL = "Qwen/Qwen3-VL-30B-A3B-Instruct"
```

配置优先级为：环境变量 > `config.json` > 内置默认值。

### 验证

```powershell
python describe_image.py --test
```

脚本会发送一张内置测试图，用来确认 Base URL、API Key 和模型名是否可用。

## 支持的平台

| 平台 | Base URL | 示例模型 | 需要 API Key |
|---|---|---|---|
| SiliconFlow | `https://api.siliconflow.cn/v1` | `Qwen/Qwen3-VL-30B-A3B-Instruct` | 是 |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` | 是 |
| Moonshot / Kimi | `https://api.moonshot.cn/v1` | `kimi-latest` | 是 |
| 智谱 AI | `https://open.bigmodel.cn/api/paas/v4` | `glm-4v-flash` | 是 |
| 阿里云百炼 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-vl-plus` | 是 |
| Ollama | `http://localhost:11434/v1` | `qwen2.5vl:7b` | 否 |

模型名只是预设默认值，应按平台实际提供的模型修改。其他 OpenAI 兼容端点可选择 `custom`。

## 使用方法

### 转述本地图片或 URL

```powershell
python describe_image.py "C:\path\to\image.png"
python describe_image.py "C:\a.png" "C:\b.jpg"
python describe_image.py "https://127.0.0.1:8000/image.png"
```

多张图片会在同一次请求中发送。视觉模型返回的文字描述输出到标准输出。

### 自动提取粘贴的图片

在支持的宿主中粘贴图片后，不带图片参数运行：

```powershell
python describe_image.py
```

脚本会扫描配置的会话记录和粘贴目录，查找可用图片并转述。

### 指定问题或会话记录

```powershell
python describe_image.py --prompt "请逐字转录图片中的文字" "C:\path\to\image.png"
python describe_image.py --transcript "C:\path\to\session.jsonl"
```

### 查看当前配置

```powershell
python describe_image.py --print-config
```

API Key 会以打码形式显示。

## 宿主支持

脚本默认扫描以下位置：

| 宿主 | 会话记录 | 粘贴图片目录 |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` | — |
| opencode | — | `%LOCALAPPDATA%\Temp\opencode\` |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` | — |
| Gemini CLI | `~/.gemini/**/*.jsonl` | — |

会话记录支持 Claude Code 的 `image.source.base64`、Codex 的 `input_image` 和 Gemini CLI 的 `inlineData` 图片块。其他宿主或非默认路径可在 `config.json` 中配置 `transcript_globs`、`paste_dirs` 和 `memory_files`，参见 [config.example.json](config.example.json)。

每次运行脚本都会尝试把识图路由规则幂等写入已存在的 Codex、Gemini CLI 和 opencode 指令文件；文件或父目录不存在时跳过。Claude Code 的项目记忆由 [SKILL.md](SKILL.md) 在加载技能时处理。

opencode 的 `observer` 子智能体可能绕过路由规则。首次使用时，可以明确要求 agent 记录“图片识别先走 describe-image 转述”的规则。

## 工作原理

1. 宿主模型判断当前任务需要识图，但自身无法读取图片像素。
2. 脚本读取显式路径、URL，或从会话记录与粘贴目录中提取图片。
3. 脚本将图片和提示词以 OpenAI 兼容格式发送到视觉模型。
4. 视觉模型返回文字描述，脚本输出到标准输出。
5. 宿主模型基于文字描述继续推理并回答用户。

## 安全说明

- `config.json` 包含 API Key，已被 [.gitignore](.gitignore) 排除；不要提交或公开该文件。
- 图片会发送到配置的视觉模型端点。远程端点建议使用 HTTPS。
- 脚本不保存转述结果；宿主自己的会话记录和粘贴图片临时文件由宿主管理。
- 运行脚本可能写入宿主指令文件。如果不希望自动写入，可在 `config.json` 中通过 `memory_files` 调整目标。
- 只向可信端点发送图片；端点运营方仍会按其自身政策处理请求数据。

## 常见问题

<details>
<summary>提示未配置 API Key</summary>

运行 `python describe_image.py --setup`，或设置 `DESCRIBE_IMAGE_API_KEY`。本地 Ollama 不需要 API Key。

</details>

<details>
<summary>没有在会话记录或粘贴目录中找到图片</summary>

显式传入图片路径或 URL，或重新粘贴图片后重试。自定义宿主还需要检查 `transcript_globs` 与 `paste_dirs` 配置。

</details>

<details>
<summary>配置测试失败</summary>

检查 Base URL 是否以 `/v1` 等正确路径结尾、模型名是否对当前平台有效、API Key 是否有权限，以及网络能否访问端点。

</details>

<details>
<summary>宿主没有自动触发转述</summary>

确认宿主已加载技能目录中的 `SKILL.md`。如果宿主不扫描当前目录，把技能移到其实际扫描的位置；也可以在对话中手动运行脚本。

</details>

## 开发与贡献

脚本逻辑集中在 [describe_image.py](describe_image.py)，只使用 Python 标准库。改动后至少运行 `--test` 和一次显式路径转述进行验证。提交前不要包含 `config.json`。

## 许可证

[MIT](LICENSE)
