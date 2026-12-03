# Unreleased

- QQ Official: `At(qq="all")` now sends an `@everyone` mention instead of being silently discarded.

### ChatUI sidebar / ChatUI 侧边栏

- 侧边栏的对话和项目有了右键菜单（聚焦的行上按键盘的菜单键也可以打开）：对话可以编辑名称、置顶、删除；项目可以编辑、置顶、删除。悬停时的按钮由编辑和删除改为置顶和删除，编辑移到右键菜单。
- Conversations and projects in the sidebar have a right-click menu, also opened with the context menu key on a focused row: edit name, pin and delete for a conversation; edit, pin and delete for a project. The buttons shown on hover change from edit and delete to pin and delete; editing moves to the right-click menu.
- 置顶：置顶的对话显示在侧边栏顶部的「置顶」分组；项目里的对话置顶后也出现在这里（名称后带项目名），同时在项目内排到最前；置顶的项目排在项目列表最前，项目里置顶的对话和置顶的项目带一个小图钉标记。置顶不算作对话活动，不改变排序时间。置顶保存在服务器上（`platform_sessions.pinned`、`chatui_projects.pinned`，启动时自动添加）。
- Pinning: pinned conversations are listed in a **Pinned** group at the top of the sidebar; a pinned conversation inside a project is listed there too, followed by its project name, and comes first in its project; pinned projects come first in the project list, and pinned items in the project list show a small pin mark. Pinning does not count as activity, so it leaves the last-activity time unchanged. Pins are stored on the server (`platform_sessions.pinned` and `chatui_projects.pinned`, added automatically on startup).
