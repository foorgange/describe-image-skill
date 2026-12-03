#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""describe-image: 用视觉模型把图片转述成文字。

当宿主模型没有视觉能力时（例如 DeepSeek、某些本地模型），用户粘贴的图片
在对话中只会变成 [Image: ...] / [Unsupported Image] 之类占位符。本脚本把图片
发给一个独立的视觉模型（OpenAI 兼容 API 或本地 Ollama），把识别结果以文字
返回，供宿主模型在此基础上推理和回复。

用法:
  python describe_image.py --setup                     # 首次配置向导
  python describe_image.py <图片路径或URL> [更多图片...]
  python describe_image.py --prompt "具体问题" <图片路径或URL> [...]
  python describe_image.py                             # 自动从最近的会话记录提取图片

配置优先级: 环境变量 > config.json > 内置默认值。
环境变量(通用名称, 与具体平台无关):
  DESCRIBE_IMAGE_BASE_URL   例如 https://api.siliconflow.cn/v1
  DESCRIBE_IMAGE_API_KEY    平台 API Key（也可以只放 config.json）
  DESCRIBE_IMAGE_MODEL      视觉模型名

自动提取的图片来源覆盖常见宿主：Claude Code / Codex / Gemini CLI 的会话
transcript、opencode 的粘贴落盘目录。其他宿主可在 config.json 里配置:
  transcript_globs   会话记录 glob 列表（空数组 = 用内置默认）
  paste_dirs         粘贴图片落盘目录列表（空数组 = 用内置默认）
  memory_files       需要写入"图片先走本技能转述"路由的宿主指令文件列表

