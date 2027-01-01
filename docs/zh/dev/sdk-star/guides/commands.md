# 指令

<!--@include: ../../_shared/commands.md#commands-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent):
        return event.plain_result(f"Hello, {event.message.sender.name}!")
```

保留 [`metadata.yaml`](./plugin-metadata.md) 中的 `main:HelloPlugin` 入口。显式指令无需 `message.receive` 权限。

`@on.command` 的第一个参数是指令路径。你可以用 `description` 写指令说明，省略时会读取方法的文档字符串。`id` 是插件内唯一的处理器标识，默认使用方法名。每个方法只使用一个入口装饰器。

<!--@include: ../../_shared/commands.md#args-->

```python
@on.command("add")
async def add(self, event: MessageEvent, a: int, b: int = 2):
    return event.plain_result(str(a + b))
```

AstrBot 根据类型注解转换业务参数，支持 `str`、`int`、`float` 和 `bool`。需要消息事件时，把 `event: MessageEvent` 写在 `self` 后面。即便通过别名调用，`event.command.path` 仍是注册路径，`event.command.arguments` 包含转换后的值和补齐的默认值。

<!--@include: ../../_shared/commands.md#aliases-->

```python
@on.command("mathinfo", aliases=("mathhelp",))
async def help_command(self, event: MessageEvent):
    return event.plain_result("Use add or sub with two numbers.")
```

<!--@include: ../../_shared/commands.md#groups-->

在 `@on.command` 中用空格分隔路径即可注册多词指令。别名要写出相同的父路径，例如 `math plus`。

```python
@on.command("math add", aliases=("math plus",))
async def math_add(self, event: MessageEvent, left: int, right: int = 2):
    return event.plain_result(str(left + right))


@on.command("math sub")
async def math_sub(self, event: MessageEvent, left: int, right: int):
    return event.plain_result(str(left - right))
```

发送 `/math add 3` 会得到 `5`。发送 `/math plus 3 4` 会得到 `7`。

如果你的 SDK 提供 `@on.command_group`，还可以显式声明一个指令组。这样，发送 `/math` 就能看到组内的指令树，也可以给整组设置过滤条件。如果导入后提示 `on` 没有 `command_group` 属性，使用上面的多词指令即可。两种写法选一种，避免重复注册相同的指令路径。

```python
@on.command_group("math")
def math():
    pass


@math.command("add")
async def add_numbers(self, event: MessageEvent, a: int, b: int):
    return event.plain_result(str(a + b))


@math.command("sub")
async def subtract(self, event: MessageEvent, a: int, b: int):
    return event.plain_result(str(a - b))
```

<!--@include: ../../_shared/commands.md#nested-->

如果沿用多词指令的写法，给对应的方法加上 `@on.command("math calc help")` 即可。下面演示支持 `@on.command_group` 时的写法。

```python
@on.command_group("math")
def math():
    pass


@math.group("calc")
def calc():
    pass


@calc.command("add")
async def add_numbers(self, event: MessageEvent, a: int, b: int):
    return event.plain_result(str(a + b))


@calc.command("sub")
async def subtract(self, event: MessageEvent, a: int, b: int):
    return event.plain_result(str(a - b))


@calc.command("help")
async def calc_help(self, event: MessageEvent):
    return event.plain_result("Use add or sub with two numbers.")
```

每一级的指令名和别名都只写当前一级，不含空格。子指令需要满足各级父组及自身的全部过滤条件。

<span id="管理员指令"></span>

<!--@include: ../../_shared/commands.md#filters-->

```python
from astrbot_plugin.events import SenderRole


@on.command("test", roles={SenderRole.ADMIN})
async def test(self, event: MessageEvent):
    return event.plain_result("OK")
```

把 `SenderRole` 的导入放在文件顶部。`@on.command` 也支持 [`message_types`、`platforms` 和 `roles`](./listeners.md#filters) 三种过滤条件。`regex` 只用于监听器。

同一条消息可能触发多个处理器，详见[优先级与事件传播](./listen-message-event.md#priority)。
