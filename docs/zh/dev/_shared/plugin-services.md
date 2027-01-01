<!-- #region intro -->
同一个 AstrBot 实例中的插件可以通过 `self.context.service` 调用彼此提供的异步方法。下面创建两个插件，各有一份 `metadata.yaml` 和一个 `main.py`。商品目录插件提供查询服务，商店插件用 `/price tea` 指令查询茶的价格。

## 提供服务 {#provide-a-service}
<!-- #endregion intro -->

<!-- #region contract -->
### 定义契约 {#contract}

在 `astrbot_plugin_catalog/main.py` 中，用 `@service_contract("lookup")` 声明服务 ID。契约类直接继承 `Protocol`，并声明至少一个公开的异步方法。

**协议类及其所有公开方法都要写文档字符串（docstring）。** 在类上说明服务用途，在方法上说明行为、参数含义和返回值约定。调用方需要处理的异常或留意的副作用也应注明。发布类型存根时，在存根里保留这些文档字符串。

**契约方法的参数和返回值都必须可序列化。** 建议使用可用 JSON 表示的数据，例如字符串、数值、布尔值、`None`、列表和键为字符串的字典。复杂对象应先转换为普通数据。回调使用插件 ID 和服务 ID 登记，函数、绑定方法和服务句柄不能作为契约数据传递。

`service_id` 以小写英文字母开头，可包含小写字母和数字，片段之间用单个连字符分隔。`echo-me` 和 `echo-2` 都合法。给 `@service_contract` 传入 `echo_me` 或 `EchoMe` 等不合规的 ID 时会抛出 `ValueError`。

在插件启动时调用 `provide()`，传入协议类和实现实例组成的元组。这里由插件类本身实现 `price()`。也可以把实现放到单独的类中，在插件启动时传入该类的实例。
<!-- #endregion contract -->

<!-- #region consume -->
传多个元组可一次登记多个服务。注册表先校验这一批的全部条目，再统一登记。已有元组列表时，可用 `provide(*registrations)` 展开。

## 调用服务 {#call-a-service}

安装并启用服务提供方。常驻组件用 `attach()` 绑定依赖，指令等临时调用用 `require()` 获取句柄。两种方式都用插件 ID 和服务 ID 找到提供方。

| 参数 | 在哪里找 |
| --- | --- |
| `plugin_id` | 提供方 `metadata.yaml` 中的 `author` 和 `name`，转成小写后拼成 `author/name`。 |
| `service_id` | 提供方 `@service_contract(...)` 声明的 ID，例如 `lookup`。 |
<!-- #endregion consume -->

<!-- #region test -->
加载两个插件后，发送 `/price tea` 应收到 `3`。发送 `/price water` 会收到 `Unknown item.`。停用提供方后再试，调用方会回复 `Catalog unavailable.`。

## 处理服务重启和依赖 {#service-availability}

`require()` 默认最多等待 5 秒，`timeout=0` 表示只尝试一次。启动阶段不会等待服务上线。提供方重载后，旧句柄失效，所以指令每次都重新获取句柄，并同时捕获获取和调用时的 `ServiceUnavailableError`。`probe()` 的结果只反映检查当时的状态。
<!-- #endregion test -->

<!-- #region dependencies -->
### 声明提供方插件依赖（可选） {#dependencies}

如果商店插件必须依赖目录插件才能运行，请在商店插件的 [`metadata.yaml`](./plugin-metadata.md#dependencies) 顶层添加以下声明。键使用提供方的插件 ID，值使用加引号的 PEP 440 版本范围。

```yaml
dependencies:
  acme/astrbot_plugin_catalog: ">=1,<2"
```

版本范围由消费方根据实际兼容性选择。例如，如果所需契约从 `1.0` 开始提供，而目前只确认兼容 `1.x`，可以把 `>=1,<2` 作为参考。已确认兼容其他主版本时，也可以声明更宽的范围。

声明后，AstrBot 会先检查提供方是否启用并满足版本要求，再加载消费方。可降级的功能可以按需调用服务，并在服务不可用时提供替代行为。

### 绑定组件依赖 {#attach}

若希望服务恢复后自动获得新句柄，可以把商店插件的 `main.py` 换成下面的常驻组件示例。它会在目录服务就绪时读取茶的价格，在服务下线时清除缓存。
<!-- #endregion dependencies -->

<!-- #region types -->
- 每项依赖对应一个字段。所有字段注入后，框架调用可选的异步钩子 `on_services_ready()`。
- 任一依赖下线时，框架清除注入字段并调用可选的异步钩子 `on_services_lost()`。服务恢复后，框架注入新句柄并再次调用就绪钩子。
- 消费插件卸载时，框架解除挂载。后台任务可以在就绪钩子里启动，在失效钩子里停止。

### 类型提示和代码补全 {#type-hints}

提供方可以在 `contract/lookup/__init__.pyi` 中附带类型存根。消费方把它放在类型检查器的搜索路径中，例如 Pyright 的 `typings/catalog_contract/__init__.pyi`。

```python
from typing import Protocol


class Lookup(Protocol):
    """Look up prices in the catalog."""

    async def price(self, item: str) -> int | None:
        """Return the unit price for an item, or None for an unknown item."""
        ...
```

在 `TYPE_CHECKING` 中导入协议，再用它标注注入字段，或用 `cast()` 标注 `require()` 返回的句柄。

保持已发布的服务契约稳定。同一个插件主版本内，保留既有服务 ID，并让已有调用继续兼容。删除方法、新增必填参数或以不兼容的方式改变返回值结构时，应提升**提供方插件的主版本号**，并在更新说明里给出迁移方式。
<!-- #endregion types -->