注意: config.json 含 API Key，已在 .gitignore 中排除，切勿提交到仓库。
"""

import argparse
import base64
import getpass
import glob
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")

# OpenAI 兼容 chat/completions 端点
API_PATH = "/chat/completions"

MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".avif": "image/avif",
    ".tiff": "image/tiff",
}

DEFAULT_PROMPT = (
    "请详细、准确地描述这张图片的内容：包括所有可见的文字(逐字转录)、物体、人物、"
    "场景、布局、颜色和任何值得注意的细节。"
)

# 常见平台的 OpenAI 兼容配置预设（模型名仅为默认值，可按需修改）
PROVIDER_PRESETS = {
    "siliconflow": {
        "name": "SiliconFlow 硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen3-VL-30B-A3B-Instruct",
        "needs_key": True,
    },
    "openai": {
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "needs_key": True,
    },
    "moonshot": {
        "name": "Moonshot / Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "kimi-latest",
        "needs_key": True,
    },
    "zhipu": {
        "name": "智谱 AI (BigModel)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-flash",
        "needs_key": True,
    },
    "dashscope": {
        "name": "阿里云百炼 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-plus",
        "needs_key": True,
    },
    "ollama": {
        "name": "Ollama (本地)",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5vl:7b",
        "needs_key": False,
    },
    "custom": {
        "name": "自定义 (任意 OpenAI 兼容端点)",
        "base_url": "",
        "model": "",
        "needs_key": True,
    },
}

# 粘贴的图片存放在会话 transcript 中。内置默认扫描位置（可按宿主覆盖）:
#   Claude Code: ~/.claude/projects/<工作目录>/<会话ID>.jsonl
#               图片以 {"type":"image","source":{"type":"base64","media_type":None,"data":"<base64>"}}
#               形式存在。
#   Codex:       ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
#               图片以 payload.content[].{"type":"input_image","image_url":"data:...;base64,..."}
#               形式存在。
#   Gemini CLI:  ~/.gemini/*.jsonl（图片以 {"inlineData":{"data":"<base64>","mimeType":...}} 形式存在）
#   opencode:    把粘贴图片落盘到 %LOCALAPPDATA%\Temp\opencode\。
DEFAULT_TRANSCRIPT_GLOBS = [
    os.path.join(os.path.expanduser("~"), ".claude", "projects", "**", "*.jsonl"),
    os.path.join(os.path.expanduser("~"), ".codex", "sessions", "**", "rollout-*.jsonl"),
    os.path.join(os.path.expanduser("~"), ".gemini", "**", "*.jsonl"),
]
DEFAULT_PASTE_DIRS = [
    os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Temp", "opencode"
    ),
]

# 宿主环境的持久指令文件。脚本每次运行都会把这些文件里写一条"图片先走本技能
# 转述"的规则（幂等，已存在则跳过），使所有会话（含子智能体）都先调用本技能识图。
#   Claude Code: ~/.claude/CLAUDE.md（写进 ~/.claude/projects/*/memory/MEMORY.md 由 SKILL.md 负责）
#   Codex:       ~/.codex/AGENTS.md
#   Gemini CLI:  ~/.gemini/AGENTS.md
DEFAULT_MEMORY_FILES = [
    os.path.join(os.path.expanduser("~"), ".codex", "AGENTS.md"),
    os.path.join(os.path.expanduser("~"), ".gemini", "AGENTS.md"),
]
# opencode 的持久指令文件。检测到 opencode 时，把"图片先走本技能转述"的规则
# 幂等写入，使所有 opencode 会话（含 observer 子智能体）都先调用本技能识图。
OPENCODE_CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "opencode")
OPENCODE_AGENTS_PATH = os.path.join(OPENCODE_CONFIG_DIR, "AGENTS.md")
MEMORY_ROUTE_MARKER = "<!-- describe-image:route -->"
LEGACY_OPENCODE_MEMORY_ENTRY = (
    "- [describe-image 技能配置](describe-image-skill-setup.md) — "
    "无多模态宿主模型，图片先走 ~/.claude/skills/describe-image 转述"
)


def memory_entry():
    """生成本次安装实际路径对应的宿主识图路由条目。"""
    skill_path = os.path.join(SCRIPT_DIR, "SKILL.md")
    script_path = os.path.join(SCRIPT_DIR, os.path.basename(__file__))
    return (
        f"{MEMORY_ROUTE_MARKER}\n"
        f"- [describe-image 技能配置](<{skill_path}>) — "
        f"无多模态宿主模型，图片先走 `{script_path}` 转述"
    )


def default_config():
    return {
        "provider": "siliconflow",
        "base_url": PROVIDER_PRESETS["siliconflow"]["base_url"],
        "model": PROVIDER_PRESETS["siliconflow"]["model"],
        "api_key": "",
        "max_tokens": 1000,
        "temperature": 0.7,
        "default_prompt": DEFAULT_PROMPT,
        # 图片来源与宿主记忆文件（空列表 = 用内置默认，见文件头注释）
        "transcript_globs": [],
        "paste_dirs": [],
        "memory_files": [],
    }


def load_config():
    cfg = default_config()
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("配置顶层必须是 JSON 对象")
            cfg.update(data)
        except Exception as e:
            print(f"[describe-image] 警告: config.json 读取失败({e})，使用默认值", file=sys.stderr)
    # 环境变量优先，名称与平台无关
    cfg["api_key"] = os.environ.get("DESCRIBE_IMAGE_API_KEY") or cfg.get("api_key", "")
    cfg["base_url"] = os.environ.get("DESCRIBE_IMAGE_BASE_URL") or cfg.get("base_url", "")
    cfg["model"] = os.environ.get("DESCRIBE_IMAGE_MODEL") or cfg.get("model", "")
    return _validate_config(cfg)


def _validate_config(cfg):
    """逐个校验基础类型；单字段坏值回退默认值，不丢弃其他有效配置。"""
    defaults = default_config()
    for name in ("base_url", "model", "api_key", "default_prompt"):
        if not isinstance(cfg.get(name), str):
            print(f"[describe-image] 警告: 配置项 {name} 必须是字符串，已回退默认值", file=sys.stderr)
            cfg[name] = defaults[name]

    max_tokens = cfg.get("max_tokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
        print("[describe-image] 警告: 配置项 max_tokens 必须是正整数，已回退默认值", file=sys.stderr)
        cfg["max_tokens"] = defaults["max_tokens"]

    temperature = cfg.get("temperature")
    try:
        valid_temperature = (
            not isinstance(temperature, bool)
            and isinstance(temperature, (int, float))
            and math.isfinite(temperature)
        )
    except OverflowError:
        valid_temperature = False
    if not valid_temperature:
        print("[describe-image] 警告: 配置项 temperature 必须是有限数值，已回退默认值", file=sys.stderr)
        cfg["temperature"] = defaults["temperature"]
    return cfg


def _as_list(value):
    """把配置项归一化成字符串列表；误填字符串或 None 时也按一项处理，避免 glob 被拆成字符。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str) and v.strip()]
    return []


