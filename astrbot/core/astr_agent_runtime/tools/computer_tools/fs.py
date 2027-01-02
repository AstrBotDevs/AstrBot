"""Filesystem tool audit.

Tool exposure from the main agent:
- Local runtime exposes `astrbot_file_read_tool`, `astrbot_file_write_tool`,
  `astrbot_file_edit_tool`, and `astrbot_grep_tool`.
- Sandbox runtime exposes `astrbot_upload_file`, `astrbot_download_file`,
  `astrbot_file_read_tool`, `astrbot_file_write_tool`,
  `astrbot_file_edit_tool`, and `astrbot_grep_tool`.

Local behavior follows each role's `filesystem_scope` permission:
- `none`: read/write/edit/grep are denied before accessing any local resources.
- `host`: read/write/edit/grep are not path-restricted by this module; access
  depends on host OS permissions.
- `workspace`: read/grep are restricted to globally installed Skills,
  plugin-provided Skills, built-in plugin Skills, the current session or project
  workspace, and AstrBot temporary directories. Write/edit are restricted to the
  current workspace and temporary directories. Administrators may also update
  globally installed Skills; plugin-provided and built-in Skills remain read-only.
- Upload and download tools are not exposed in Local mode.

Remote Sandbox behavior still follows `computer_use_require_admin`:
- Admin + sandbox: read/write/edit/grep are not path-restricted by this
  module. The sandbox filesystem boundaries are enforced by the sandbox runtime. Upload and
  download are allowed.
- Member + sandbox: read/write/edit/grep are also not path-restricted by this
  module. Upload/download are denied by `check_admin_permission` if invoked.

Local path resolution rule:
- In local runtime, relative paths are resolved under the primary workspace.
- In sandbox runtime, relative paths are passed through unchanged.
"""

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from astrbot.api import FunctionTool, logger
from astrbot.api.event import MessageChain
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.agent_permissions import get_agent_permissions
from astrbot.core.astr_agent_runtime.computer_access import (
    _settings,
    bind_computer_for_context,
    check_admin_permission,
    check_local_file_permission,
    computer_for_context,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.output import prepare_tool_output
from astrbot.core.computer.policy import sandbox_execution
from astrbot.core.message.components import File, Image
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.workspace.storage import LocalWorkspaceStorage, complete_file_io

from .file_read_utils import format_read_text, read_file_tool_result

_IMAGE_FILE_SUFFIXES = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".webp"}


def _remote_basename(path: str) -> str:
    # Sandbox paths may come from POSIX or Windows runtimes; normalize separators
    # without interpreting the path against the host filesystem.
    return path.replace("\\", "/").rstrip("/").split("/")[-1]


def _decode_escaped_text(value: str) -> str:
    """Decode common escaped control sequences used in tool arguments."""
    return (
        value.replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\\r", "\r")
        .replace("\\t", "\t")
    )


@dataclass
class FileReadTool(FunctionTool):
    name: str = "astrbot_file_read_tool"
    description: str = "read file content. Supports text, image, and PDF (text extraction), docx and epub files."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to read. If relative, will be in workspace root.",
                },
                "offset": {
                    "type": "integer",
                    "description": "Optional line offset to start reading from. 0-based index.",
                    "minimum": 0,
                },
                "limit": {
                    "type": "integer",
                    "description": "Optional maximum number of lines to read.",
                    "minimum": 1,
                },
            },
            "required": ["path"],
        }
    )

    def _validate_read_window(
        self,
        offset: int | None,
        limit: int | None,
    ) -> tuple[int | None, int | None]:
        if offset is not None and offset < 0:
            raise ValueError("`offset` must be greater than or equal to 0.")
        if limit is not None and limit < 1:
            raise ValueError("`limit` must be greater than or equal to 1.")
        return offset, limit

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> ToolExecResult:
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        try:
            offset, limit = self._validate_read_window(offset, limit)
            computer = await bind_computer_for_context(context)
            async with computer.workspace.open_storage() as storage:
                if isinstance(storage, LocalWorkspaceStorage):
                    with storage.open_read(path) as (target, fd):
                        return await complete_file_io(
                            read_file_tool_result(
                                computer,
                                storage=storage,
                                path=target,
                                offset=offset,
                                limit=limit,
                                local_file_descriptor=fd,
                            )
                        )
                binding = computer.binding
                if (
                    binding is None
                    or binding.staged
                    or not binding.supports("python")
                    or check_admin_permission(context, "Python execution")
                    or not sandbox_execution(
                        _settings(context), get_agent_permissions(context).role
                    )
                ):
                    content = await storage.read(path, offset=offset, limit=limit)
                    return format_read_text(content)
                return await read_file_tool_result(
                    computer_for_context(context),
                    storage=storage,
                    path=storage.resolve(path),
                    offset=offset,
                    limit=limit,
                )
        except IsADirectoryError:
            return (
                f"Error: '{path}' is a directory, not a file. "
                "Use a file path instead, or use 'astrbot_execute_shell' to list "
                "directory contents."
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error reading file: {exc}")
            return f"Error reading file: {exc}"


@dataclass
class FileWriteTool(FunctionTool):
    name: str = "astrbot_file_write_tool"
    description: str = "Write UTF-8 text content to a file."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to write. If relative, will be in workspace root.",
                },
                "content": {
                    "type": "string",
                    "description": "The content to write to the file",
                },
            },
            "required": ["path", "content"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        content: str,
    ) -> ToolExecResult:
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        try:
            computer = await bind_computer_for_context(context)
            target = await computer.workspace.write(path, content)
            return f"File written successfully: {target}"
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error writing file: {exc}")
            return f"Error writing file: {exc}"


