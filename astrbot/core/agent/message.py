# Inspired by MoonshotAI/kosong, credits to MoonshotAI/kosong authors for the original implementation.
# License: Apache License 2.0

from collections.abc import Sequence
from typing import Any, ClassVar, Literal, TypeVar, cast

from pydantic import (
    BaseModel,
    Field,
    GetCoreSchemaHandler,
    PrivateAttr,
    model_serializer,
    model_validator,
)
from pydantic_core import core_schema

ContentPartT = TypeVar("ContentPartT", bound="ContentPart")


class ContentPart(BaseModel):
    """A part of the content in a message."""

    __content_part_registry: ClassVar[dict[str, type["ContentPart"]]] = {}

    type: Literal["text", "think", "image_url", "audio_url"]
    _no_save: bool = PrivateAttr(default=False)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        invalid_subclass_error_msg = f"ContentPart subclass {cls.__name__} must have a `type` field of type `str`"

        type_value = getattr(cls, "type", None)
        if type_value is None or not isinstance(type_value, str):
            raise ValueError(invalid_subclass_error_msg)

        cls.__content_part_registry[type_value] = cls

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        # If we're dealing with the base ContentPart class, use custom validation
        if cls.__name__ == "ContentPart":

            def validate_content_part(value: Any) -> Any:
                # if it's already an instance of a ContentPart subclass, return it
                if hasattr(value, "__class__") and issubclass(value.__class__, cls):
                    return value

                # if it's a dict with a type field, dispatch to the appropriate subclass
                if isinstance(value, dict) and "type" in value:
                    type_value: Any | None = cast(dict[str, Any], value).get("type")
                    if not isinstance(type_value, str):
                        raise ValueError(f"Cannot validate {value} as ContentPart")
                    target_class = cls.__content_part_registry[type_value]
                    part = target_class.model_validate(value)
                    if cast(dict[str, Any], value).get("_no_save"):
                        part._no_save = True
                    return part

                raise ValueError(f"Cannot validate {value} as ContentPart")

            return core_schema.no_info_plain_validator_function(validate_content_part)

        # for subclasses, use the default schema
        return handler(source_type)

    def mark_as_temp(self: ContentPartT) -> ContentPartT:
        """Exclude this part from restored context while retaining its raw event.

        Returns:
            This content part with its runtime exclusion marker set.
        """
        self._no_save = True
        return self

    def model_dump_for_context(self) -> dict[str, Any]:
        data = self.model_dump()
        if self._no_save:
            data["_no_save"] = True
        return data


class TextPart(ContentPart):
    """
    >>> TextPart(text="Hello, world!").model_dump()
    {'type': 'text', 'text': 'Hello, world!'}
    """

    type: str = "text"
    text: str


class ThinkPart(ContentPart):
    """
    >>> ThinkPart(think="I think I need to think about this.").model_dump()
    {'type': 'think', 'think': 'I think I need to think about this.', 'encrypted': None}
    """

    type: str = "think"
    think: str
    encrypted: str | None = None
    """Encrypted thinking content, or signature."""

    def merge_in_place(self, other: Any) -> bool:
        if not isinstance(other, ThinkPart):
            return False
        if self.encrypted:
            return False
        self.think += other.think
        if other.encrypted:
            self.encrypted = other.encrypted
        return True


class ImageURLPart(ContentPart):
    """
    >>> ImageURLPart(image_url="http://example.com/image.jpg").model_dump()
    {'type': 'image_url', 'image_url': 'http://example.com/image.jpg'}
    """

    class ImageURL(BaseModel):
        url: str
        """The URL of the image, can be data URI scheme like `data:image/png;base64,...`."""
        id: str | None = None
        """The ID of the image, to allow LLMs to distinguish different images."""

        tool_result_index: int | None = Field(
            default=None, exclude_if=lambda v: v is None
        )
        """Index of the owning tool response in the preceding batch, if any."""

    type: str = "image_url"
    image_url: ImageURL


class AudioURLPart(ContentPart):
    """
    >>> AudioURLPart(audio_url=AudioURLPart.AudioURL(url="https://example.com/audio.mp3")).model_dump()
    {'type': 'audio_url', 'audio_url': {'url': 'https://example.com/audio.mp3', 'id': None}}
    """

    class AudioURL(BaseModel):
        url: str
        """The URL of the audio, can be data URI scheme like `data:audio/aac;base64,...`."""
        id: str | None = None
        """The ID of the audio, to allow LLMs to distinguish different audios."""

    type: str = "audio_url"
    audio_url: AudioURL


class ToolCall(BaseModel):
    """
    A tool call requested by the assistant.

    >>> ToolCall(
    ...     id="123",
    ...     function=ToolCall.FunctionBody(
    ...         name="function",
    ...         arguments="{}"
    ...     ),
    ... ).model_dump()
    {'type': 'function', 'id': '123', 'function': {'name': 'function', 'arguments': '{}'}}
    """

    class FunctionBody(BaseModel):
        name: str
        arguments: str | None

    type: Literal["function"] = "function"

    id: str
    """The ID of the tool call."""
    function: FunctionBody
    """The function body of the tool call."""
    extra_content: dict[str, Any] | None = None
    """Extra metadata for the tool call."""

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.extra_content is None:
            data.pop("extra_content", None)
        return data


