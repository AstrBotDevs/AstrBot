from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import mcp
from mcp.types import ContentBlock

from astrbot.api import FunctionTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.astr_agent_runtime.computer_access import (
    check_admin_permission,
    computer_for_context,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.output import prepare_tool_output
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def _exception_detail(error: Exception) -> str:
    return str(error) or type(error).__name__


@dataclass
class CuaScreenshotTool(FunctionTool):
    name: str = "astrbot_cua_screenshot"
    description: str = (
        "Capture a screenshot from the CUA sandbox and optionally send it to the user."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "send_to_user": {
                    "type": "boolean",
                    "description": "Whether to send the screenshot image to the current conversation.",
                    "default": True,
                },
                "return_image_to_llm": {
                    "type": "boolean",
                    "description": "Whether to include the screenshot image content in the tool result for model inspection.",
                    "default": True,
                },
            },
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        send_to_user: bool = True,
        return_image_to_llm: bool = True,
    ) -> ToolExecResult:
        if err := check_admin_permission(context, "Taking CUA screenshots"):
            return err
        try:
            computer = computer_for_context(context)
            result = await computer.screen.screenshot()
            path = _new_screenshot_path(context.context.event.unified_msg_origin)
            payload = {"success": True, **result, "path": path}
            image_data = payload.pop("base64")
            screenshot = base64.b64decode(image_data, validate=True)
            with Path(path).open("xb") as image:
                image.write(screenshot)
            if send_to_user:
                message = MessageChain().file_image(path)
                if prepare_tool_output(context.context, message):
                    await context.context.event.send(message)
                    payload["sent_to_user"] = True
                else:
                    payload["sent_to_user"] = False
                    payload["delivery"] = "prepared_for_caller"
            content: list[ContentBlock] = [
                mcp.types.TextContent(type="text", text=_to_json(payload))
            ]
            if return_image_to_llm:
                content.append(
                    mcp.types.ImageContent(
                        type="image",
                        data=str(image_data),
                        mimeType=str(payload.get("mime_type", "image/png")),
                    )
                )
            return mcp.types.CallToolResult(content=content)
        except Exception as e:
            return f"Error taking CUA screenshot: {_exception_detail(e)}"


@dataclass
class CuaMouseClickTool(FunctionTool):
    name: str = "astrbot_cua_mouse_click"
    description: str = "Click a coordinate in the CUA sandbox desktop."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "X coordinate."},
                "y": {"type": "integer", "description": "Y coordinate."},
                "button": {
                    "type": "string",
                    "description": "Mouse button, usually left, right, or middle.",
                    "default": "left",
                },
            },
            "required": ["x", "y"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        x: int,
        y: int,
        button: str = "left",
    ) -> ToolExecResult:
        if err := check_admin_permission(context, "Using CUA mouse"):
            return err
        try:
            computer = computer_for_context(context)
            return _to_json(await computer.mouse.click(x, y, button=button))
        except Exception as e:
            return f"Error clicking CUA desktop: {_exception_detail(e)}"


@dataclass
class CuaKeyboardTypeTool(FunctionTool):
    name: str = "astrbot_cua_keyboard_type"
    description: str = "Type text into the CUA sandbox desktop."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type."},
            },
            "required": ["text"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        text: str,
    ) -> ToolExecResult:
        if err := check_admin_permission(context, "Using CUA keyboard"):
            return err
        try:
            computer = computer_for_context(context)
            return _to_json(await computer.keyboard.type_text(text))
        except Exception as e:
            return f"Error typing in CUA desktop: {_exception_detail(e)}"


def _new_screenshot_path(umo: str) -> str:
    safe_prefix = uuid.uuid5(uuid.NAMESPACE_DNS, umo).hex[:12]
    screenshot_dir = Path(get_astrbot_temp_path()) / "cua_screenshots"
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    return str(screenshot_dir / f"{safe_prefix}-{uuid.uuid4().hex}.png")
