#!/usr/bin/env python3
"""Sync clean runtime, build inputs, and skills from upstream xverif into this plugin repo."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if sys.version_info < (3, 11):
    sys.exit("sync_upstream.py requires Python 3.11+")

import tomllib

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_UPSTREAM_REPO = "https://github.com/BLANK2077/xverif.git"
EXCLUDED_REL_PATHS = {
    Path("mk/local.mk"),
}
SYNCED_SUBTREES = (
    "skills",
    "mk",
    "tools",
    "xdebug",
    "xcov",
    "xverif_mcp",
    "xbit",
    "xentry",
    "xloc",
    "xsva",
    "xwaveform",
)
SYNCED_ROOT_FILES = (
    "Makefile",
    "LICENSE",
)
EXTRA_UPSTREAM_FILES = (
    "LICENSE",
    "xverif_mcp/pyproject.toml",
    "xwaveform/pyproject.toml",
)
VERSIONED_MANIFESTS = (
    "plugin.json",
    ".claude-plugin/plugin.json",
)


def _load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "xverif_plugin", PLUGIN_ROOT / "scripts/xverif_plugin.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _should_skip(rel: Path) -> bool:
    if rel in EXCLUDED_REL_PATHS:
        return True
    if any(part.endswith(".egg-info") for part in rel.parts):
        return True
    parts = set(rel.parts)
    if "__pycache__" in parts or ".pytest_cache" in parts:
        return True
    if rel.suffix in (".pyc", ".pyo"):
        return True
    return False


def _collect_upstream_files(source: Path, inputs: tuple[str, ...]) -> list[Path]:
    selected: set[Path] = set()

    # 1. All top-level skills (explicitly excluding skills/tests)
    for skill_md in sorted(source.glob("skills/*/SKILL.md")):
        skill_dir = skill_md.parent
        for path in sorted(skill_dir.rglob("*")):
            if path.is_file():
                rel = path.relative_to(source)
                if not _should_skip(rel):
                    selected.add(rel)

    # 2. All runtime/build INPUTS from xverif_plugin.py (single source of truth)
    for pattern in inputs:
        for item in sorted(source.glob(pattern)):
            paths = sorted(item.rglob("*")) if item.is_dir() else [item]
            for path in paths:
                if path.is_file():
                    rel = path.relative_to(source)
                    if not _should_skip(rel):
                        selected.add(rel)

    # 3. Extra metadata files needed by dependencies() and license compliance
    for rel_str in EXTRA_UPSTREAM_FILES:
        candidate = source / rel_str
        if not candidate.is_file():
            raise ValueError(f"upstream source missing required file: {rel_str}")
        selected.add(Path(rel_str))

    return sorted(selected)


def _git_rev_parse(source: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else "unknown"


def _read_upstream_version(source: Path) -> str:
    pyproject = source / "pyproject.toml"
    if not pyproject.is_file():
        raise ValueError(f"upstream source missing pyproject.toml: {pyproject}")
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("upstream pyproject.toml missing project.version")
    return version.strip()


def _update_manifest_versions(target: Path, version: str) -> None:
    for rel in VERSIONED_MANIFESTS:
        manifest_path = target / rel
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["version"] = version
        manifest_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


def _validate_target(target: Path, required_runtime_files: tuple[str, ...]) -> None:
    skills = sorted(p.parent.name for p in target.glob("skills/*/SKILL.md"))
    if not skills:
        raise ValueError("synced plugin contains no skills/*/SKILL.md")
    if (target / "skills/tests").exists():
        raise ValueError("synced plugin must not contain skills/tests")
    for forbidden in ("testinfra", "doc", "xdebug/tests", "xcov/fixtures"):
        if (target / forbidden).exists():
            raise ValueError(f"synced plugin must not contain development directory: {forbidden}")
    if (target / "mk/local.mk").exists():
        raise ValueError("synced plugin must not contain untracked mk/local.mk")
    for rel in required_runtime_files:
        if not (target / rel).is_file():
            raise ValueError(f"synced plugin missing required runtime file: {rel}")
    actions = json.loads(
        (target / "xdebug/specs/actions/actions.yaml").read_text(encoding="utf-8")
    )["actions"]
    missing_examples: list[str] = []
    for entry in actions:
        for kind in ("request", "response"):
            for example in entry.get("examples", {}).get(kind, []):
                if not (target / "xdebug" / example).is_file():
                    missing_examples.append(f"xdebug/{example}")
    if missing_examples:
        raise ValueError(
            f"synced plugin missing {len(missing_examples)} xdebug examples "
            f"(first: {missing_examples[0]})"
        )


def sync_from_source(
    source: Path,
    *,
    target: Path = PLUGIN_ROOT,
    upstream_repo: str = DEFAULT_UPSTREAM_REPO,
    upstream_ref: str = "master",
) -> dict[str, object]:
    plugin_mod = _load_plugin_module()
    source = source.resolve()
    target = target.resolve()
    version = _read_upstream_version(source)
    commit = _git_rev_parse(source)
    files = _collect_upstream_files(source, plugin_mod.INPUTS)

    # Clear previously synced subtrees so upstream deletions propagate cleanly.
    for subtree in SYNCED_SUBTREES:
        path = target / subtree
        if path.exists():
            shutil.rmtree(path)
    for root_file in SYNCED_ROOT_FILES:
        path = target / root_file
        if path.exists():
            path.unlink()

    for rel in files:
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, dst)
        if os.name == "posix":
            mode = dst.stat().st_mode | 0o600
            if rel.parent == Path("tools"):
                mode |= 0o100
            dst.chmod(mode)

    _update_manifest_versions(target, version)
    _validate_target(target, plugin_mod.REQUIRED_RUNTIME_FILES)

    metadata: dict[str, object] = {
        "upstream_repo": upstream_repo,
        "upstream_ref": upstream_ref,
        "upstream_commit": commit,
        "upstream_version": version,
        "synced_file_count": len(files),
        "skills": sorted(p.parent.name for p in target.glob("skills/*/SKILL.md")),
    }
    (target / ".upstream-sync.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="local xverif checkout path to sync from (skips git clone)",
    )
    parser.add_argument(
        "--repo",
        default=DEFAULT_UPSTREAM_REPO,
        help=f"upstream git URL (default: {DEFAULT_UPSTREAM_REPO})",
    )
    parser.add_argument(
        "--ref",
        default="master",
        help="upstream branch or tag to sync (default: master)",
    )
    args = parser.parse_args()

    if args.source is not None:
        metadata = sync_from_source(
            args.source,
            upstream_repo=args.repo,
            upstream_ref=args.ref,
        )
    else:
        with tempfile.TemporaryDirectory(prefix="xverif-upstream-") as tmp:
            checkout = Path(tmp) / "xverif"
            subprocess.run(
                ["git", "clone", "--depth", "1", "--branch", args.ref, args.repo, str(checkout)],
                check=True,
            )
            metadata = sync_from_source(
                checkout,
                upstream_repo=args.repo,
                upstream_ref=args.ref,
            )

    print(json.dumps(metadata, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"sync_upstream: {exc}")