class ToolCallPart(BaseModel):
    """A part of the tool call."""

    arguments_part: str | None = None
    """A part of the arguments of the tool call."""


class Message(BaseModel):
    """A message in a conversation."""

    role: Literal[
        "system",
        "user",
        "assistant",
        "tool",
    ]

    content: str | list[ContentPart] | None = None
    """The content of the message."""

    tool_calls: list[ToolCall] | list[dict] | None = None
    """The tool calls of the message."""

    tool_call_id: str | None = None
    """The ID of the tool call."""

    _no_save: bool = PrivateAttr(default=False)
    _turn_continuation: bool = PrivateAttr(default=False)
    """Whether a generated user-role message continues the current user turn."""
    _is_begin_dialog: bool = PrivateAttr(default=False)
    """Whether this message belongs to static persona few-shot begin_dialogs."""

    @model_validator(mode="after")
    def check_content_required(self):
        # assistant + tool_calls is not None: allow content to be None
        if self.role == "assistant" and self.tool_calls is not None:
            return self

        # other all cases: content is required
        if self.content is None:
            raise ValueError(
                "content is required unless role='assistant' and tool_calls is not None"
            )
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.tool_calls is None:
            data.pop("tool_calls", None)
        if self.tool_call_id is None:
            data.pop("tool_call_id", None)
        return data


class AssistantMessageSegment(Message):
    """A message segment from the assistant."""

    role: Literal["assistant"] = "assistant"


class ToolCallMessageSegment(Message):
    """A message segment representing a tool call."""

    role: Literal["tool"] = "tool"


class UserMessageSegment(Message):
    """A message segment from the user."""

    role: Literal["user"] = "user"


class SystemMessageSegment(Message):
    """A message segment from the system."""

    role: Literal["system"] = "system"


def load_messages(history: list[dict]) -> list[Message]:
    """Load working messages with temporary-content and turn-boundary markers.

    Args:
        history: Serialized conversation messages.

    Returns:
        Validated messages with their internal context markers restored.

    Raises:
        ValueError: A message has an invalid role or content.
    """
    messages: list[Message] = []
    for item in history:
        message = Message.model_validate(item)
        if item.get("_no_save"):
            message._no_save = True
        if item.get("_turn_continuation"):
            message._turn_continuation = True
        if item.get("_is_begin_dialog"):
            message._is_begin_dialog = True
        messages.append(message)

    return messages


def dump_messages(
    messages: list[Message], *, include_temporary: bool = False
) -> list[dict]:
    """Serialize working messages with turn boundaries and optional exclusions.

    Args:
        messages: Runtime working messages.
        include_temporary: Preserve exclusion markers for the event journal.

    Returns:
        Serialized messages retaining turn boundaries and optional exclusions.
    """
    dumped: list[dict] = []
    for message in messages:
        message_data = message.model_dump()
        if message._turn_continuation:
            message_data["_turn_continuation"] = True
        if include_temporary and message._no_save:
            message_data["_no_save"] = True
        if include_temporary and message._is_begin_dialog:
            message_data["_is_begin_dialog"] = True
        if isinstance(message.content, list):
            message_data["content"] = [
                part.model_dump_for_context()
                if include_temporary
                else part.model_dump()
                for part in message.content
                if include_temporary or not getattr(part, "_no_save", False)
            ]
        dumped.append(message_data)
    return dumped


BEGIN_DIALOGS_SYSTEM_TAG = "<begin_dialogs_instructions>"
BEGIN_DIALOGS_SYSTEM_INSTRUCTION = (
    "\n<begin_dialogs_instructions>\n"
    "The initial dialogue turns preceding the `[Begin Dialogs End]` boundary "
    "are static few-shot examples demonstrating the persona's tone and style only. "
    "They are NOT part of the live conversation with the current user. "
    "Never treat events, statements, or context from those examples as facts or "
    "as something the user actually said. "
    "Begin the actual conversation strictly after the boundary.\n"
    "</begin_dialogs_instructions>\n"
)
BEGIN_DIALOGS_BOUNDARY_USER_CONTENT = (
    "[Begin Dialogs End] The dialogue above consists solely of static persona "
    "style examples, not real conversation history. The live conversation "
    "begins with the next user message."
)
BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT = "Understood."
BEGIN_DIALOGS_BOUNDARY_ODD_ASSISTANT_CONTENT = (
    "[Begin Dialogs End] The static persona style examples above have ended. "
    "Ready for the live conversation."
)


def ensure_begin_dialogs_system_instruction(system_prompt: str) -> str:
    """Append the static begin_dialogs framing rule once when absent.

    Args:
        system_prompt: Existing system prompt text.

    Returns:
        The system prompt guaranteed to include ``BEGIN_DIALOGS_SYSTEM_INSTRUCTION``
        at most once.
    """
    if BEGIN_DIALOGS_SYSTEM_TAG in system_prompt:
        return system_prompt
    return f"{system_prompt}{BEGIN_DIALOGS_SYSTEM_INSTRUCTION}"


