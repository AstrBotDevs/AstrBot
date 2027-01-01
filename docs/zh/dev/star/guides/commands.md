# 指令

<!--@include: ../../_shared/commands.md#commands-->

从 `astrbot.api.event` 导入 `filter`，以便使用 `@filter.command` 等装饰器。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star


class HelloPlugin(Star):
    @filter.command("hello")
    async def hello(self, event: AstrMessageEvent):
        yield event.plain_result(f"Hello, {event.get_sender_name()}!")
```

普通指令名不能包含空格，多级指令请使用指令组。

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

v3.4.28 后，指令和指令组都支持 `alias`。

<!--@include: ../../_shared/commands.md#groups-->

只发送 `/math` 时，AstrBot 会展示组内的指令树。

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

::: details 查看指令组的运行效果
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

<span id="管理员指令"></span>

<!--@include: ../../_shared/commands.md#filters-->

```python
@filter.permission_type(filter.PermissionType.ADMIN)
@filter.command("test")
async def test(self, event: AstrMessageEvent):
    yield event.plain_result("OK")
```

你也可以像[监听器](./listeners.md#filters)一样，给指令叠加消息类型和平台过滤器。所有条件都满足时才会执行。

同一条消息可能触发多个处理器，详见[优先级与事件传播](./listen-message-event.md#priority)。
