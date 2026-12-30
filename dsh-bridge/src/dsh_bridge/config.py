"""Configuration, binary discovery, and path helpers for dsh-bridge."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


DEFAULT_STATE_DIR = Path.home() / ".dsh-bridge"
DEFAULT_DSH_HOME = Path.home() / ".dsh"


@dataclass(frozen=True)
class DshLaunchSpec:
    """Resolved command & environment needed to launch DeepSeek Harness CLI."""

    dsh_cmd: Optional[str]
    argv_prefix: List[str]
    extra_env: Dict[str, str]
    source: str


def get_state_dir() -> Path:
    raw = os.environ.get("DSH_BRIDGE_HOME")
    path = Path(raw).expanduser().resolve() if raw else DEFAULT_STATE_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_traces_dir() -> Path:
    path = get_state_dir() / "traces"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_ledger_db_path() -> Path:
    return get_state_dir() / "ledger.db"


def _resolve_windows_shortcut(lnk_path: Path) -> Optional[Path]:
    """Resolve a Windows .lnk file target via PowerShell WScript.Shell."""
    if os.name != "nt" or not lnk_path.is_file():
        return None
    try:
        ps = (
            "$sh = New-Object -ComObject WScript.Shell; "
            f"$s = $sh.CreateShortcut('{str(lnk_path)}'); "
            "Write-Output $s.TargetPath"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if out and Path(out).is_file():
            return Path(out)
    except Exception:
        return None
    return None


def _spec_from_install_root(root: Path, source: str) -> Optional[DshLaunchSpec]:
    """Given a DeepSeek Harness install root (containing DeepSeek Harness.exe), build direct launch spec."""
    exe = root / "DeepSeek Harness.exe"
    cli_js = (
        root
        / "resources"
        / "app.asar"
        / "dsh"
        / "node_modules"
        / "@deepseek-ai"
        / "dsh-desktop-host"
        / "lib"
        / "cli.js"
    )
    dsh_cmd = root / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
    if exe.is_file() and dsh_cmd.is_file():
        # Launching DeepSeek Harness.exe directly with ELECTRON_RUN_AS_NODE=1 mirrors dsh.cmd
        # without an intermediate cmd.exe wrapper, making process-tree lifecycle clean on Windows.
        return DshLaunchSpec(
            dsh_cmd=str(dsh_cmd),
            argv_prefix=[str(exe), "--expose-internals", str(cli_js)],
            extra_env={"ELECTRON_RUN_AS_NODE": "1"},
            source=source,
        )
    if dsh_cmd.is_file():
        return DshLaunchSpec(
            dsh_cmd=str(dsh_cmd),
            argv_prefix=[str(dsh_cmd)],
            extra_env={},
            source=source,
        )
    return None


def _spec_from_cmd_path(cmd_path: Path, source: str) -> DshLaunchSpec:
    """Resolve a dsh.cmd (or dsh binary) path into a launch spec."""
    resolved = cmd_path.resolve()
    # Standard layout: <root>/resources/runtime/cli/bin/dsh.cmd
    if resolved.name.lower() == "dsh.cmd" and len(resolved.parents) >= 5:
        maybe_root = resolved.parents[4]
        direct = _spec_from_install_root(maybe_root, source=f"{source} (direct)")
        if direct is not None:
            return direct
    return DshLaunchSpec(
        dsh_cmd=str(resolved),
        argv_prefix=[str(resolved)],
        extra_env={},
        source=source,
    )


def discover_dsh_launch_spec() -> DshLaunchSpec:
    """Locate DeepSeek Harness CLI in priority order: DSH_BIN env -> PATH -> Start Menu -> common paths."""
    env_bin = os.environ.get("DSH_BIN")
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return _spec_from_cmd_path(p, source="env:DSH_BIN")
        raise FileNotFoundError(f"DSH_BIN points to a non-existent file: {env_bin}")

    which = shutil.which("dsh") or shutil.which("dsh.cmd")
    if which:
        return _spec_from_cmd_path(Path(which), source="PATH")

    # Windows Start Menu shortcut discovery
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        programdata = os.environ.get("PROGRAMDATA", "")
        shortcut_candidates = [
            Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "DeepSeek Harness.lnk",
            Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "DeepSeek Harness.lnk",
        ]
        for lnk in shortcut_candidates:
            target = _resolve_windows_shortcut(lnk)
            if target is not None:
                spec = _spec_from_install_root(target.parent, source=f"shortcut:{lnk.name}")
                if spec is not None:
                    return spec

        # Common Windows installation roots
        localappdata = os.environ.get("LOCALAPPDATA", "")
        common_roots = [
            Path(r"E:\DeepSeek"),
            Path(r"D:\DeepSeek"),
            Path(r"C:\Program Files\DeepSeek Harness"),
            Path(localappdata) / "Programs" / "DeepSeek Harness",
            Path(localappdata) / "Programs" / "deepseek-harness",
        ]
        for root in common_roots:
            spec = _spec_from_install_root(root, source=f"common:{root}")
            if spec is not None:
                return spec

    raise FileNotFoundError(
        "Could not locate DeepSeek Harness CLI (`dsh` / `dsh.cmd`). "
        "Set the DSH_BIN environment variable to the path of dsh.cmd or add it to PATH."
    )


def get_dsh_version(spec: Optional[DshLaunchSpec] = None) -> Optional[str]:
    """Query `dsh --version` safely."""
    try:
        resolved = spec or discover_dsh_launch_spec()
        env = os.environ.copy()
        env.update(resolved.extra_env)
        out = subprocess.check_output(
            [*resolved.argv_prefix, "--version"],
            env=env,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
        return out or None
    except Exception:
        return None


def resolve_model_value(
    model: Optional[str],
    available_models: Optional[List[Dict[str, str]]] = None,
) -> Tuple[str, str]:
    """
    Resolve a user-friendly model slug or raw ACP config value into
    (acp_config_value, human_display_name).

    Accepts:
      - None / "" -> default ("deepseek-account", "deepseek-flash")
      - Short aliases: "flash", "v4.1-flash", "deepseek-flash"
                       "pro", "v4-pro", "deepseek-v4-pro"
      - Provider-qualified: "deepseek-account/deepseek-v4-pro", "deepseek-official/deepseek-v4-flash"
      - Raw ACP JSON value: '["deepseek-account","deepseek-v4-pro"]'
    """
    if not model or not model.strip():
        return '["deepseek-account","deepseek-flash"]', "DeepSeek-V4.1-Flash"

    raw = model.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return raw, raw

    lower = raw.lower()
    aliases = {
        "flash": ('["deepseek-account","deepseek-flash"]', "DeepSeek-V4.1-Flash"),
        "deepseek-flash": ('["deepseek-account","deepseek-flash"]', "DeepSeek-V4.1-Flash"),
        "deepseek-v4.1-flash": ('["deepseek-account","deepseek-flash"]', "DeepSeek-V4.1-Flash"),
        "v4.1-flash": ('["deepseek-account","deepseek-flash"]', "DeepSeek-V4.1-Flash"),
        "pro": ('["deepseek-account","deepseek-v4-pro"]', "DeepSeek-V4-Pro"),
        "deepseek-v4-pro": ('["deepseek-account","deepseek-v4-pro"]', "DeepSeek-V4-Pro"),
        "v4-pro": ('["deepseek-account","deepseek-v4-pro"]', "DeepSeek-V4-Pro"),
        "deepseek-pro": ('["deepseek-account","deepseek-v4-pro"]', "DeepSeek-V4-Pro"),
    }
    if lower in aliases:
        return aliases[lower]

    if "/" in raw:
        provider, slug = raw.split("/", 1)
        provider = provider.strip()
        slug = slug.strip()
        return f'["{provider}","{slug}"]', f"{provider}/{slug}"

    if available_models:
        # Prefer deepseek-account matches first, then any match by value/name/slug.
        for preferred_group in ("deepseek-account", None):
            for entry in available_models:
                if preferred_group and entry.get("group") != preferred_group:
                    continue
                val = entry.get("value", "")
                name = entry.get("name", "")
                slug = entry.get("slug", "")
                if lower in (val.lower(), name.lower(), slug.lower()):
                    return val, name or val

    # Fallback: assume deepseek-account provider
    return f'["deepseek-account","{raw}"]', raw