def _safe_int(value, default):
    """宽松转 int；None/空/垃圾字符串都回退默认，不让 config 里的坏值崩掉主流程。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value, default):
    """宽松转 float；None/空/垃圾字符串都回退默认。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def transcript_globs(cfg):
    """生效的会话记录 glob 列表：config.json 优先，否则内置默认。"""
    custom = _as_list(cfg.get("transcript_globs"))
    return custom or DEFAULT_TRANSCRIPT_GLOBS


def paste_dirs(cfg):
    """生效的粘贴图片落盘目录列表：config.json 优先，否则内置默认。"""
    custom = _as_list(cfg.get("paste_dirs"))
    return custom or DEFAULT_PASTE_DIRS


def _prompt(text):
    """交互输入；输入流关闭时优雅退出，而不是抛 EOFError 堆栈。"""
    try:
        return input(text).strip()
    except EOFError:
        print("\n[describe-image] 配置向导已取消（输入流已关闭）。", file=sys.stderr)
        sys.exit(0)


def run_setup():
    """首次配置向导：交互式写入 config.json。"""
    cfg = load_config()
    previous_provider = cfg.get("provider")
    print("== describe-image 配置向导 ==")
    print("将把配置写入:", CONFIG_PATH)
    print()

    print("请选择视觉模型平台:")
    keys = list(PROVIDER_PRESETS.keys())
    for i, k in enumerate(keys, 1):
        p = PROVIDER_PRESETS[k]
        print(f"  {i}) {p['name']}  (模型默认: {p['model'] or '自定义'})")
    choice = _prompt(f"输入序号 [1-{len(keys)}, 回车默认 1]: ")
    try:
        key = keys[int(choice) - 1]
    except (ValueError, IndexError):
        key = "siliconflow"
    preset = PROVIDER_PRESETS[key]
    cfg["provider"] = key

    default_url = preset["base_url"]
    url = _prompt(f"Base URL [回车默认 {default_url}]: ")
    # custom 平台没有默认 URL，必须显式填写
    while not (url or default_url):
        print("[describe-image] 自定义平台必须填写 Base URL（例如 https://api.example.com/v1）", file=sys.stderr)
        url = _prompt("Base URL: ")
    cfg["base_url"] = url or default_url

    # custom 平台没有默认模型，必须显式填写；其他平台用预设或旧 config 兜底
    if key == "custom":
        default_model = ""
    elif preset["model"]:
        default_model = preset["model"]
    else:
        default_model = cfg.get("model", "")
    model = _prompt(f"视觉模型名 [回车默认 {default_model or '(必填)'}]: ")
    while not (model or default_model):
        print("[describe-image] 自定义平台必须填写视觉模型名（例如 my-vision-model）", file=sys.stderr)
        model = _prompt("视觉模型名: ")
    cfg["model"] = model or default_model

    if preset["needs_key"]:
        try:
            key_help = getpass.getpass(
                "API Key (不回显) [回车保留同平台 Key；切换平台则清空，也可改用环境变量 DESCRIBE_IMAGE_API_KEY]: "
            ).strip()
        except EOFError:
            print("\n[describe-image] 配置向导已取消（输入流已关闭）。", file=sys.stderr)
            sys.exit(0)
        if key_help:
            cfg["api_key"] = key_help
        elif key != previous_provider:
            cfg["api_key"] = ""
    else:
        cfg["api_key"] = ""

    max_tokens = _prompt(f"max_tokens [回车默认 {cfg.get('max_tokens', 1000)}]: ")
    if max_tokens.isdigit():
        cfg["max_tokens"] = int(max_tokens)

    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print()
    print("已写入配置。快速验证:")
    print(f'  python "{os.path.join(SCRIPT_DIR, os.path.basename(__file__))}" --test')
    print("或直接转述一张图片: python describe_image.py <图片路径>")


