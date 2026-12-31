"""Standalone unit tests for xverif-plugin manifests, launcher, and upstream sync."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SCRIPT = ROOT / "scripts/xverif_plugin.py"
SYNC_SCRIPT = ROOT / "scripts/sync_upstream.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _read_json(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    module = _load_module("xverif_plugin", PLUGIN_SCRIPT)
    monkeypatch.setattr(
        os, "environ", {k: v for k, v in os.environ.items() if not k.startswith("XVERIF_")}
    )
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return module


def test_manifests_and_clean_layout():
    sync_meta = _read_json(".upstream-sync.json")
    version = sync_meta["upstream_version"]
    for manifest, market, config, token in (
        ("plugin.json", ".agents/plugins/marketplace.json", "mcp.json", "PLUGIN_ROOT"),
        (
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
            ".claude-plugin/mcp.json",
            "CLAUDE_PLUGIN_ROOT",
        ),
    ):
        meta = _read_json(manifest)
        assert meta["name"] == "xverif"
        assert meta["version"] == version
        assert meta["repository"] == "https://github.com/Lightelligence/xverif-plugin"
        (entry,) = _read_json(market)["plugins"]
        assert entry["name"] == "xverif"
        src = entry["source"]
        assert (src["path"] if isinstance(src, dict) else src) == "./"
        server = _read_json(config)["mcpServers"]["xverif"]
        assert server["type"] == "stdio" and server["command"] == "python3"
        assert server["args"] == [f"${{{token}}}/scripts/xverif_plugin.py", "serve"]

    assert _read_json(".claude-plugin/plugin.json")["mcpServers"] == "./.claude-plugin/mcp.json"
    assert not (ROOT / ".mcp.json").exists()
    native = _read_json("mcp_config.json")["mcpServers"]["xverif"]
    assert dict(native, type="stdio") == _read_json("mcp.json")["mcpServers"]["xverif"]

    assert {s.parent.name for s in ROOT.glob("skills/*/SKILL.md")} == {
        "x-npi",
        "xverif",
        "xsimdebug",
        "xverif-admin",
        "xwiki",
    }
    for forbidden in ("skills/tests", "testinfra", "doc", "xdebug/tests", "xcov/fixtures", "mk/local.mk"):
        assert not (ROOT / forbidden).exists()


def test_dependencies_tighten_mcp_and_add_jsonschema(plugin):
    deps = plugin.dependencies()
    assert "mcp[cli]>=1.26,<2" in deps
    assert "mcp[cli]" not in deps
    assert any(d.lower().startswith("jsonschema") for d in deps)
    assert "numpy" in deps and "Pillow" in deps


def test_sources_cover_all_xdebug_examples_and_runtime_checks_manifest(plugin, tmp_path, monkeypatch):
    staged = set(plugin.sources())
    assert Path("xdebug/examples/requests-invalid/manifest.json") in staged
    actions = json.loads((ROOT / "xdebug/specs/actions/actions.yaml").read_text(encoding="utf-8"))[
        "actions"
    ]
    for entry in actions:
        for kind in ("request", "response"):
            for rel in entry.get("examples", {}).get(kind, []):
                assert (Path("xdebug") / rel) in staged

    for rel in plugin.REQUIRED_RUNTIME_FILES:
        if rel == "xdebug/examples/requests-invalid/manifest.json":
            continue
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("ok", encoding="utf-8")
    monkeypatch.setenv("XVERIF_HOME", str(tmp_path))
    with pytest.raises(ValueError, match=r"requests-invalid[/\\]manifest\.json"):
        plugin.runtime()


def test_main_rejects_non_posix(plugin, monkeypatch):
    monkeypatch.setattr(plugin.os, "name", "nt")
    with pytest.raises(ValueError, match="POSIX/Linux"):
        plugin.main()


def test_merge_opencode_config_preserves_user_keys(plugin):
    existing = {
        "model": "anthropic/claude-sonnet-4",
        "skills": ["/custom/skills"],
        "mcp": {
            "servers": {
                "other": {"type": "local", "command": ["echo", "hi"]},
            }
        },
    }
    merged = plugin.merge_opencode_config(existing, plugin.opencode_config())
    assert merged["model"] == "anthropic/claude-sonnet-4"
    assert merged["skills"] == ["/custom/skills", str(ROOT / "skills")]
    assert "other" in merged["mcp"]["servers"]
    assert merged["mcp"]["servers"]["xverif"]["type"] == "local"
    # Merging twice must not duplicate the skills entry.
    merged_again = plugin.merge_opencode_config(merged, plugin.opencode_config())
    assert merged_again["skills"] == merged["skills"]


def test_install_opencode_creates_backup_and_writes_config(plugin, tmp_path):
    cfg_path = tmp_path / "opencode.json"
    cfg_path.write_text(json.dumps({"model": "custom"}), encoding="utf-8")
    plugin.install_opencode(cfg_path)
    backups = list(tmp_path.glob("opencode.json.bak.*"))
    assert len(backups) == 1
    written = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert written["model"] == "custom"
    assert str(ROOT / "skills") in written["skills"]
    assert written["mcp"]["servers"]["xverif"]["type"] == "local"


def test_publish_directory_tolerates_concurrent_winner(plugin, tmp_path):
    stage = tmp_path / "stage"
    target = tmp_path / "target"
    stage.mkdir()
    target.mkdir()
    (target / "existing").write_text("ok", encoding="utf-8")
    plugin._publish_directory(stage, target)
    assert (target / "existing").read_text(encoding="utf-8") == "ok"


def test_cache_invalidation_and_readonly_source_staging(plugin, tmp_path, monkeypatch):
    source = tmp_path / "plugin"
    source.mkdir()
    makefile = source / "Makefile"
    makefile.write_text("fixture", encoding="utf-8")
    makefile.chmod(0o444)
    monkeypatch.setattr(plugin, "ROOT", source)
    monkeypatch.setenv("VERDI_HOME", str(tmp_path / "eda"))
    monkeypatch.setenv("XVERIF_PYTHON", sys.executable)
    calls = []

    def run_make(args, *, cwd, check):
        assert args[:3] == ["make", "xdebug", "xcov"] and check
        assert (cwd / "Makefile").stat().st_mode & 0o200
        calls.append((cwd, args))
        for rel in plugin.NATIVE:
            path = cwd / rel
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("bin", encoding="utf-8")
            path.chmod(0o700)

    monkeypatch.setattr(plugin.subprocess, "run", run_make)
    plugin.build(jobs=2)
    assert len(calls) == 1 and "-j2" in calls[0][1]
    monkeypatch.setenv("COVERAGE", "1")
    assert not plugin.native_dir().exists()
    monkeypatch.delenv("COVERAGE")
    assert plugin.native_dir().exists()


def test_sync_upstream_excludes_local_mk_and_tests():
    sync_mod = _load_module("sync_upstream", SYNC_SCRIPT)
    assert sync_mod._should_skip(Path("mk/local.mk"))
    assert sync_mod._should_skip(Path("xverif_mcp/src/__pycache__/a.pyc"))
    assert sync_mod._should_skip(Path("xverif_mcp/src/xverif_mcp.egg-info/PKG-INFO"))
    assert not sync_mod._should_skip(Path("mk/common_flags.mk"))
    assert not list(ROOT.rglob("*.egg-info"))


def test_parse_latest_release_tag_selects_highest_semver():
    sync_mod = _load_module("sync_upstream", SYNC_SCRIPT)
    sample = "\n".join(
        [
            "5af43d48 refs/tags/v1.0.5",
            "7a2fdc9c refs/tags/v2026-08-06-pre-xcov-fix",
            "5205ea1b refs/tags/xverif-1.0.10",
            "9c36c9a7 refs/tags/xverif-1.0.16",
            "e01e2026 refs/tags/xverif-1.0.8",
            "d5abd503 refs/tags/xverif-1.1.0",
            "a9b126ca refs/tags/xverif-rc-1.0",
        ]
    )
    assert sync_mod.parse_latest_release_tag(sample) == ("xverif-1.1.0", "1.1.0", "d5abd503")
    assert sync_mod.parse_version_tuple("1.1.1") > sync_mod.parse_version_tuple("1.1.0")
    assert sync_mod.parse_version_tuple("1.10.0") > sync_mod.parse_version_tuple("1.2.0")
