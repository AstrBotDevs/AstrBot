# Unreleased

### 修复

- WebUI 的「更新 AstrBot」不再对 Git 源码目录生效：此前它会用发布包覆盖受版本控制的文件，使源码部署出现大量与 Git 历史不符的未提交改动。现在会提示改用 `git pull --ff-only`（或切换发布标签）并在同步依赖后重启；解压的发布版源码（无 `.git`）不受影响。
- WebUI core updates no longer run inside a Git checkout. Previously the release archive overwrote tracked files and turned a source deployment into unrelated uncommitted changes. The update now points to `git pull --ff-only` (or switching to a release tag) plus dependency sync and a restart; extracted release sources without `.git` are unaffected.