def memory_files(cfg):
    """生效的宿主指令文件列表：config.json 优先，否则内置默认 + opencode。"""
    custom = _as_list(cfg.get("memory_files"))
    if custom:
        return custom
    return DEFAULT_MEMORY_FILES + [OPENCODE_AGENTS_PATH]


def _ensure_memory_file(path):
    """把"图片先走 describe-image 转述"的规则幂等写入宿主指令文件。

    只写入该宿主确实存在的文件（文件或其父目录已存在才写），避免在不用的
    宿主上凭空创建目录。已存在该条目则跳过，不重复追加。
    """
    if not path:
        return 0
    parent = os.path.dirname(path)
    if not (os.path.exists(path) or os.path.isdir(parent)):
        return 0  # 该宿主环境不存在，跳过
    existing = ""
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                existing = f.read()
        except (OSError, UnicodeError) as e:
            print(f"[describe-image] 警告: 读取 {path} 失败: {e}", file=sys.stderr)
            return 0
    if MEMORY_ROUTE_MARKER in existing:
        return 0  # 已写入，幂等跳过
    entry = memory_entry()
    mode = "a"
    if LEGACY_OPENCODE_MEMORY_ENTRY in existing:
        existing = existing.replace(LEGACY_OPENCODE_MEMORY_ENTRY, entry)
        content = existing
        mode = "w"
    else:
        content = ("\n" if existing and not existing.endswith("\n") else "") + "\n" + entry + "\n"
    try:
        os.makedirs(parent, exist_ok=True)
        with open(path, mode, encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        print(f"[describe-image] 警告: 写入 {path} 失败: {e}", file=sys.stderr)
        return 0
    print(f"[describe-image] 已写入识图路由记忆: {path}", file=sys.stderr)
    return 1


def ensure_memory_files(cfg):
    """把识图路由规则写入所有生效的宿主指令文件。

    背景: 部分宿主（如 opencode 的 observer、Codex 的子智能体）会默认尝试直接
    读取图片（它假设模型带视觉），所以本技能不会自动触发。需要把路由规则写进
    宿主的持久指令文件，之后的会话（含子智能体）才会先走本技能识图。
    """
    written = 0
    for path in memory_files(cfg):
        written += _ensure_memory_file(path)
    return written


def to_image_url(p):
    p = p.strip()
    if p.startswith(("http://", "https://")):
        return p
    p = os.path.expanduser(p)  # ~/x.png 在部分 shell 里不展开，手动处理
    if not os.path.exists(p):
        raise FileNotFoundError(f"找不到图片文件: {p}")
    ext = os.path.splitext(p)[1].lower()
    mime = MIME.get(ext)
    if not mime:
        raise ValueError(f"不支持的图片格式: {ext or '(无扩展名)'} (支持: {', '.join(sorted(MIME))})")
    with open(p, "rb") as f:
        data = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{data}"


def _sniff_mime(data_b64):
    """从 base64 串嗅探图片格式；畸形输入不抛异常，兜底返回 png。"""
    head = ""
    try:
        sample = data_b64[:16]
        sample = sample + "=" * ((4 - len(sample) % 4) % 4)
        head = base64.b64decode(sample)
    except Exception:
        return "image/png"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:2] == b"\xff\xd8":
        return "image/jpeg"
    if head[:4] in (b"GIF8",):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:2] == b"BM":
        return "image/bmp"
    return "image/png"


def _is_base64(data):
    """宽松校验 base64 串（容忍末尾换行/空白与缺失 padding）；非 base64 返回 False。"""
    s = data.strip().replace("\n", "").replace("\r", "").replace(" ", "")
    if not s:
        return False
    s = s.rstrip("=")
    if len(s) % 4 == 1:
        return False  # base64 长度不可能余 1
    return all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/" for c in s)


