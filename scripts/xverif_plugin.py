#!/usr/bin/env python3
"""Bootstrap xverif without writing to the plugin installation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import venv

if sys.version_info < (3, 11):
    sys.exit("xverif plugin requires Python 3.11+ on PATH")

import tomllib

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ("xdebug/xdebug", "xdebug/libexec/xdebug-engine", "xcov/bin/xcov")
# Copy only runtime/build inputs. Never copy an entire developer checkout into a cache.
INPUTS = (
    "Makefile",
    "mk/*.mk",
    "tools/xbit",
    "tools/xcov",
    "tools/xdebug",
    "tools/xentry",
    "tools/xloc",
    "tools/xsva",
    "tools/xwaveform",
    "tools/xverif-mcp",
    "tools/*_lsf",
    "tools/*_slurm",
    "tools/xverif_lsf_env_capture",
    "tools/build_toolchains.py",
    "xcov/tools/check_ucapi_abi.py",
    "tools/xverif-*-doctor",
    "xdebug/Makefile",
    "xdebug/help.txt",
    "xdebug/src",
    "xdebug/tools",
    "xdebug/specs",
    "xdebug/schemas",
    "xdebug/examples",
    "xdebug/third_party",
    "xcov/Makefile",
    "xcov/src",
    "xcov/xcov",
    "xverif_mcp/src",
    "xbit/src",
    "xentry/src",
    "xloc/xloc",
    "xsva/xsva",
    "xwaveform/src",
)
REQUIRED_RUNTIME_FILES = (
    "xverif_mcp/src/xverif_mcp/server.py",
    "xdebug/specs/actions/actions.yaml",
    "xdebug/examples/requests-invalid/manifest.json",
    "tools/xdebug",
    "tools/xcov",
    "xbit/src/xbit/__init__.py",
    "xentry/src/xentry/api.py",
    "xsva/xsva/contracts.py",
    "xloc/xloc/resolver.py",
    "xverif_mcp/src/xverif_loop/config.py",
)
MCP_DEPENDENCY_SPEC = "mcp[cli]>=1.26,<2"
JSONSCHEMA_DEPENDENCY_SPEC = "jsonschema>=4"


def _platform_tag() -> tuple[str, str]:
    return (sys.platform, platform.machine())


def cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    if not base.is_absolute():
        raise ValueError("XDG_CACHE_HOME must be absolute")
    return base / "xverif-plugin"


def normalize_dependencies(raw: list[str]) -> list[str]:
    """Ensure FastMCP stays on compatible 1.x SDK and jsonschema is present."""
    result: list[str] = []
    has_jsonschema = False
    for dep in raw:
        stripped = dep.strip()
        lowered = stripped.lower()
        if lowered in ("mcp", "mcp[cli]"):
            result.append(MCP_DEPENDENCY_SPEC)
            continue
        if lowered.startswith("jsonschema"):
            has_jsonschema = True
        result.append(stripped)
    if not has_jsonschema:
        result.append(JSONSCHEMA_DEPENDENCY_SPEC)
    return result


def dependencies() -> list[str]:
    raw: list[str] = []
    for project in ("xverif_mcp", "xwaveform"):
        with (ROOT / project / "pyproject.toml").open("rb") as f:
            raw.extend(tomllib.load(f)["project"]["dependencies"])
    return normalize_dependencies(raw)


def env_dir() -> Path:
    key = hashlib.sha256(
        repr((sys.version_info[:2], _platform_tag(), dependencies())).encode()
    ).hexdigest()
    return cache_dir() / "python" / key[:20]


def venv_python(directory: Path) -> Path:
    return directory / "bin/python"


def _publish_directory(stage: Path, target: Path) -> None:
    try:
        stage.rename(target)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOTEMPTY) and target.is_dir():
            return
        raise


def init() -> None:
    if "XVERIF_HOME" in os.environ or "XVERIF_PYTHON" in os.environ:
        raise ValueError(
            "init is for managed installations only. Use doctor for an external runtime."
        )
    directory = env_dir()
    directory.parent.mkdir(parents=True, exist_ok=True)
    if not directory.exists():
        # Publish only complete installations. Invoke the interpreter directly, never
        # relocated pip entry points (their shebangs contain the staging directory).
        with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
            stage = Path(temp) / "venv"
            venv.create(stage, with_pip=True)
            python = venv_python(stage)
            subprocess.run([python, "-m", "pip", "install", *dependencies()], check=True)
            subprocess.run(
                [python, "-I", "-c", "import mcp.server.fastmcp, jsonschema, numpy, PIL"],
                check=True,
            )
            _publish_directory(stage, directory)
    print(f"Managed Python: {venv_python(directory)}")


def interpreter() -> Path:
    if "XVERIF_PYTHON" in os.environ:
        python = Path(os.environ["XVERIF_PYTHON"])
        if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError("XVERIF_PYTHON must name an executable absolute path")
        return python
    if "XVERIF_HOME" not in os.environ and env_dir().is_dir():
        return venv_python(env_dir())
    return Path(sys.executable)


def sources():
    for pattern in INPUTS:
        for item in sorted(ROOT.glob(pattern)):
            paths = sorted(item.rglob("*")) if item.is_dir() else [item]
            for path in paths:
                if (
                    "__pycache__" not in path.parts
                    and not any(part.endswith(".egg-info") for part in path.parts)
                    and path.is_file()
                    and path.suffix != ".pyc"
                ):
                    yield path.relative_to(ROOT)


def native_dir() -> Path:
    # Invalidate compiled tools on a source, platform, site config or EDA environment change.
    key = hashlib.sha256()
    key.update(f"platform={'-'.join(_platform_tag())}\0".encode())
    for name in (
        "VERDI_HOME",
        "VCS_HOME",
        "CXX",
        "CXXSTD",
        "WARN_FLAGS",
        "COMMON_CXXFLAGS",
        "CXXFLAGS",
        "COVERAGE",
        "OPT",
        "LDFLAGS",
        "FRONTEND_LDFLAGS",
        "NPI_CXXFLAGS",
        "NPI_LDFLAGS",
        "EXTRA_CXXFLAGS",
        "EXTRA_LDFLAGS",
    ):
        key.update(f"{name}={os.environ.get(name, '')}\0".encode())
    for rel in sources():
        key.update(os.fsencode(rel) + b"\0")
        key.update(hashlib.sha256((ROOT / rel).read_bytes()).digest())
    return cache_dir() / "native" / key.hexdigest()


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def check_native(root: Path) -> None:
    for rel in NATIVE:
        if not _is_executable_file(root / rel):
            raise ValueError(f"missing native executable: {root / rel}")


def build(jobs: int | None = None) -> None:
    if "XVERIF_HOME" in os.environ:
        raise ValueError("build cannot modify a shared XVERIF_HOME")
    if "XVERIF_TOOLCHAINS_CONFIG" in os.environ:
        raise ValueError("use tools/build_toolchains.py for XVERIF_TOOLCHAINS_CONFIG")
    if not os.environ.get("VERDI_HOME"):
        raise ValueError("build requires a configured VERDI_HOME")
    job_count = jobs if jobs is not None else (os.cpu_count() or 1)
    if job_count < 1:
        raise ValueError("build jobs must be >= 1")
    target = native_dir()
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            stage = Path(temp) / "runtime"
            for rel in sources():
                dst = stage / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
                mode = dst.stat().st_mode | 0o600
                if rel.parent == Path("tools"):
                    mode |= 0o100
                dst.chmod(mode)
            subprocess.run(
                ["make", "xdebug", "xcov", f"-j{job_count}", f"PYTHON={interpreter()}"],
                cwd=stage,
                check=True,
            )
            check_native(stage)
            if native_dir() != target:
                raise ValueError("source changed during build, rerun build with stable inputs")
            _publish_directory(stage, target)
    check_native(target)
    print(f"Native runtime: {target}")


def runtime() -> tuple[str, Path]:
    if "XVERIF_HOME" in os.environ:
        root = Path(os.environ["XVERIF_HOME"])
        if not root.is_absolute():
            raise ValueError("XVERIF_HOME must be an absolute path to a shared xverif installation")
        root = root.resolve()
        mode = "shared"
    else:
        root = ROOT
        mode = "self-contained"
        if "XVERIF_TOOLCHAINS_CONFIG" not in os.environ and (cache_dir() / "native").is_dir():
            cached = native_dir()
            if cached.is_dir():
                check_native(cached)
                root = cached
    for rel in REQUIRED_RUNTIME_FILES:
        if not (root / rel).is_file():
            raise ValueError(f"incomplete {mode} runtime, missing {root / rel}")
    return mode, root


def opencode_config() -> dict[str, Any]:
    return {
        "$schema": "https://opencode.ai/config.json",
        "skills": [str(ROOT / "skills")],
        "mcp": {
            "servers": {
                "xverif": {
                    "type": "local",
                    "command": [sys.executable, str(Path(__file__).resolve()), "serve"],
                }
            }
        },
    }


def merge_opencode_config(
    existing: dict[str, Any], plugin_cfg: dict[str, Any]
) -> dict[str, Any]:
    """Merge xverif skills and MCP server into an OpenCode config without clobbering user keys."""
    merged: dict[str, Any] = dict(existing)
    if "$schema" not in merged:
        merged["$schema"] = plugin_cfg["$schema"]

    existing_skills = merged.get("skills")
    if existing_skills is None:
        skills_list: list[Any] = []
    elif isinstance(existing_skills, list):
        skills_list = list(existing_skills)
    else:
        raise ValueError("existing OpenCode config has non-list 'skills' field")
    for skill_dir in plugin_cfg["skills"]:
        if skill_dir not in skills_list:
            skills_list.append(skill_dir)
    merged["skills"] = skills_list

    existing_mcp = merged.get("mcp")
    if existing_mcp is None:
        mcp_obj: dict[str, Any] = {}
    elif isinstance(existing_mcp, dict):
        mcp_obj = dict(existing_mcp)
    else:
        raise ValueError("existing OpenCode config has non-object 'mcp' field")

    existing_servers = mcp_obj.get("servers")
    if existing_servers is None:
        servers_obj: dict[str, Any] = {}
    elif isinstance(existing_servers, dict):
        servers_obj = dict(existing_servers)
    else:
        raise ValueError("existing OpenCode config has non-object 'mcp.servers' field")

    servers_obj["xverif"] = plugin_cfg["mcp"]["servers"]["xverif"]
    mcp_obj["servers"] = servers_obj
    merged["mcp"] = mcp_obj
    return merged


def default_opencode_config_path() -> Path:
    if os.environ.get("OPENCODE_CONFIG"):
        return Path(os.environ["OPENCODE_CONFIG"]).expanduser()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return xdg / "opencode" / "opencode.json"


def install_opencode(config_path: Path | None = None) -> Path:
    target = (config_path or default_opencode_config_path()).expanduser().resolve()
    existing: dict[str, Any] = {}
    if target.exists():
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"existing OpenCode config is not a JSON object: {target}")
        existing = raw
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{target.name}.bak.{stamp}")
        shutil.copy2(target, backup)
        print(f"Backed up existing OpenCode config to: {backup}")
    merged = merge_opencode_config(existing, opencode_config())
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    print(f"Updated OpenCode config: {target}")
    return target


def launch(doctor: bool, require_native: bool) -> None:
    mode, root = runtime()
    python = interpreter()
    env = dict(os.environ)
    pythonpath = os.pathsep.join(map(str, (root / "xverif_mcp/src", root)))
    if env.get("PYTHONPATH"):
        pythonpath = pythonpath + os.pathsep + env["PYTHONPATH"]
    env.update(
        XVERIF_HOME=str(root),
        PYTHON=str(python),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=pythonpath,
        PATH=str(root / "tools") + os.pathsep + env.get("PATH", ""),
    )
    if doctor:
        subprocess.run([python, "-P", "-B", "-c", "import xverif_mcp.server"], env=env, check=True)
        if "XVERIF_TOOLCHAINS_CONFIG" in env:
            if require_native:
                # Let the selected runtime resolve dist_root and per-version overrides.
                result = subprocess.run(
                    [python, "-P", "-B", "-m", "xverif_loop.toolchains.doctor", "--json"],
                    env=env,
                )
                raise SystemExit(result.returncode)
            print(
                json.dumps(
                    {
                        "mode": mode,
                        "home": str(root),
                        "python": str(python),
                        "mcp_import": "ok",
                        "native": "configured toolchains (use --native)",
                    }
                )
            )
            return
        missing = [rel for rel in NATIVE if not _is_executable_file(root / rel)]
        print(
            json.dumps(
                {
                    "mode": mode,
                    "home": str(root),
                    "python": str(python),
                    "mcp_import": "ok",
                    "missing_native": missing,
                },
                indent=2,
            )
        )
        if require_native:
            check_native(root)
        return
    # Leave stdout exclusively to the MCP stdio protocol.
    argv = [str(python), "-P", "-B", "-m", "xverif_mcp.server"]
    os.execve(python, argv, env)


def main() -> None:
    if os.name != "posix":
        raise ValueError("xverif plugin requires a POSIX/Linux environment")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="install Python dependencies in a private cache")
    build_parser = commands.add_parser("build", help="build xdebug and xcov in a private Linux cache")
    build_parser.add_argument("-j", "--jobs", type=int, default=None, help="parallel make jobs")
    commands.add_parser("serve", help="start the MCP stdio service")
    commands.add_parser("doctor", help="check the selected runtime").add_argument(
        "--native", action="store_true"
    )
    commands.add_parser("opencode", help="print OpenCode configuration for this installation")
    oc_install = commands.add_parser(
        "install-opencode",
        help="safely merge xverif skills and MCP config into OpenCode configuration",
    )
    oc_install.add_argument(
        "--config",
        type=Path,
        default=None,
        help="target opencode.json path (defaults to $OPENCODE_CONFIG or ~/.config/opencode/opencode.json)",
    )
    args = parser.parse_args()
    if args.command == "init":
        init()
    elif args.command == "build":
        build(args.jobs)
    elif args.command == "opencode":
        print(json.dumps(opencode_config(), indent=2))
    elif args.command == "install-opencode":
        install_opencode(args.config)
    else:
        launch(args.command == "doctor", getattr(args, "native", False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"xverif plugin: {exc}")
