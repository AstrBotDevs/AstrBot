# Commands

<!--@include: ../../_shared/commands.md#commands-->

```python
from astrbot_plugin import MessageEvent, Star, on


class HelloPlugin(Star):
    @on.command("hello")
    async def hello(self, event: MessageEvent):
        return event.plain_result(f"Hello, {event.message.sender.name}!")
```

Keep `main:HelloPlugin` as the entry point in [`metadata.yaml`](./plugin-metadata.md). Explicit commands do not need `message.receive`.

The first argument of `@on.command` is the command path. Set `description` for help text or let it default to the method docstring. The optional `id` defaults to the method name and must be unique within the plugin. Use one entry decorator per method.

<!--@include: ../../_shared/commands.md#args-->

```python
@on.command("add")
async def add(self, event: MessageEvent, a: int, b: int = 2):
    return event.plain_result(str(a + b))
```

AstrBot converts arguments based on their type annotations. It supports `str`, `int`, `float` and `bool`. If conversion fails, the handler does not run. When you need the event, place `event: MessageEvent` immediately after `self`. Even when the user invokes an alias, `event.command.path` holds the registered path and `event.command.arguments` includes converted values and defaults.

<!--@include: ../../_shared/commands.md#aliases-->

```python
@on.command("mathinfo", aliases=("mathhelp",))
async def help_command(self, event: MessageEvent):
    return event.plain_result("Use add or sub with two numbers.")
```

<!--@include: ../../_shared/commands.md#groups-->

Use spaces in `@on.command` to register a multi-word command. Aliases must include the same parent path, as in `math plus`.

```python
@on.command("math add", aliases=("math plus",))
async def math_add(self, event: MessageEvent, left: int, right: int = 2):
    return event.plain_result(str(left + right))


@on.command("math sub")
async def math_sub(self, event: MessageEvent, left: int, right: int):
    return event.plain_result(str(left - right))
```

Send `/math add 3` to get `5` or `/math plus 3 4` to get `7`.

If your SDK provides `@on.command_group`, you can also declare a group explicitly. This supports a command tree on `/math` and filters for the whole group. If `on` has no `command_group` attribute, use the multi-word commands above. Choose one approach to avoid registering the same path twice.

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

For multi-word commands, decorate the handler with `@on.command("math calc help")`. The example below uses `@on.command_group` on SDK versions that support it.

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

Use single-word names and aliases at each level. A subcommand must satisfy its own filters and those of all parent groups.

<span id="admin-commands"></span>

<!--@include: ../../_shared/commands.md#filters-->

```python
from astrbot_plugin.events import SenderRole


@on.command("test", roles={SenderRole.ADMIN})
async def test(self, event: MessageEvent):
    return event.plain_result("OK")
```

Place the `SenderRole` import at the top of the file. The [`message_types`, `platforms` and `roles` filters](./listeners.md#filters) also work on `@on.command`. Only message listeners accept `regex`.

If several handlers match, see [priority and propagation](./listen-message-event.md#priority).