@dataclass
class FileEditTool(FunctionTool):
    name: str = "astrbot_file_edit_tool"
    description: str = "Editing files."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to edit. If relative, will be in workspace root.",
                },
                "old": {
                    "type": "string",
                    "description": "The exact old text to replace.",
                },
                "new": {
                    "type": "string",
                    "description": "The replacement text.",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "Whether to replace all matches. Defaults to false.",
                },
            },
            "required": ["path", "old", "new"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        old: str,
        new: str,
        replace_all: bool = False,
    ) -> ToolExecResult:
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        try:
            computer = await bind_computer_for_context(context)
            async with computer.workspace.open_storage() as storage:
                target = storage.resolve(path, write=True)
                replacements = await storage.edit(
                    target, old, new, replace_all=replace_all
                )
                # Prefer literal model arguments. Decode escaped controls only when
                # the original text did not match anything.
                if not replacements:
                    decoded = (_decode_escaped_text(old), _decode_escaped_text(new))
                    if decoded != (old, new):
                        replacements = await storage.edit(
                            target, *decoded, replace_all=replace_all
                        )
            if not replacements:
                return "Error editing file: old string not found in file"
            mode_text = "all matches" if replace_all else "first match"
            return (
                f"Edited {target}. "
                f"Replaced {replacements} occurrence(s) using {mode_text} mode."
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error editing file: {exc}")
            return f"Error editing file: {exc}"


@dataclass
class GrepTool(FunctionTool):
    name: str = "astrbot_grep_tool"
    description: str = "Search and read file contents using ripgrep."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "The expression pattern to search for in file contents.",
                },
                "path": {
                    "type": "string",
                    "description": "File or directory to search in (rg PATH). If relative, will be in workspace root.",
                },
                "glob": {
                    "type": "string",
                    "description": "Optional glob filter such as `*.py`, `*.{ts,tsx}`.",
                },
                "-A": {
                    "type": "integer",
                    "description": "Number of trailing context lines to include after each match.",
                    "minimum": 0,
                },
                "-B": {
                    "type": "integer",
                    "description": "Number of leading context lines to include before each match.",
                    "minimum": 0,
                },
                "-C": {
                    "type": "integer",
                    "description": "Number of leading and trailing context lines to include around each match.",
                    "minimum": 0,
                },
                "result_limit": {
                    "type": "integer",
                    "description": "Maximum number of result groups returned by the tool. Defaults to 100.",
                    "minimum": 1,
                },
            },
            "required": ["pattern"],
        }
    )

    def _resolve_context_options(
        self,
        after_context: int | None,
        before_context: int | None,
        context: int | None,
    ) -> tuple[int | None, int | None]:
        if context is not None and context < 0:
            raise ValueError("`-C` must be greater than or equal to 0.")
        if after_context is not None and after_context < 0:
            raise ValueError("`-A` must be greater than or equal to 0.")
        if before_context is not None and before_context < 0:
            raise ValueError("`-B` must be greater than or equal to 0.")

        resolved_after = context if after_context is None else after_context
        resolved_before = context if before_context is None else before_context
        return resolved_after, resolved_before

    def _split_output_groups(self, output: str, *, has_context: bool) -> list[str]:
        if not output.strip():
            return []

        if not has_context:
            return [f"{line}\n" for line in output.splitlines() if line.strip()]

        groups: list[str] = []
        current: list[str] = []

        for line in output.splitlines(keepends=True):
            if line.strip() == "--":
                if current:
                    groups.append("".join(current))
                    current = []
                continue
            if not line.strip():
                continue
            current.append(line)

        if current:
            groups.append("".join(current))
        return groups

    def _apply_result_limit(
        self,
        output: str,
        *,
        result_limit: int,
        has_context: bool,
    ) -> str:
        if result_limit < 1:
            raise ValueError("`result_limit` must be greater than or equal to 1.")

        groups = self._split_output_groups(output, has_context=has_context)
        if len(groups) <= result_limit:
            return output if output.strip() else "No matches found."

        limited_output = "".join(groups[:result_limit]).rstrip()
        return f"{limited_output}\n\n[Truncated to first {result_limit} result groups.]"

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        result_limit: int = 100,
        **kwargs,
    ) -> ToolExecResult:
        normalized_pattern = pattern.strip()
        if not normalized_pattern:
            return "Error: `pattern` must be a non-empty string."

        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        try:
            after_context, before_context = self._resolve_context_options(
                kwargs.get("-A"), kwargs.get("-B"), kwargs.get("-C")
            )
            computer = await bind_computer_for_context(context)
            content = await computer.workspace.search(
                normalized_pattern,
                path=path,
                glob=glob,
                after_context=after_context,
                before_context=before_context,
            )
            return self._apply_result_limit(
                content,
                result_limit=result_limit,
                has_context=(after_context or 0) > 0 or (before_context or 0) > 0,
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error searching files: {exc}")
            return f"Error searching files: {exc}"


@dataclass
class FileUploadTool(FunctionTool):
    name: str = "astrbot_upload_file"
    description: str = (
        "Transfer a file FROM the host machine INTO the sandbox so that sandbox "
        "code can access it. Use this when the user sends/attaches a file and you "
        "need to process it inside the sandbox. The local_path must point to an "
        "existing file on the host filesystem."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "local_path": {
                    "type": "string",
                    "description": "Absolute path to the file on the host filesystem that will be copied into the sandbox.",
                },
                # "remote_path": {
                #     "type": "string",
                #     "description": "The filename to use in the sandbox. If not provided, file will be saved to the working directory with the same name as the local file.",
                # },
            },
            "required": ["local_path"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        local_path: str,
    ) -> str | None:
        if permission_error := check_admin_permission(context, "File upload/download"):
            return permission_error
        try:
            # Check if file exists
            if not getattr(context.context, "execution", None) and not os.path.exists(
                local_path
            ):
                return f"Error: File does not exist: {local_path}"

            if not getattr(context.context, "execution", None) and not os.path.isfile(
                local_path
            ):
                return f"Error: Path is not a file: {local_path}"

            # Use basename if sandbox_filename is not provided
            remote_path = os.path.basename(local_path)

            # Upload file to sandbox
            result = await computer_for_context(context).upload_file(
                local_path, remote_path
            )
            logger.debug(f"Upload result: {result}")
            success = result.get("success", False)

            if not success:
                return f"Error uploading file: {result.get('message', 'Unknown error')}"

            file_path = result.get("file_path", "")
            logger.info(f"File {local_path} uploaded to sandbox at {file_path}")

            return f"File uploaded successfully to {file_path}"
        except Exception as e:
            logger.error(f"Error uploading file {local_path}: {e}")
            return f"Error uploading file: {str(e)}"


@dataclass
class FileDownloadTool(FunctionTool):
    name: str = "astrbot_download_file"
    description: str = (
        "Transfer a file FROM the sandbox OUT to the host and optionally send it "
        "to the user. Use this ONLY when the user asks to retrieve/export a file "
        "that was created or modified inside the sandbox."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "remote_path": {
                    "type": "string",
                    "description": "Path of the file inside the sandbox to copy out to the host.",
                },
                "also_send_to_user": {
                    "type": "boolean",
                    "description": "Whether to also send the downloaded file to the user via message. Defaults to true.",
                },
            },
            "required": ["remote_path"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        remote_path: str,
        also_send_to_user: bool = True,
    ) -> ToolExecResult:
        if permission_error := check_admin_permission(context, "File upload/download"):
            return permission_error
        try:
            name = _remote_basename(remote_path) or os.path.basename(remote_path)

            local_path = os.path.join(
                get_astrbot_temp_path(), f"sandbox_{uuid.uuid4().hex[:4]}_{name}"
            )

            # Download file from sandbox
            # Only the tool chooses the temporary delivery destination.
            computer = await bind_computer_for_context(context)
            await computer.download_file(remote_path, local_path)
            logger.info(f"File {remote_path} downloaded from sandbox to {local_path}")

            if also_send_to_user:
                try:
                    name = _remote_basename(remote_path) or os.path.basename(local_path)
                    if Path(local_path).suffix.lower() in _IMAGE_FILE_SUFFIXES:
                        message_component = Image.fromFileSystem(local_path)
                        sent_as = "image"
                    else:
                        message_component = File(name=name, file=local_path)
                        sent_as = "file"
                    message = MessageChain(chain=[message_component])
                    if not prepare_tool_output(context.context, message):
                        return (
                            f"File downloaded successfully to {local_path} and prepared "
                            f"as {sent_as} for caller delivery. It has not been sent."
                        )
                    await context.context.event.send(message)
                except Exception as e:
                    logger.error(f"Error sending file message: {e}")
                    return (
                        f"File downloaded successfully to {local_path} "
                        f"but sending to user failed: {e}"
                    )

                # remove
                # try:
                #     os.remove(local_path)
                # except Exception as e:
                #     logger.error(f"Error removing temp file {local_path}: {e}")

                return (
                    f"File downloaded successfully to {local_path} "
                    f"and sent to user as {sent_as}."
                )

            return f"File downloaded successfully to {local_path}"
        except Exception as e:
            logger.error(f"Error downloading file {remote_path}: {e}")
            return f"Error downloading file: {str(e)}"