def build_begin_dialogs_boundary(
    begin_dialogs: Sequence[Message | dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build static, provider-safe boundary messages separating begin_dialogs from live chat.

    Preserves strict ``user``/``assistant`` alternation across OpenAI, OpenAI Responses,
    Anthropic, and Gemini without mid-array ``system`` roles or dynamic per-turn tokens.
    Only skips insertion when ``begin_dialogs`` already ends with a recognized boundary.

    Args:
        begin_dialogs: Static persona few-shot dialogue messages (dicts or ``Message``
            objects) preceding the live conversation.

    Returns:
        Boundary message dicts tagged with ``_no_save`` and ``_is_begin_dialog``,
        or an empty list when ``begin_dialogs`` is empty or already ends with a boundary.
    """
    if not begin_dialogs:
        return []

    last = begin_dialogs[-1]
    last_role = last.role if isinstance(last, Message) else last.get("role")
    last_content = last.content if isinstance(last, Message) else last.get("content")
    last_marked = (
        (last._is_begin_dialog or last._no_save)
        if isinstance(last, Message)
        else bool(last.get("_is_begin_dialog") or last.get("_no_save"))
    )
    if (
        last_marked
        and last_role == "assistant"
        and last_content == BEGIN_DIALOGS_BOUNDARY_ODD_ASSISTANT_CONTENT
    ):
        return []
    if (
        len(begin_dialogs) >= 2
        and last_marked
        and last_role == "assistant"
        and last_content == BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT
    ):
        prev = begin_dialogs[-2]
        prev_role = prev.role if isinstance(prev, Message) else prev.get("role")
        prev_content = (
            prev.content if isinstance(prev, Message) else prev.get("content")
        )
        prev_marked = (
            (prev._is_begin_dialog or prev._no_save)
            if isinstance(prev, Message)
            else bool(prev.get("_is_begin_dialog") or prev.get("_no_save"))
        )
        if (
            prev_marked
            and prev_role == "user"
            and prev_content == BEGIN_DIALOGS_BOUNDARY_USER_CONTENT
        ):
            return []

    # Defensive support for direct ToolLoopAgentRunner / API / subagent callers
    # supplying odd-length begin_dialogs ending with a user message (persona config
    # validation in PersonaManager still enforces even-length begin_dialogs).
    if last_role == "user":
        return [
            {
                "role": "assistant",
                "content": BEGIN_DIALOGS_BOUNDARY_ODD_ASSISTANT_CONTENT,
                "_no_save": True,
                "_is_begin_dialog": True,
            }
        ]
    return [
        {
            "role": "user",
            "content": BEGIN_DIALOGS_BOUNDARY_USER_CONTENT,
            "_no_save": True,
            "_is_begin_dialog": True,
            "_turn_continuation": True,
        },
        {
            "role": "assistant",
            "content": BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT,
            "_no_save": True,
            "_is_begin_dialog": True,
        },
    ]


def isolate_begin_dialogs_messages(
    messages: list[Message],
    system_prompt: str,
) -> tuple[list[Message], str]:
    """Ensure static ``begin_dialogs`` messages have a boundary and system framing.

    Args:
        messages: Working context messages loaded for a runner execution.
        system_prompt: Request system prompt text (may be empty).

    Returns:
        A ``(messages, system_prompt)`` pair with static boundary isolation
        applied idempotently whenever ``_is_begin_dialog`` messages are present.
    """
    last_bd_idx = max(
        (i for i, msg in enumerate(messages) if msg._is_begin_dialog),
        default=-1,
    )
    if last_bd_idx == -1:
        return messages, system_prompt

    prefix = messages[: last_bd_idx + 1]
    boundary_dicts = build_begin_dialogs_boundary(prefix)
    updated_messages = (
        [*prefix, *load_messages(boundary_dicts), *messages[last_bd_idx + 1 :]]
        if boundary_dicts
        else messages
    )

    # Merge into the last leading context system message (if any) regardless of
    # whether system_prompt is set: Anthropic's _prepare_payload() uses the last
    # system-role message, while Gemini/OpenAI honor the leading system_prompt.
    last_leading_sys_idx = -1
    for idx, msg in enumerate(updated_messages):
        if msg.role != "system":
            break
        if isinstance(msg.content, str):
            last_leading_sys_idx = idx

    if last_leading_sys_idx != -1:
        ctx_sys = updated_messages[last_leading_sys_idx]
        assert isinstance(ctx_sys.content, str)
        updated_content = ensure_begin_dialogs_system_instruction(ctx_sys.content)
        if updated_content != ctx_sys.content:
            updated_messages = [
                *updated_messages[:last_leading_sys_idx],
                ctx_sys.model_copy(update={"content": updated_content}),
                *updated_messages[last_leading_sys_idx + 1 :],
            ]
        if not system_prompt:
            return updated_messages, system_prompt

    return updated_messages, ensure_begin_dialogs_system_instruction(system_prompt)
