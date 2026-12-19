"""Browser and desktop controls resolved against the caller's current binding."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

if TYPE_CHECKING:
    from .components import BrowserComponent, GUIComponent
    from .computer import Computer


class _BrowserOptions(TypedDict, total=False):
    timeout: int
    description: str | None
    tags: str | None
    include_trace: bool


class _CommandOptions(_BrowserOptions, total=False):
    learn: bool


class _BatchOptions(_CommandOptions, total=False):
    stop_on_error: bool


class _SkillOptions(_BrowserOptions, total=False):
    stop_on_error: bool


@dataclass(frozen=True, slots=True)
class Browser:
    """Browser commands available on a computer with a browser component."""

    _computer: Computer

    async def _component(self) -> BrowserComponent:
        binding = await self._computer._execution("Using browser tools", "browser")
        browser = getattr(binding.provider, "browser", None)
        if browser is None:
            raise RuntimeError(
                "Current sandbox booter does not support browser capability. "
                "Please switch to shipyard_neo."
            )
        return browser

    async def open(self, url: str, *, timeout: int = 30) -> dict[str, Any]:
        """Navigate to a single URL using the provider's browser command.

        Args:
            url: Address to open as a single command argument.
            timeout: Maximum execution time in seconds.

        Returns:
            The provider's browser execution result.

        Raises:
            ValueError: The address is empty or looks like a command option.
        """
        url = url.strip()
        if not url or url.startswith("-") or any(c in url for c in "\r\n\x00"):
            raise ValueError("Expected a single browser URL.")
        return await self.exec(shlex.join(["open", url]), timeout=timeout)

    async def exec(
        self, cmd: str, **options: Unpack[_CommandOptions]
    ) -> dict[str, Any]:
        """Run a browser command with optional trace and learning metadata."""
        browser = await self._component()
        return await browser.exec(cmd=cmd, **options)

    async def exec_batch(
        self, commands: list[str], **options: Unpack[_BatchOptions]
    ) -> dict[str, Any]:
        """Run a sequence in one provider request with a shared timeout."""
        browser = await self._component()
        return await browser.exec_batch(commands=commands, **options)

    async def run_skill(
        self, skill_key: str, **options: Unpack[_SkillOptions]
    ) -> dict[str, Any]:
        """Replay a released browser skill on the current provider."""
        browser = await self._component()
        return await browser.run_skill(skill_key=skill_key, **options)


async def _gui(computer: Computer, operation: str, capability: str) -> GUIComponent:
    binding = await computer._execution(operation, capability)
    gui = getattr(binding.provider, "gui", None)
    if gui is None:
        raise RuntimeError(
            "Current sandbox booter does not support CUA GUI capability. "
            "Please switch sandbox booter to cua."
        )
    return gui


@dataclass(frozen=True, slots=True)
class Screen:
    """Desktop image capture."""

    _computer: Computer

    async def screenshot(self) -> dict[str, Any]:
        """Capture the desktop in memory without writing to the host filesystem."""
        gui = await _gui(self._computer, "Taking CUA screenshots", "screenshot")
        return await gui.screenshot()


@dataclass(frozen=True, slots=True)
class Mouse:
    """Desktop pointer input."""

    _computer: Computer

    async def click(self, x: int, y: int, button: str = "left") -> dict[str, Any]:
        """Click a button at the given desktop coordinates."""
        gui = await _gui(self._computer, "Using CUA mouse", "mouse")
        return await gui.click(x, y, button=button)


@dataclass(frozen=True, slots=True)
class Keyboard:
    """Desktop keyboard input."""

    _computer: Computer

    async def type_text(self, text: str) -> dict[str, Any]:
        """Type text into the focused desktop control."""
        gui = await _gui(self._computer, "Using CUA keyboard", "keyboard")
        return await gui.type_text(text)

    async def press_key(self, key: str) -> dict[str, Any]:
        """Send a single key using the provider's key names."""
        gui = await _gui(self._computer, "Using CUA keyboard", "keyboard")
        return await gui.press_key(key)
