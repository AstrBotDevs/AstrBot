# Publishing Plugins to the Plugin Marketplace

After completing your plugin development, you can choose to publish it to the AstrBot Plugin Marketplace, allowing more users to benefit from your work.

AstrBot uses GitHub to host plugins, so you'll need to push your plugin code to the GitHub plugin repository you created earlier.

You can publish your plugin by visiting the [AstrBot Plugin Publish Page](https://cloud.astrbot.app/publish), You need to register an AstrBot Cloud account to publish plugins.

<!-- ![fill out the form](https://files.astrbot.app/docs/source/images/plugin-publish/image.png) -->

Here is a complete plugin metadata example (`metadata.yaml`) that the system will automatically parse:

```yaml
name: astrbot_plugin_example                 # Plugin identifier, English, unique
display_name: Plugin Display Name            # Plugin display name
# short_desc: A one-line summary of your plugin # (Optional) Short description for compact UI
desc: |                                     # Detailed plugin description
  Detailed description of your plugin's features, usage, etc.
  Supports multi-line text with Markdown formatting.
version: 1.0.0                               # Plugin version (follow semantic versioning)
author: your-name                           # Required, non-empty string. Keep it stable because author and name form the plugin ID.
repo: https://github.com/your-name/repo      # Plugin repository URL
# The detail page shows contributors in order and falls back to author if there are no valid entries.
# contributors:                             # (Optional) May include the plugin author and other contributors
#   - name: Alice                            # Required for each entry
#     contact:                               # Public email and HTTPS homepage are both optional
#       email: plugins@example.org
#       homepage: https://alice.example.org
#   - name: Bob
# links:                                    # (Optional) HTTPS project links
#   homepage: https://example.org/plugin
#   issues: https://github.com/your-name/repo/issues
#   documentation: https://example.org/docs
#   community: https://example.org/community
#   funding:                                # (Optional) One funding URL per platform
#     github: https://github.com/sponsors/your-name
#     afdian: https://afdian.com/a/your-name
#     open_collective: https://opencollective.com/your-project
#     buy_me_a_coffee: https://buymeacoffee.com/your-name
#     patreon: https://www.patreon.com/your-name
#     ko_fi: https://ko-fi.com/your-name
#     custom:                               # List of additional funding URLs
#       - https://example.org/support
# category: utility                          # (Optional) Marketplace category ID
# astrbot_version: ">=4.17.0"                # (Optional) AstrBot version range
# support_platforms:                         # (Optional) Supported platform adapter list
#   - aiocqhttp
#   - qq_official
# views:                                    # (Optional) Plugin view declarations
#   - name: dashboard                       # Matches views/dashboard/index.html
#     title: Plugin Dashboard               # WebUI sidebar label
# social_link: https://github.com/your-web   # (Optional) Your personal website, GitHub profile, etc.
# tags:                                      # (Optional) Tag list for marketplace search
  # - example
```

[Supported platform adapters](plugin-new.md#declare-supported-platforms-optional)

[Recommended marketplace categories](plugin-new.md#recommended-marketplace-categories)

[View declarations and titles for standalone plugin pages](./guides/plugin-views/plugin-page.md#register-the-page)

::: warning Size Limit
The plugin zip package submitted to the marketplace **must not exceed 16MB**.

If it exceeds this limit, the CI/CD pipeline will automatically reject the submission.
::: details To ensure your plugin passes review and publication smoothly, we recommend the following:

- **Compress static assets**: Compress images, audio, and other resource files in your plugin to reduce their size.
- **Clean up unnecessary files**: Avoid including directories like `.git`, `__pycache__`, `node_modules`, or development configuration files in your plugin repository. Add a `.gitignore` file to your repository root to exclude them.
- **Optimize dependency size**: If your plugin depends on large libraries, consider trimming them down or importing only what is needed.
- **Use `.gitattributes` or a release branch**: Reduce the zip package size by including only the files necessary for distribution.

If your plugin truly cannot be compressed to under 16MB due to business requirements, please contact the maintainer to manually bypass this limit.
:::
