# pyright: reportMissingModuleSource=false
from typing import TYPE_CHECKING, cast

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star
from astrbot.core.star.filter.command import GreedyStr

if TYPE_CHECKING:
    from plugin.astrbot.service_demo_provider.echo import EchoService


class EchoConsumer(Star):
    @filter.command("service_echo")
    async def service_echo(self, event: AstrMessageEvent, text: GreedyStr) -> None:
        """Reply using the echo plugin's public service.

        Args:
            event: Incoming chat command event.
            text: Text following the command.
        """
        try:
            service = cast(
                "EchoService",
                await self.context.service.require(
                    "astrbot/service_demo_provider:echo"
                ),
            )
            result = await service.echo(text=text)
        except ServiceUnavailableError:
            await event.send(event.plain_result("Echo service is unavailable."))
        else:
            await event.send(
                event.plain_result(f"{result['text']} ({result['length']})")
            )
