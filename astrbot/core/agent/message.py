# Inspired by MoonshotAI/kosong, credits to MoonshotAI/kosong authors for the original implementation.
# License: Apache License 2.0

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
                    cas_orig = cast(dict[str, Any], value).get("_cas_original_path")
                    if (
                        isinstance(cas_orig, str)
                        and cas_orig
                        and hasattr(part, "_cas_original_path")
                    ):
                        part._cas_original_path = cas_orig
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
    _cas_original_path: str | None = PrivateAttr(default=None)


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
        messages.append(message)

    return messages


def dump_messages(
    messages: list[Message],
    *,
    include_temporary: bool = False,
    include_cas_source: bool = False,
) -> list[dict]:
    """Serialize working messages with turn boundaries and optional exclusions.

    Args:
        messages: Runtime working messages.
        include_temporary: Preserve exclusion markers for the event journal.
        include_cas_source: Attach internal original-file references on image parts
            so history CAS offloading can archive true lossless original bytes.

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
        if isinstance(message.content, list):
            parts_out: list[dict[str, Any]] = []
            for part in message.content:
                if not include_temporary and getattr(part, "_no_save", False):
                    continue
                part_data = (
                    part.model_dump_for_context()
                    if include_temporary
                    else part.model_dump()
                )
                if include_cas_source and not getattr(part, "_no_save", False):
                    cas_orig = getattr(part, "_cas_original_path", None)
                    if isinstance(cas_orig, str) and cas_orig:
                        part_data["_cas_original_path"] = cas_orig
                parts_out.append(part_data)
            message_data["content"] = parts_out
        dumped.append(message_data)
    return dumped
