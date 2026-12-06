from typing import Protocol, TypedDict

class EchoResult(TypedDict):
    text: str
    length: int

class EchoService(Protocol):
    async def echo(self, *, text: str) -> EchoResult: ...
