# Commands

<!--@include: ../../_shared/commands.md#commands-->

Import `filter` from `astrbot.api.event` for decorators such as `@filter.command`.

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent):
        yield event.plain_result(f"Hello, {event.get_sender_name()}!")
```

Use command groups for multiple levels. Single command names cannot contain spaces.

<!--@include: ../../_shared/commands.md#args-->

```python
@filter.command("add")
async def add(self, event: AstrMessageEvent, a: int, b: int = 2):
    yield event.plain_result(str(a + b))
```

<!--@include: ../../_shared/commands.md#aliases-->

```python
@filter.command("mathinfo", alias={"mathhelp"})
async def help_command(self, event: AstrMessageEvent):
    yield event.plain_result("Use add or sub with two numbers.")
```

Commands and groups support `alias` since v3.4.28.

<!--@include: ../../_shared/commands.md#groups-->

Send just `/math` to display the command tree.

```python
@filter.command_group("math")
def math():
    pass


@math.command("add")
async def add_numbers(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(str(a + b))


@math.command("sub")
async def subtract(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(str(a - b))
```

::: details View command group examples
![image](https://files.astrbot.app/docs/source/images/plugin/image-1.png)

![image](https://files.astrbot.app/docs/source/images/plugin/898a169ae7ed0478f41c0a7d14cb4d64.png)

![image](https://files.astrbot.app/docs/source/images/plugin/image-2.png)
:::

<!--@include: ../../_shared/commands.md#nested-->

```python
@filter.command_group("math")
def math():
    pass


@math.group("calc")
def calc():
    pass


@calc.command("add")
async def add_numbers(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(str(a + b))


@calc.command("sub")
async def subtract(self, event: AstrMessageEvent, a: int, b: int):
    yield event.plain_result(str(a - b))


@calc.command("help")
async def calc_help(self, event: AstrMessageEvent):
    yield event.plain_result("Use add or sub with two numbers.")
```

<span id="admin-commands"></span>

<!--@include: ../../_shared/commands.md#filters-->

```python
@filter.permission_type(filter.PermissionType.ADMIN)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    yield event.plain_result("OK")
```

As with [listeners](./listeners.md#filters), you can also filter commands by message type and platform. All conditions must match.

If several handlers match, see [priority and propagation](./listen-message-event.md#priority).
