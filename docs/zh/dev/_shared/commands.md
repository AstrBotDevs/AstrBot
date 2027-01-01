<!-- #region commands -->
## 注册指令 {#register}

指令适合用户主动发起的操作。下面沿用[最小实例](./simple.md)里的项目。保留 `metadata.yaml`，用下面的代码替换 `main.py`，重载插件后发送 `/hello`。

示例中的 `/` 是唤醒前缀。如果你在 AstrBot 中修改过前缀，测试时记得换成自己的。注册指令时只写 `hello`。
<!-- #endregion commands -->

<!-- #region args -->
<span id="带参指令"></span>

## 带参指令 {#arguments}

后续示例只列出需要添加到 `HelloPlugin` 类里的方法。给方法参数添加类型注解，AstrBot 会把指令后的文字转换成对应类型。发送 `/add 3 4` 得到 `7`，省略第二个数时，`/add 3` 使用默认值 `2`，得到 `5`。

`bool` 参数接受 `true`、`yes`、`1` 和 `false`、`no`、`0`，字母大小写均可。参数缺失且没有默认值，或类型转换失败时，AstrBot 不会调用这个处理方法。
<!-- #endregion args -->

<!-- #region aliases -->
<span id="指令别名"></span>

## 指令别名 {#aliases}

下面的指令可通过 `/mathinfo` 和 `/mathhelp` 两种方式调用。
<!-- #endregion aliases -->

<!-- #region groups -->
<span id="指令组"></span>

## 指令组 {#groups}

将加减法放在同一个 `math` 组中。`/math add 3 4` 返回 `7`，`/math sub 3 4` 返回 `-1`。
<!-- #endregion groups -->

<!-- #region nested -->
### 嵌套指令组 {#nested}

指令组的函数体留空。用 `.command()` 声明子指令，用 `.group()` 继续嵌套。以下示例替换上面的整个 `math` 组，试试 `/math calc help`。
<!-- #endregion nested -->

<!-- #region filters -->
## 限制谁能使用指令 {#filters}

假如 `/test` 只供 AstrBot 管理员使用，可以给指令添加权限条件。这里的管理员指 AstrBot 中配置的管理员。
<!-- #endregion filters -->
