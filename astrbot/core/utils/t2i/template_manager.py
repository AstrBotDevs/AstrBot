# astrbot/core/utils/t2i/template_manager.py

import hashlib
import logging
import os
import re
import shutil
from pathlib import Path

from astrbot.core.utils.astrbot_path import get_astrbot_data_path, get_astrbot_path

logger = logging.getLogger("astrbot")

_ALLOWED_VARS = frozenset({"text", "version", "shiki_runtime"})

# Built-in base templates copied by releases that support user template overrides.
# Matching copies are safe to upgrade because their content was never customized.
_LEGACY_CORE_TEMPLATE_HASHES = {
    "base.html": frozenset(
        {
            "ac59f5c77cbed04ad7ea731491fa50f27e67c6f61cfc8d0743259f6cf95f8b56",
            "23714149d06b3abdcee3a5ac1aed3a95785efd75a49a3a3f4a8d26e0f84253e1",
            "380ccf1824c877635bd2e97df3df0f1960166dfa582aebce768b583c4d6c480a",
            "7d0beae08e25ae51f6b3f8f00338fada559e0b883cef15ec609309d17ba708f0",
        }
    ),
    "astrbot_vitepress.html": frozenset(
        {
            "f77775d78015ccde13d63b3b9a571631dd50711c453d17eb05aeb70257fb4371",
            "44f25bf371a7ec1be208c75b5b4e1ba28845b213309508166a809134a7e68c39",
        }
    ),
    "astrbot_powershell.html": frozenset(
        {
            "d41a240dbd441c4e975adc7867de72f3590cc32a337195a95d58baf9e9ed2b74",
            "5c00bdad4bcfd132d2d3c8f8f70448da9f08acffd6e8e27c8f245b26f1b65ac7",
            "51c8deb682091b7a494541cc0cea2bdcd863ec51665575e99324a4a575f3b4ee",
        }
    ),
}

_SSTI_BLACKLIST: list[tuple[str, re.Pattern]] = [
    (
        "dunder_chain",
        re.compile(
            r"__\s*(class|globals|init|mro|base|bases|subclasses|reduce|getitem|builtins|import|self|func|code|reduce_ex)__"
        ),
    ),
    (
        "dangerous_builtins",
        re.compile(
            r"\b(import\s+(?!url)|os\.\w+|subprocess\.|\.popen\(|eval\(|exec\()"
        ),
    ),
    ("flask_context", re.compile(r"\{\{.*?\b(config|request|session|g)\b.*?\}\}")),
]

_VAR_RE = re.compile(r"\{\{\s*(\w+)\s*(\|[^}]*)?\}\}")


def validate_template_content(content: str, *, strict: bool = False) -> None:
    for label, pattern in _SSTI_BLACKLIST:
        if pattern.search(content):
            logger.warning(f"SSTI validation blocked template: matched rule [{label}]")
            raise ValueError(f"Template contains forbidden pattern ({label}).")
    if strict:
        for m in _VAR_RE.finditer(content):
            var = m.group(1)
            if var not in _ALLOWED_VARS:
                logger.warning(
                    f"SSTI validation blocked template: unauthorized variable '{var}'"
                )
                raise ValueError(
                    f"Unauthorized Jinja2 variable '{var}'; "
                    f"allowed: {', '.join(sorted(_ALLOWED_VARS))}."
                )


