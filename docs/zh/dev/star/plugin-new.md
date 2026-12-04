---
outline: deep
---

# AstrBot 插件开发指南 🌠

欢迎来到 AstrBot 插件开发指南！本章节将引导您如何开发 AstrBot 插件。在我们开始之前，希望你能具备以下基础知识：

1. 有一定的 Python 编程经验。
2. 有一定的 Git、GitHub 使用经验。

欢迎加入我们的开发者专用 QQ 群: `1039761811`。

## 环境准备

### 获取插件模板

1. 打开 AstrBot 插件模板: [helloworld](https://github.com/Soulter/helloworld)
2. 点击右上角的 `Use this template`
3. 然后点击 `Create new repository`。
4. 在 `Repository name` 处填写您的插件名。插件名格式:
   - 推荐以 `astrbot_plugin_` 开头；
   - 不能包含空格；
   - 保持全部字母小写；
   - 尽量简短。
5. 点击右下角的 `Create repository`。

### 克隆项目到本地

克隆 AstrBot 项目本体和刚刚创建的插件仓库到本地。

```bash
git clone https://github.com/AstrBotDevs/AstrBot
mkdir -p AstrBot/data/plugins
cd AstrBot/data/plugins
git clone 插件仓库地址
```

然后，使用 `VSCode` 打开 `AstrBot` 项目。找到 `data/plugins/<你的插件名字>` 目录。

更新 `metadata.yaml` 文件，填写插件的元数据信息。

> [!WARNING]
> 请务必修改此文件，AstrBot 识别插件元数据依赖于 `metadata.yaml` 文件。

### 设置插件 Logo（可选）

可以在插件目录下添加 `logo.png` 文件作为插件的 Logo。请保持长宽比为 1:1，推荐尺寸为 256x256。

![插件 logo 示例](https://files.astrbot.app/docs/source/images/plugin/plugin_logo.png)

### 插件展示名（可选）

可以修改(或添加) `metadata.yaml` 文件中的 `display_name` 字段，作为插件在插件市场等场景中的展示名，以方便用户阅读。

插件展示名和描述支持按 WebUI 语言显示，详见[插件国际化](./guides/plugin-i18n.md)。

### 插件短描述（可选）

你可以在 `metadata.yaml` 中新增 `short_desc` 字段，作为插件市场卡片上的短描述。它适合写成一句简短介绍；如果没有提供，卡片会回退显示 `desc`。

```yaml
short_desc: 一句话介绍你的插件。
```

### 随插件提供 Skills（可选）

插件可以在自己的目录下提供 `skills/` 文件夹。AstrBot 加载插件后会自动把其中合法的 Skill 纳入 Skill Manager，来源会显示为对应插件。

推荐一个插件包含多个 Skill 时使用以下结构：

```text
your_plugin/
  metadata.yaml
  main.py
  skills/
    web-search-helper/
      SKILL.md
    report-writer/
      SKILL.md
```

如果 `skills/` 本身就是一个 Skill，也可以直接放置：

```text
your_plugin/
  skills/
    SKILL.md
```

这种情况下 Skill 名称会使用插件目录名。插件提供的 Skill 由插件管理，在 WebUI 的 `插件 → 技能` 页面中作为只读来源展示；可以启用或禁用，但不能从本地 Skills 页面删除或编辑。插件卸载或更新后，对应 Skill 会随插件文件变化。

### 声明支持平台（Optional）

你可以在 `metadata.yaml` 中新增 `support_platforms` 字段（`list[str]`），声明插件支持的平台适配器。WebUI 插件页会展示该字段。

```yaml
support_platforms:
  - telegram
  - discord
```

`support_platforms` 中的值需要使用 `ADAPTER_NAME_2_TYPE` 的 key，目前支持：

- `aiocqhttp`
- `qq_official`
- `qq_official_webhook`
- `telegram`
- `wecom`
- `wecom_ai_bot`
- `lark`
- `dingtalk`
- `discord`
- `slack`
- `kook`
- `vocechat`
- `weixin_official_account`
- `weixin_oc`
- `satori`
- `misskey`
- `line`
- `matrix`
- `mattermost`

### 声明 AstrBot 版本范围（Optional）

你可以在 `metadata.yaml` 中新增 `astrbot_version` 字段，声明插件要求的 AstrBot 版本范围。格式与 `pyproject.toml` 依赖版本约束一致（PEP 440），且不要加 `v` 前缀。

```yaml
astrbot_version: ">=4.16,<5"
```

可选示例：

- `>=4.17.0`
- `>=4.16,<5`
- `~=4.17`

如果你只想声明最低版本，可以直接写：

- `>=4.17.0`

当当前 AstrBot 版本不满足该范围时，插件会被阻止加载并提示版本不兼容。
在 WebUI 安装插件时，你可以选择“无视警告，继续安装”来跳过这个检查。

### 推荐的插件市场分类

在插件根目录的 `metadata.yaml` 中，可以用可选的 `category` 字段指定插件的市场分类。按插件的主要用途选择一个分类 ID。例如，提供通用工具的插件可以这样填写：

```yaml
category: utility
```

市场索引收录这个值后，用户就可以按相应分类找到你的插件。[市场源分类格式](../plugin-market/2026-11-25.md#_4-1-市场分类)

| ID | 中文名称 | 适用插件 |
| --- | --- | --- |
| `utility` | 实用工具 | 通用小工具、生活信息查询 |
| `ai_context` | AI 对话 | 与修改模型上下文、对话有关的插件，如知识库、长期记忆、主动回复等。 |
| `entertainment` | 娱乐 | 泛娱乐、群内小游戏 |
| `game` | 游戏 | 连接外部游戏 |
| `media` | 媒体 | 图片、音频、视频的处理与生成 |
| `productivity` | 效率 | 待办、日程、笔记、个人工作流 |
| `integration` | 外部集成 | 第三方平台或服务集成 |
| `platform_adapter` | 平台适配器 | 接入消息平台或协议 |
| `provider_adapter` | 提供商适配器 | 接入模型、语音或向量服务 |
| `other` | 其他 | 市场源主动归入其他类的插件 |

### 调试插件

AstrBot 采用在运行时注入插件的机制。因此，在调试插件时，需要启动 AstrBot 本体。

您可以使用 AstrBot 的热重载功能简化开发流程。

插件的代码修改后，在 AstrBot WebUI 的 `插件` 页找到自己的插件，点击插件卡片上的刷新图标（`重载插件`）。

如果插件加载失败，在 `已安装` 页面找到标记为 `加载失败` 的插件卡片。修复后点击卡片上的刷新图标重载插件。

### 热重载的边界

重载做两件事：先调用插件的 `terminate()`，再从 `sys.modules` 里按**模块名**卸载旧代码、重新导入。记住这两条边界，可以少踩两个坑：「点了重载却没生效」和「重载后同一段逻辑跑了两份」。

**判据是模块名，不是文件路径。** 重载时，AstrBot 删掉 `sys.modules` 里所有名字以 `data.plugins.<插件目录>` 开头的模块（这个动作记在 DEBUG 级别：`Removed module <模块名>`），然后重新导入插件。所以决定「会不会重新执行」的是模块在 `sys.modules` 里的名字：

- `main.py` 和插件目录下的子包（`data.plugins.<插件目录>.utils.foo`）名字带前缀，重载即生效。
- 名字不带前缀的模块，**即使文件就在插件目录里，也不会重新执行**。最常见的是把插件目录（或它的上级）加进 `sys.path` 后 `import helper`：模块名只有 `helper`，重载看不见它。
- 反过来，名字恰好带前缀的模块即使文件在别处也会被卸载。这种情况少见，但它说明判据不是路径。

排查「重载了但代码没变」时，先看模块的真实身份：

```python
import your_module

logger.info(your_module.__name__, your_module.__file__)
```

`__name__` 不以 `data.plugins.<你的插件目录>` 开头 → 重载不会重新执行它，改完必须重启 AstrBot 进程。

**自动重载只认插件目录里的 `.py`。** `astrbot run --reload`（`-r`）用文件监听加 Python 过滤器：插件目录内的 `.py` 改动会触发重载；插件目录外的 `.py` 不会；`_conf_schema.json`、`skills/SKILL.md` 这类非 `.py` 文件也不会，改完要手动点重载。

**资源清理由 `terminate()` 负责，并且不要定义 `__del__`。** 重载会调用一次 `terminate()`，所以你在插件里发起的后台任务（`asyncio.create_task`、`aiohttp.ClientSession`、线程、定时器）都在这里取消或关闭；否则每重载一次就多留一份旧实例，表现为同一条消息被回复多次。

`__del__` 是已废弃的旧钩子，而且它**会顶掉 `terminate`**：插件类自己定义了 `__del__` 时，AstrBot 只调 `__del__`、跳过 `terminate`；而 `__del__` 是在 executor 里发起、**不等待**的，重载会直接接着加载新实例——旧清理可能还没跑完就和新实例重叠。所以插件类里不要写 `__del__`，清理只放在 `terminate()`。

### 插件依赖管理

目前 AstrBot 对插件的依赖管理使用 `pip` 自带的 `requirements.txt` 文件。如果你的插件需要依赖第三方库，请务必在插件目录下创建 `requirements.txt` 文件并写入所使用的依赖库，以防止用户在安装你的插件时出现依赖未找到(Module Not Found)的问题。

> `requirements.txt` 的完整格式可以参考 [pip 官方文档](https://pip.pypa.io/en/stable/reference/requirements-file-format/)。

## 开发原则

感谢您为 AstrBot 生态做出贡献，开发插件请遵守以下原则，这也是良好的编程习惯。

- 功能需经过测试。
- 需包含良好的注释。
- 持久化数据请存储于 `data` 目录下，而非插件自身目录，防止更新/重装插件时数据被覆盖。
- 良好的错误处理机制，不要让插件因一个错误而崩溃。
- 在进行提交前，请使用 [ruff](https://docs.astral.sh/ruff/) 工具格式化您的代码。
- 不要使用 `requests` 库来进行网络请求，可以使用 `aiohttp`, `httpx` 等异步网络请求库。
- 如果是对某个插件进行功能扩增，请优先给那个插件提交 PR 而不是单独再写一个插件（除非原插件作者已经停止维护）。
- 如果直接借鉴了其他项目的设计、功能创意或实现思路，请在 README 中清楚说明灵感来源并附上相关项目链接。
- 如果使用、修改或移植了其他项目的代码或资源，请遵守原项目的开源许可协议，并按协议要求保留版权及许可声明。
