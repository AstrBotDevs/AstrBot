import os
import time
import tomllib
from pathlib import Path

from astrbot.core.dashboard_dist_validation import (
    dist_is_fresh,
    dist_matches_version,
    is_dist_complete,
    read_dist_version,
    read_package_version,
)


def _make_dist(root: Path, references: list[str]) -> Path:
    dist = root / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "".join(f'<script src="{ref}"></script>' for ref in references),
        encoding="utf-8",
    )
    return dist


def test_is_dist_complete_checks_index_references(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path, ["/assets/app.js", "/assets/app.css"])
    (dist / "assets" / "app.js").write_text("", encoding="utf-8")
    (dist / "assets" / "app.css").write_text("", encoding="utf-8")
    assert is_dist_complete(dist) is True

    (dist / "assets" / "app.css").unlink()
    assert is_dist_complete(dist) is False

    traversal = _make_dist(tmp_path / "traversal", ["/assets/../outside.js"])
    (traversal / "outside.js").write_text("", encoding="utf-8")
    assert is_dist_complete(traversal) is False


def test_pyproject_and_package_versions_match() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    project_version = tomllib.loads(
        (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]

    assert (
        read_package_version(repo_root / "astrbot" / "__init__.py") == project_version
    )


def test_read_and_match_dist_version(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path, ["/assets/app.js"])
    (dist / "assets" / "app.js").write_text("", encoding="utf-8")
    (dist / "assets" / "version").write_text("v1.2.3", encoding="utf-8")

    assert read_dist_version(dist) == "v1.2.3"
    assert dist_matches_version(dist, "1.2.3") is True
    assert dist_matches_version(dist, "1.2.4") is False

    (dist / "assets" / "app.js").unlink()
    assert dist_matches_version(dist, "1.2.3") is False


def _age_dashboard_tree(root: Path, timestamp: float) -> None:
    for path in (root, *root.rglob("*")):
        if "mdi-subset" in path.parts:
            continue
        os.utime(path, (timestamp, timestamp))


def test_dist_is_fresh_tracks_shiki_runtime_input(tmp_path: Path) -> None:
    dashboard_src = tmp_path / "dashboard"
    dashboard_src.mkdir()
    source_file = dashboard_src / "main.ts"
    source_file.write_text("console.log(1)", encoding="utf-8")
    shiki_runtime = (
        tmp_path
        / "astrbot"
        / "core"
        / "utils"
        / "t2i"
        / "template"
        / "shiki_runtime.iife.js"
    )
    shiki_runtime.parent.mkdir(parents=True)
    shiki_runtime.write_text("runtime", encoding="utf-8")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    version_file = dist / "assets" / "version"
    version_file.write_text("v1.0.0", encoding="utf-8")

    old = time.time() - 1000
    _age_dashboard_tree(dashboard_src, old)
    os.utime(shiki_runtime, (old, old))
    os.utime(version_file, (old + 100, old + 100))
    assert dist_is_fresh(tmp_path, dist) is True

    os.utime(shiki_runtime, None)
    assert dist_is_fresh(tmp_path, dist) is False

    os.utime(version_file, None)
    assert dist_is_fresh(tmp_path, dist) is True


def test_dist_is_fresh_ignores_generated_mdi_subset(tmp_path: Path) -> None:
    dashboard_src = tmp_path / "dashboard"
    source_file = dashboard_src / "src" / "main.ts"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("console.log(1)", encoding="utf-8")
    subset_file = dashboard_src / "src" / "assets" / "mdi-subset" / "icons.css"
    subset_file.parent.mkdir(parents=True)
    subset_file.write_text(".icon{}", encoding="utf-8")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    version_file = dist / "assets" / "version"
    version_file.write_text("v1.0.0", encoding="utf-8")

    old = time.time() - 1000
    _age_dashboard_tree(dashboard_src, old)
    os.utime(version_file, (old + 100, old + 100))
    assert dist_is_fresh(tmp_path, dist) is True

    os.utime(subset_file, None)
    assert dist_is_fresh(tmp_path, dist) is True


def test_dist_matches_version_handles_pep440_prerelease(tmp_path: Path) -> None:
    dist = _make_dist(tmp_path, ["/assets/app.js"])
    (dist / "assets" / "app.js").write_text("", encoding="utf-8")
    (dist / "assets" / "version").write_text("v4.26.0-beta.8", encoding="utf-8")

    assert dist_matches_version(dist, "4.26.0b8") is True


def test_dist_is_fresh_invalidates_on_source_deletion(tmp_path: Path) -> None:
    dashboard_src = tmp_path / "dashboard"
    dashboard_src.mkdir()
    first = dashboard_src / "first.ts"
    second = dashboard_src / "second.ts"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    version_file = dist / "assets" / "version"
    version_file.write_text("v1.0.0", encoding="utf-8")

    old = time.time() - 1000
    _age_dashboard_tree(dashboard_src, old)
    os.utime(version_file, (old + 500, old + 500))
    assert dist_is_fresh(tmp_path, dist) is True

    second.unlink()
    assert dist_is_fresh(tmp_path, dist) is False