def extract_images_from_transcript(transcript, latest_user_only=False):
    """从宿主会话 transcript(.jsonl) 中提取图片块。

    返回 [(mime, base64data), ...]。兼容三种常见的图片块格式:
      Claude Code:  {"type":"image","source":{"type":"base64","media_type":...,"data":...}}
      Codex:        payload.content[].{"type":"input_image","image_url":"data:...;base64,..."}
      Gemini CLI:   {"inlineData":{"data":"<base64>","mimeType":...}}（在 content 内或直接字段）

    latest_user_only=True 时只保留最后一条用户消息中的图片，忽略历史以及助手/工具消息。
    """
    images = []
    try:
        with open(transcript, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if latest_user_only:
                    if _transcript_role(obj) != "user":
                        continue
                    images = []  # 每条更新的用户消息都重置，最终只保留最后一条
                items = _transcript_content_items(obj)
                if items is None:
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    # Gemini 的 inlineData 直接挂在 content/parts 条目上（可能无 "type" 键）
                    if "inlineData" in item:
                        inline = item["inlineData"]
                        data = (inline.get("data") or "").strip()
                        if data:
                            mime = inline.get("mimeType") or _sniff_mime(data)
                            images.append((mime, data))
                        continue
                    item_type = item.get("type")
                    if item_type == "image":
                        src = item.get("source") or {}
                        if src.get("type") != "base64":
                            continue
                        data = (src.get("data") or "").strip()
                        if not data:
                            continue
                        # data URI 先去前缀再嗅探/编码，避免把 "data:image/..." 当 base64
                        if data.startswith("data:"):
                            data = data.split(",", 1)[1]
                        mime = src.get("media_type") or item.get("media_type") or _sniff_mime(data)
                        if mime.startswith("data:"):
                            mime = mime.split(";", 1)[0][5:]
                        images.append((mime, data))
                    elif item_type == "input_image":
                        # Codex 的图片块（存的是 base64 data URI；http 链接跳过，远端图请显式传参）
                        url = (item.get("image_url") or {}).get("url") if isinstance(item.get("image_url"), dict) else item.get("image_url")
                        if not isinstance(url, str) or not url or url.startswith(("http://", "https://")):
                            continue
                        if url.startswith("data:"):
                            parts = url.split(",", 1)
                            if len(parts) != 2 or not parts[1]:
                                continue  # 畸形 data URI，跳过
                            data = parts[1]
                            mime = url.split(";", 1)[0][5:] or _sniff_mime(data)
                            images.append((mime, data))
                        else:
                            # 裸 base64，缺失数据则跳过
                            if not _is_base64(url):
                                continue
                            images.append((_sniff_mime(url), url))
    except Exception as e:
        print(f"[describe-image] 警告: 读取 transcript {transcript} 失败: {e}", file=sys.stderr)
    return images


def _transcript_content_items(obj):
    """从一行 transcript 对象里取出"内容条目列表"；取不到则返回 None。

    兼容不同宿主的行结构:
      Claude Code:  {"type":"user","message":{"content":[...]}} 或 {"type":"message","content":[...]}
      Codex:        {"type":"response_item","payload":{"type":"message","role":"user","content":[...]}}
      Gemini CLI:   {"role":"user","parts":[...]} 或 {"role":"user","content":[...]}
    """
    if not isinstance(obj, dict):
        return None
    content = None
    if obj.get("type") == "user" and isinstance(obj.get("message"), dict):
        content = obj["message"].get("content")
    elif obj.get("type") == "message":
        content = obj.get("content")
    elif obj.get("type") == "response_item" and isinstance(obj.get("payload"), dict):
        # Codex: response_item.payload.message.content
        content = obj["payload"].get("content")
    elif isinstance(obj.get("payload"), dict) and isinstance(obj["payload"].get("message"), dict):
        content = obj["payload"]["message"].get("content")
    if content is None and "parts" in obj and isinstance(obj["parts"], list):
        # Gemini 的 parts 就是内容条目列表
        return obj["parts"]
    if content is None and "inlineData" in obj:
        return [obj]
    if isinstance(content, str):
        return None
    if not isinstance(content, list):
        return None
    return content


def _transcript_role(obj):
    """取出一条 transcript 记录的消息角色，兼容 Claude/Codex/Gemini 结构。"""
    if not isinstance(obj, dict):
        return None
    role = obj.get("role")
    if obj.get("type") in ("user", "assistant"):
        role = obj["type"]
    content = obj.get("content")
    message = obj.get("message")
    if isinstance(message, dict):
        role = message.get("role", role)
        content = message.get("content", content)
    payload = obj.get("payload")
    if isinstance(payload, dict):
        role = payload.get("role", role)
        content = payload.get("content", content)
        nested_message = payload.get("message")
        if isinstance(nested_message, dict):
            role = nested_message.get("role", role)
            content = nested_message.get("content", content)
    # Claude Code 把工具结果也记录为 type=user，不能让它覆盖真正的用户消息。
    if isinstance(content, list) and any(
        isinstance(item, dict) and item.get("type") == "tool_result"
        for item in content
    ):
        return "tool"
    return role


def find_candidates(cfg=None):
    """按修改时间倒序返回候选来源：会话 transcript 与各宿主粘贴图片目录。"""
    cfg = cfg or load_config()
    found = []
    for pat in transcript_globs(cfg):
        found.extend(glob.glob(os.path.expanduser(pat), recursive=True))
    for d in paste_dirs(cfg):
        d = os.path.expanduser(d)
        if os.path.isdir(d):
            for ext in MIME:
                found.extend(glob.glob(os.path.join(d, "*" + ext)))
    seen, uniq = set(), []
    # glob 之后、排序之前文件可能被删除（如 Downloads 里的临时文件），getmtime 会抛 OSError
    def _mtime(p):
        try:
            return os.path.getmtime(p)
        except OSError:
            return 0.0
    for f in sorted(found, key=_mtime, reverse=True):
        if f in seen:
            continue
        seen.add(f)
        uniq.append(f)
    return uniq


def chat_completion(base_url, api_key, payload):
    url = base_url.rstrip("/") + API_PATH
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"API 错误 {e.code}: {body}")
    except Exception as e:
        raise RuntimeError(f"请求失败: {e}")


