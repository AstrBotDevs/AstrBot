# Publish a plugin

<!--@include: ../_shared/plugin-publish.md#prepare-->

Check SDK support on your target AstrBot instance and in the marketplace. List the Core and SDK versions you tested in the README. Explain each [requested permission](./guides/plugin-metadata.md#capabilities) and verify the plugin can start without optional grants.

Check the module and class in `runtime.entrypoint`. If the plugin uses third-party packages, include the `requirements.txt` or `pyproject.toml` file that declares its [Python dependencies](./plugin-new.md#python-dependencies).

<!--@include: ../_shared/plugin-publish.md#submit-->
