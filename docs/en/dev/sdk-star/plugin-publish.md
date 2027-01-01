# Publish a plugin

<!--@include: ../_shared/plugin-publish.md#prepare-->

Check SDK support on your target AstrBot instance and in the marketplace. List the Core and SDK versions you tested in the README. Explain each [requested permission](./guides/plugin-metadata.md#capabilities) and verify the plugin can start without optional grants.

Verify the module and class in `runtime.entrypoint`. List Python dependencies in `pyproject.toml`. For local installations a nonempty `project.dependencies` takes precedence over `requirements.txt`. The lists are never merged.

Preview the file list in the plugin directory and then build the ZIP. The `pack` command runs static checks first and writes the archive to `dist/` by default.

```sh
astr dev plugin pack --dry-run
astr dev plugin pack
```

<!--@include: ../_shared/plugin-publish.md#submit-->
