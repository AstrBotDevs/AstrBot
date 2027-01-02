<!-- #region intro -->
Extend the [first plugin](../plugin-new.md#plugin-metadata) so that `/hello` accepts an optional name. Keep `metadata.yaml` and replace `main.py` with the following code.
<!-- #endregion intro -->

<!-- #region verify -->
Send both commands to test the explicit argument and the default.

| Input | Expected reply |
| --- | --- |
| `/hello Moon` | `Hello, Moon!` |
| `/hello` | The greeting uses the sender's nickname. For Sky, the reply is `Hello, Sky!`. |

## How the command runs {#command}
<!-- #endregion verify -->
