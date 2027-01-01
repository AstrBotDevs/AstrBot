<!-- #region commands -->
## Register a command {#register}

Commands let users explicitly request an action. Start with the [minimal example](./simple.md), keep `metadata.yaml` and replace `main.py` with the code below. Reload the plugin and send `/hello`.

The examples use `/` as the wake prefix. If you configured a different prefix, use it when testing. Register only the name `hello`.
<!-- #endregion commands -->

<!-- #region args -->
<span id="commands-with-parameters"></span>

## Commands with parameters {#arguments}

Add the following methods inside `HelloPlugin`. AstrBot converts arguments according to the handler’s type annotations. Send `/add 3 4` to get `7`. With `/add 3`, the second argument defaults to `2` and the reply is `5`.

A `bool` argument accepts `true`, `yes`, `1` and `false`, `no`, `0`, case-insensitively. AstrBot skips the handler if a required argument is missing or conversion fails.
<!-- #endregion args -->

<!-- #region aliases -->
<span id="command-aliases"></span>

## Command aliases {#aliases}

The following command responds to both `/mathinfo` and `/mathhelp`.
<!-- #endregion aliases -->

<!-- #region groups -->
<span id="command-groups"></span>

## Command groups {#groups}

Group addition and subtraction under `math`. Send `/math add 3 4` to get `7` or `/math sub 3 4` to get `-1`.
<!-- #endregion groups -->

<!-- #region nested -->
### Nested groups {#nested}

Leave the group body empty. Use `.command()` for a subcommand and `.group()` for a subgroup. Replace the entire `math` group above with this version and try `/math calc help`.
<!-- #endregion nested -->

<!-- #region filters -->
## Restrict access to a command {#filters}

If only AstrBot administrators should run `/test`, add a role check to the command. This checks the administrator list configured in AstrBot.
<!-- #endregion filters -->
