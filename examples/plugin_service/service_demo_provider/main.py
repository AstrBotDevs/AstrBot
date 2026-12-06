from __future__ import annotations

from typing import TYPE_CHECKING

from astrbot.api.star import Star

if TYPE_CHECKING:
    from contract.echo import EchoResult, EchoService


class EchoImplementation:
    async def echo(self, *, text: str) -> EchoResult:
        """Return text and its character count.

        Args:
            text: Text to echo.

        Returns:
            The original text and its length.
        """
        return {"text": text, "length": len(text)}

    async def internal_method(self) -> None:
        """Demonstrate a method outside the published service interface."""


class EchoProvider(Star):
    async def initialize(self) -> None:
        """Register the echo service for other plugins."""
        implementation: EchoService = EchoImplementation()
        self.context.service.provide("echo", implementation)