class TemplateManager:
    """负责管理 t2i HTML 模板的 CRUD 和重置操作。
    采用“用户覆盖内置”策略：用户模板存储在 data 目录中，并优先于内置模板加载。
    所有创建、更新、删除操作仅影响用户目录，以确保更新框架时用户数据安全。
    """

    CORE_TEMPLATES = [
        "base.html",
        "astrbot_powershell.html",
        "astrbot_vitepress.html",
    ]

    def __init__(self) -> None:
        self.builtin_template_dir = os.path.join(
            get_astrbot_path(),
            "astrbot",
            "core",
            "utils",
            "t2i",
            "template",
        )
        self.user_template_dir = os.path.join(get_astrbot_data_path(), "t2i_templates")

        os.makedirs(self.user_template_dir, exist_ok=True)
        self._initialize_user_templates()

    def _copy_core_templates(self, overwrite: bool = False) -> None:
        """从内置目录复制核心模板到用户目录。"""
        for filename in self.CORE_TEMPLATES:
            src = os.path.join(self.builtin_template_dir, filename)
            dst = os.path.join(self.user_template_dir, filename)
            if os.path.exists(src) and (overwrite or not os.path.exists(dst)):
                shutil.copyfile(src, dst)

    def _initialize_user_templates(self) -> None:
        """复制缺失的核心模板，并升级未被用户修改的旧版模板。"""
        self._copy_core_templates(overwrite=False)

        for filename, legacy_hashes in _LEGACY_CORE_TEMPLATE_HASHES.items():
            src = Path(self.builtin_template_dir) / filename
            dst = Path(self.user_template_dir) / filename
            if not src.exists() or not dst.exists():
                continue

            try:
                # Text mode normalizes CRLF so unmodified Windows copies also migrate.
                content = dst.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as err:
                logger.warning(
                    "Failed to inspect core T2I template %s for migration: %s",
                    filename,
                    err,
                )
                continue

            content_hash = hashlib.sha256(content.encode()).hexdigest()
            if content_hash in legacy_hashes:
                shutil.copyfile(src, dst)
                logger.info("Updated unmodified core T2I template: %s", filename)

    def _get_user_template_path(self, name: str) -> str:
        """获取用户模板的完整路径，防止路径遍历漏洞。"""
        if ".." in name or "/" in name or "\\" in name:
            raise ValueError("模板名称包含非法字符。")
        return os.path.join(self.user_template_dir, f"{name}.html")

    def _read_file(self, path: str) -> str:
        """读取文件内容。"""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def list_templates(self) -> list[dict]:
        """列出所有可用模板。
        该列表是内置模板和用户模板的合并视图，用户模板将覆盖同名的内置模板。
        """
        dirs_to_scan = [self.builtin_template_dir, self.user_template_dir]
        all_names = {
            os.path.splitext(f)[0]
            for d in dirs_to_scan
            for f in os.listdir(d)
            if f.endswith(".html")
        }
        return [
            {"name": name, "is_default": name == "base"} for name in sorted(all_names)
        ]

    def get_template(self, name: str) -> str:
        """获取指定模板的内容。
        优先从用户目录加载，如果不存在则回退到内置目录。
        """
        user_path = self._get_user_template_path(name)
        if os.path.exists(user_path):
            return self._read_file(user_path)

        builtin_path = os.path.join(self.builtin_template_dir, f"{name}.html")
        if os.path.exists(builtin_path):
            return self._read_file(builtin_path)

        raise FileNotFoundError("模板不存在。")

    def create_template(self, name: str, content: str) -> None:
        """在用户目录中创建一个新的模板文件。"""
        validate_template_content(content, strict=True)
        path = self._get_user_template_path(name)
        if os.path.exists(path):
            raise FileExistsError("同名模板已存在。")
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def update_template(self, name: str, content: str) -> str | None:
        """更新一个模板。此操作始终写入用户目录。
        如果更新的是一个内置模板，此操作实际上会在用户目录中创建一个修改后的副本，
        从而实现对内置模板的“覆盖”。返回写入前的用户覆盖内容。
        """
        validate_template_content(content, strict=True)
        path = self._get_user_template_path(name)
        previous_content = self._read_file(path) if os.path.exists(path) else None
        if previous_content is None:
            self.get_template(name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return previous_content

    def restore_template(
        self, name: str, content: str | None, expected_content: str
    ) -> None:
        """仅在本次写入仍是最新内容时恢复更新前的用户覆盖。"""
        path = self._get_user_template_path(name)
        current_content = self._read_file(path) if os.path.exists(path) else None
        if current_content != expected_content:
            return
        if content is None:
            os.remove(path)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)

    def delete_template(self, name: str) -> None:
        """仅删除用户目录中的模板文件。
        如果删除的是一个覆盖了内置模板的用户模板，这将有效地“恢复”到内置版本。
        """
        path = self._get_user_template_path(name)
        if not os.path.exists(path):
            raise FileNotFoundError("用户模板不存在，无法删除。")
        os.remove(path)

    def reset_default_template(self) -> None:
        """将核心模板从内置目录强制重置到用户目录。"""
        self._copy_core_templates(overwrite=True)
