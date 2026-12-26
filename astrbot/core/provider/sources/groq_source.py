from ..register import register_provider_adapter
from .openai_source import ProviderOpenAIOfficial


@register_provider_adapter(
    "groq_chat_completion", "Groq Chat Completion Provider Adapter"
)
class ProviderGroq(ProviderOpenAIOfficial):
    _default_reasoning_key: str = "reasoning"
    reasoning_key: str = "reasoning"

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        super().__init__(provider_config, provider_settings)

    def _finally_convert_payload(self, payloads: dict) -> None:
        """Groq rejects assistant history items that include reasoning_content."""
        super()._finally_convert_payload(payloads)
        for message in payloads.get("messages", []):
            if message.get("role") == "assistant":
                message.pop(self.reasoning_key, None)
                message.pop("reasoning_content", None)
                message.pop("reasoning", None)