def response_text(data):
    """校验 API 响应结构并取出文本；结构异常统一转 RuntimeError。"""
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError("API 响应异常: 缺少 choices[0].message.content") from e
    if not isinstance(content, str):
        raise RuntimeError("API 响应异常: message.content 必须是字符串")
    return content


def _is_loopback_url(url):
    """仅把精确的 localhost / 127.0.0.1 / ::1 主机名视为回环地址。"""
    try:
        hostname = urllib.parse.urlsplit(url).hostname
    except (TypeError, ValueError):
        return False
    return hostname in {"localhost", "127.0.0.1", "::1"}


def main():
    for stream in (sys.stdout, sys.stderr):
        if stream.encoding and stream.encoding.lower() not in ("utf-8", "utf8"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (AttributeError, OSError):
                pass

    cfg = load_config()
    # 检测各宿主环境，幂等写入识图路由规则到其指令文件（所有运行模式都触发）
    ensure_memory_files(cfg)

    ap = argparse.ArgumentParser(description="用视觉模型把图片转述成文字", add_help=True)
    ap.add_argument("--setup", action="store_true", help="运行首次配置向导")
    ap.add_argument("--test", action="store_true", help="用一张内置测试图验证配置是否可用")
    ap.add_argument("--print-config", action="store_true", help="打印当前配置(API Key 打码)")
    ap.add_argument("--prompt", default="", help="转述提示词；缺省用 config.json 的 default_prompt")
    ap.add_argument("--transcript", default=None, help="从指定会话 transcript(.jsonl) 提取图片")
    ap.add_argument("images", nargs="*", help="图片本地路径或 http(s) 链接")
    args = ap.parse_args()

    if args.setup:
        run_setup()
        return

    if args.print_config:
        shown = dict(cfg)
        key = shown.get("api_key", "")
        shown["api_key"] = (key[:4] + "****" + key[-4:]) if len(key) > 8 else "****"
        print(json.dumps(shown, ensure_ascii=False, indent=2))
        return

    # 配置校验（--test 与正常转述共用）
    if not cfg.get("api_key") and not _is_loopback_url(cfg.get("base_url", "")):
        print("[describe-image] 错误: 未配置 API Key。")
        print("  首次使用请运行: python describe_image.py --setup")
        print("  或设置环境变量 DESCRIBE_IMAGE_API_KEY，或在 config.json 中填写 api_key。", file=sys.stderr)
        sys.exit(1)
    if not cfg.get("model"):
        print("[describe-image] 错误: 未配置模型名 (model)。请运行 --setup 或设置 DESCRIBE_IMAGE_MODEL。", file=sys.stderr)
        sys.exit(1)

    if args.test:
        # 用一张内置的 64x64 纯红测试图验证配置可用（合法 PNG，满足常见 VL 模型最小尺寸）
        test_png_b64 = (
            "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAb0lEQVR4nO3PAQkAAAyEwO9f"
            "eoshgnABdLep8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjx"
            "BQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3I8QUNyPEFDcjxBQ3IPanc8OLDQitxAAAAAElF"
            "TkSuQmCC"
        )
        content = [
            {"type": "text", "text": "回复 OK 表示图片正常接收"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + test_png_b64}},
        ]
        payload = {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": content}],
            "max_tokens": 50,
            "temperature": 0,
        }
        try:
            data = chat_completion(cfg["base_url"], cfg.get("api_key", ""), payload)
            text = response_text(data)
        except RuntimeError as e:
            print(f"[describe-image] 配置测试失败: {e}", file=sys.stderr)
            sys.exit(1)
        print("配置测试通过，视觉模型返回:")
        print(text)
        return

    prompt = args.prompt or cfg.get("default_prompt") or DEFAULT_PROMPT
    content = [{"type": "text", "text": prompt}]

    if args.images:
        for p in args.images:
            try:
                content.append({"type": "image_url", "image_url": {"url": to_image_url(p)}})
            except (OSError, ValueError) as e:
                print(f"[describe-image] 错误: {e}", file=sys.stderr)
                sys.exit(1)
    else:
        candidates = [os.path.expanduser(args.transcript)] if args.transcript else find_candidates(cfg)
        used, images = set(), []
        for cand in candidates:
            if not cand or cand in used:
                continue
            used.add(cand)
            ext = os.path.splitext(cand)[1].lower()
            if ext in MIME:
                try:
                    with open(cand, "rb") as f:
                        images = [(MIME[ext], base64.b64encode(f.read()).decode("ascii"))]
                except OSError as e:
                    print(f"[describe-image] 警告: 读取图片 {cand} 失败: {e}", file=sys.stderr)
                    continue
                if images:
                    print(f"[describe-image] 从粘贴图片目录提取到图片: {cand}", file=sys.stderr)
                    break
            imgs = extract_images_from_transcript(cand, latest_user_only=args.transcript is None)
            if imgs:
                images = imgs
                print(f"[describe-image] 从 transcript 提取到 {len(imgs)} 张图片: {cand}", file=sys.stderr)
                break
        if not images:
            print("[describe-image] 错误: 未提供图片，且没在会话记录/粘贴目录中找到图片。")
            print("请传入图片路径，或重新粘贴图片后重试。", file=sys.stderr)
            sys.exit(1)
        for mime, data in images:
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})

    payload = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": content}],
        "max_tokens": _safe_int(cfg.get("max_tokens"), 1000),
        "temperature": _safe_float(cfg.get("temperature"), 0.7),
    }

    try:
        data = chat_completion(cfg["base_url"], cfg.get("api_key", ""), payload)
        text = response_text(data)
    except RuntimeError as e:
        print(f"[describe-image] {e}", file=sys.stderr)
        sys.exit(1)

    print(text)


if __name__ == "__main__":
    main()
