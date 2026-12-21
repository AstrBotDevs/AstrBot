"""Hatchling build hook that bundles the WebUI dashboard into the package.

Standard (non-editable) builds ensure ``astrbot/dashboard/dist`` contains a
dashboard matching the project version. The hook reuses an existing compatible
distribution when possible, otherwise it builds ``dashboard/`` with pnpm and
copies the result into the package tree.

Usage:
    uv build

Set ``ASTRBOT_BUILD_DASHBOARD=1`` to force a frontend rebuild for standard
builds. Editable installs never build the dashboard.
"""

import importlib.util
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from types import ModuleType

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

_BUNDLED_DIST_ARTIFACT = "/astrbot/dashboard/dist/**"


def _load_validator(root: Path) -> ModuleType:
    """Load the stdlib-only shared validation helpers from the source tree."""
    module_path = root / "astrbot" / "core" / "dashboard_dist_validation.py"
    spec = importlib.util.spec_from_file_location(
        "_astrbot_dashboard_dist_validation",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load dashboard validation module: {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CustomBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        """Prepare bundled dashboard assets for standard builds.

        Args:
            version: Build version identifier, or ``editable`` for editable builds.
            build_data: Hatchling build data receiving artifact declarations.
        """
        if version == "editable":
            return

        root = Path(self.root)
        self._initialize(root, build_data)

    def _initialize(self, root: Path, build_data: dict) -> None:
        artifacts = build_data.setdefault("artifacts", [])
        if _BUNDLED_DIST_ARTIFACT not in artifacts:
            artifacts.append(_BUNDLED_DIST_ARTIFACT)

        validator = _load_validator(root)
        dashboard_src = root / "dashboard"
        dist_src = dashboard_src / "dist"
        dist_target = root / "astrbot" / "dashboard" / "dist"
        project_version = self.metadata.version
        validator.verify_package_version(
            project_version,
            root / "astrbot" / "__init__.py",
        )

        force_build = os.environ.get("ASTRBOT_BUILD_DASHBOARD", "").strip() == "1"
        building_from_sdist = (root / "PKG-INFO").is_file()
        bundled_dist_ready = validator.dist_matches_version(
            dist_target,
            project_version,
        )
        can_reuse = bundled_dist_ready and not force_build

        if can_reuse and (
            building_from_sdist or validator.dist_is_fresh(root, dist_target)
        ):
            return

        pnpm = shutil.which("pnpm")
        if not dashboard_src.is_dir() or pnpm is None:
            raise RuntimeError(
                "AstrBot dashboard assets are missing or stale. Install pnpm or "
                "provide a prebuilt astrbot/dashboard/dist before building."
            )

        print("[hatch_build] Building dashboard with pnpm...")
        if dist_src.exists():
            shutil.rmtree(dist_src)
        subprocess.run(
            [pnpm, "install", "--frozen-lockfile"],
            cwd=dashboard_src,
            check=True,
        )
        subprocess.run(
            [pnpm, "run", "build"],
            cwd=dashboard_src,
            check=True,
        )

        if not (dist_src / "index.html").is_file():
            raise RuntimeError(
                f"Dashboard build did not produce {dist_src / 'index.html'}"
            )
        version_file = dist_src / "assets" / "version"
        version_file.parent.mkdir(parents=True, exist_ok=True)
        version_file.write_text(
            f"v{validator.normalize_version(project_version)}\n",
            encoding="utf-8",
        )

        temporary = dist_target.with_name(
            f"{dist_target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        try:
            shutil.copytree(dist_src, temporary)
            if dist_target.exists():
                shutil.rmtree(dist_target)
            temporary.rename(dist_target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        print(
            f"[hatch_build] Bundled dashboard dist at {dist_target.relative_to(root)}"
        )
