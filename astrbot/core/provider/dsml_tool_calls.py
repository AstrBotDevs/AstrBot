"""把模型写进正文的 DSML 文本式工具调用还原为原生工具调用。

部分推理栈在返回工具请求时，不会填 OpenAI 的 ``tool_calls`` 字段，
而是把 DeepSeek 风格的 DSML 特殊标记直接写进 ``content``。AstrBot 的
agent 循环只看原生字段，这类响应会被当成普通正文发给用户，表现为
一坨 ``<｜｜DSML｜｜ ...>`` 标记加工具参数。

这里只做保守转换：

* 仅识别 ``<｜dsml｜ ...>`` / ``<｜｜DSML｜｜ ...>`` 两种定界符（半角竖线也兼容）；
* 只在请求里确实带了工具、且响应没有原生 tool_calls 时交给调用方使用；
* 工具名会按 ToolSet 里的真实名字做后缀归一，防止 MCP 前缀导致找不到工具；
* 解析失败时返回空列表，由调用方按普通正文处理，不改变既有行为。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from astrbot.core.agent.tool import ToolSet

# 全角 / 半角竖线都兼容；DeepSeek 原生输出常见单竖线，
# 部分中继会输出双竖线（<｜｜DSML｜｜ ...>）。
_BAR = r"[｜|]"
_DSML_TAG_RE = re.compile(
    rf"<(?P<closing>/)?\s*{_BAR}{{1,2}}\s*dsml\s*{_BAR}{{1,2}}\s*(?P<body>[^<>\n]*)>",
    re.IGNORECASE,
)
_ATTR_RE = re.compile(
    r"""(?P<key>[\w-]+)\s*=\s*(?P<quote>["'])(?P<value>.*?)(?P=quote)"""
)


@dataclass
class DSMLToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw: str = ""


def _attr(body: str, key: str) -> str | None:
    for match in _ATTR_RE.finditer(body):
        if match.group("key").lower() == key.lower():
            return match.group("value")
    return None


def _coerce_value(raw: str, *, force_string: bool) -> Any:
    value = raw.strip()
    if not force_string:
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            pass
    return value


def _is_calls_tag(body: str) -> bool:
    """外层容器标签：官方 ``tool_calls`` 与退化形式 ``calls`` 都支持。"""
    lower = body.strip().lower()
    return (
        lower == "calls"
        or lower == "tool_calls"
        or lower.endswith(" calls")
        or lower.endswith(" tool_calls")
    )


def parse_dsml_tool_calls(text: str) -> list[DSMLToolCall]:
    """解析 DSML 文本式工具调用；没有可识别调用时返回空列表。"""
    if not isinstance(text, str) or "<" not in text:
        return []

    tags = list(_DSML_TAG_RE.finditer(text))
    if not tags:
        return []

    calls: list[DSMLToolCall] = []
    in_calls = False
    current_call: DSMLToolCall | None = None
    current_start = 0
    param_name: str | None = None
    param_start = 0
    param_force_string = False

    def close_call(end: int) -> None:
        nonlocal current_call, param_name
        if current_call is None:
            return
        if param_name:
            current_call.arguments[param_name] = _coerce_value(
                text[param_start:], force_string=param_force_string
            )
            param_name = None
        current_call.raw = text[current_start:end]
        calls.append(current_call)
        current_call = None

    for tag in tags:
        body = (tag.group("body") or "").strip()
        lower = body.lower()

        if _is_calls_tag(lower):
            # 中继层常把结束标签也写成无斜线的 <｜｜DSML｜｜ calls>，
            # 用状态机区分：未进入时是开始，已进入时是结束。
            if in_calls:
                close_call(tag.end())
                in_calls = False
            else:
                in_calls = True
            continue

        if not in_calls:
            continue

        if lower.startswith("invoke"):
            if current_call is None:
                name = _attr(body, "name")
                if name:
                    current_call = DSMLToolCall(name=name)
                    current_start = tag.start()
            else:
                close_call(tag.end())
            continue

        if lower.startswith("parameter"):
            if param_name is None:
                param_name = _attr(body, "name")
                param_start = tag.end()
                force = (_attr(body, "string") or "").lower() == "true"
                ptype = (_attr(body, "type") or "").lower()
                param_force_string = ptype == "string" or force
            else:
                if current_call and param_name:
                    current_call.arguments[param_name] = _coerce_value(
                        text[param_start : tag.start()],
                        force_string=param_force_string,
                    )
                param_name = None
            continue

    # 输出被截断时，把未闭合的 invoke / 参数也尽量收进来。
    close_call(len(text))

    # 去掉完全重复的调用。
    deduped: list[DSMLToolCall] = []
    seen: set[tuple[str, str]] = set()
    for call in calls:
        key = (
            call.name,
            json.dumps(call.arguments, ensure_ascii=False, sort_keys=True),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(call)
    return deduped


def strip_dsml_markup(text: str) -> str:
    """删除 DSML 调用区域和残留标签，保留其他正文。"""
    if not isinstance(text, str) or "<" not in text:
        return text

    tags = list(_DSML_TAG_RE.finditer(text))
    if not tags:
        return text

    regions: list[tuple[int, int]] = []
    in_calls = False
    region_start = 0
    for tag in tags:
        lower = (tag.group("body") or "").strip().lower()
        if _is_calls_tag(lower):
            if in_calls:
                regions.append((region_start, tag.end()))
                in_calls = False
            else:
                in_calls = True
                region_start = tag.start()
    if in_calls:
        regions.append((region_start, len(text)))

    if not regions:
        # 没有成对 calls，至少把散落的标签本身摘掉。
        return _DSML_TAG_RE.sub("", text).strip()

    parts: list[str] = []
    cursor = 0
    for start, end in regions:
        parts.append(text[cursor:start])
        cursor = end
    parts.append(text[cursor:])
    result = "".join(parts)
    result = _DSML_TAG_RE.sub("", result)
    return result.strip()


def canonical_tool_name(name: str, tools: ToolSet | None) -> str:
    """把 DSML 里带 MCP 前缀的名字映射到 ToolSet 中的真实工具名。"""
    if not tools or not name:
        return name
    names = [getattr(tool, "name", "") for tool in tools.tools]
    names = [n for n in names if n]
    if name in names:
        return name

    def norm(value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.lower())

    needle = norm(name)
    matches = [
        candidate
        for candidate in names
        if needle.endswith(norm(candidate)) or norm(candidate).endswith(needle)
    ]
    if not matches:
        return name
    return max(matches, key=lambda candidate: len(norm(candidate)))
