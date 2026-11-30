#!/usr/bin/env python3
"""
Universal one-click installer for codex-bridge.

Installs MCP Server configs, the generic `codex-leader` Skill, and optional Codex Hooks
for Antigravity, Claude Code, Cursor, Gemini CLI, and Codex.

Examples:
  python3 install.py --target antigravity --target codex-hooks
  python3 install.py --target all
  python3 install.py --print-configs
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent
MCP_SCRIPT = str(REPO_ROOT / "src" / "codex_bridge" / "mcp_server.py")
HOOK_SCRIPT = str(REPO_ROOT / "src" / "codex_bridge" / "hook_bridge.py")
SKILL_SRC = REPO_ROOT / "skills" / "codex-leader"
PYTHON_BIN = sys.executable or "python3"


def mcp_entry() -> Dict[str, Any]:
    return {
        "command": PYTHON_BIN,
        "args": [MCP_SCRIPT],
    }


def _load_json_or_empty(path: Path) -> Dict[str, Any]:
    if not path.exists() or path.stat().st_size == 0:
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _install_skill(dest_dir: Path, copy: bool = False) -> str:
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    if dest_dir.is_symlink():
        dest_dir.unlink()
    elif dest_dir.exists():
        shutil.rmtree(dest_dir)
    if copy:
        shutil.copytree(SKILL_SRC, dest_dir)
        return f"copied skill -> {dest_dir}"
    os.symlink(str(SKILL_SRC), str(dest_dir))
    return f"linked skill -> {dest_dir} => {SKILL_SRC}"


def install_antigravity(copy_skill: bool = False) -> List[str]:
    logs = []
    mcp_path = Path("~/.gemini/config/mcp_config.json").expanduser()
    cfg = _load_json_or_empty(mcp_path)
    cfg.setdefault("mcpServers", {})["codex-bridge"] = mcp_entry()
    _save_json(mcp_path, cfg)
    logs.append(f"updated MCP config -> {mcp_path}")

    skill_dest = Path("~/.gemini/config/skills/codex-leader").expanduser()
    logs.append(_install_skill(skill_dest, copy=copy_skill))
    return logs


def install_claude_code(copy_skill: bool = False) -> List[str]:
    logs = []
    cfg_path = Path("~/.claude.json").expanduser()
    cfg = _load_json_or_empty(cfg_path)
    cfg.setdefault("mcpServers", {})["codex-bridge"] = mcp_entry()
    _save_json(cfg_path, cfg)
    logs.append(f"updated MCP config -> {cfg_path}")

    skill_dest = Path("~/.claude/skills/codex-leader").expanduser()
    logs.append(_install_skill(skill_dest, copy=copy_skill))
    return logs


def install_cursor(copy_skill: bool = False) -> List[str]:
    logs = []
    cfg_path = Path("~/.cursor/mcp.json").expanduser()
    cfg = _load_json_or_empty(cfg_path)
    cfg.setdefault("mcpServers", {})["codex-bridge"] = mcp_entry()
    _save_json(cfg_path, cfg)
    logs.append(f"updated MCP config -> {cfg_path}")

    skill_dest = Path("~/.cursor/skills/codex-leader").expanduser()
    logs.append(_install_skill(skill_dest, copy=copy_skill))
    return logs


def install_gemini_cli(copy_skill: bool = False) -> List[str]:
    logs = []
    cfg_path = Path("~/.gemini/settings.json").expanduser()
    cfg = _load_json_or_empty(cfg_path)
    cfg.setdefault("mcpServers", {})["codex-bridge"] = mcp_entry()
    _save_json(cfg_path, cfg)
    logs.append(f"updated MCP config -> {cfg_path}")

    skill_dest = Path("~/.gemini/skills/codex-leader").expanduser()
    logs.append(_install_skill(skill_dest, copy=copy_skill))
    return logs


def build_codex_hooks_config() -> Dict[str, Any]:
    cmd = f'{PYTHON_BIN} "{HOOK_SCRIPT}"'
    return {
        "description": "codex-bridge lifecycle hooks for Leader-Executor event sync.",
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd} Stop",
                            "timeout": 15,
                            "statusMessage": "Syncing Codex turn completion to codex-bridge",
                        }
                    ]
                }
            ],
            "PermissionRequest": [
                {
                    "matcher": ".*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd} PermissionRequest",
                            "timeout": 120,
                            "statusMessage": "Reporting Codex permission request to codex-bridge",
                        }
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "Bash|apply_patch|Edit|Write",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd} PostToolUse",
                            "async": True,
                            "timeout": 15,
                        }
                    ],
                }
            ],
            "SessionEnd": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd} SessionEnd",
                            "timeout": 3,
                        }
                    ]
                }
            ],
            "Interrupt": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{cmd} Interrupt",
                            "timeout": 3,
                        }
                    ]
                }
            ],
        },
    }


def install_codex_hooks() -> List[str]:
    codex_home = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
    hooks_path = codex_home / "hooks.json"
    existing = _load_json_or_empty(hooks_path)
    desired = build_codex_hooks_config()

    existing.setdefault("description", desired["description"])
    hooks_map = existing.setdefault("hooks", {})

    for ev_name, groups in desired["hooks"].items():
        cur_groups = hooks_map.setdefault(ev_name, [])
        # Replace any previous codex-bridge hook entry idempotently
        filtered = [
            g for g in cur_groups
            if not any("hook_bridge.py" in (h.get("command") or "") for h in g.get("hooks", []))
        ]
        filtered.extend(groups)
        hooks_map[ev_name] = filtered

    _save_json(hooks_path, existing)
    return [
        f"updated Codex hooks -> {hooks_path}",
        "IMPORTANT: Run `/hooks` once inside Codex CLI or Desktop to review and trust the codex-bridge hooks.",
    ]


def print_configs() -> None:
    snippet = {"mcpServers": {"codex-bridge": mcp_entry()}}
    print("=== Universal MCP JSON snippet (Antigravity / Cursor / Claude Code / Gemini CLI) ===")
    print(json.dumps(snippet, ensure_ascii=False, indent=2))
    print("\n=== Claude Code one-liner ===")
    print(f'claude mcp add --scope user codex-bridge -- "{PYTHON_BIN}" "{MCP_SCRIPT}"')
    print("\n=== Skill source path ===")
    print(str(SKILL_SRC))
    print("\n=== Codex hooks.json (~/.codex/hooks.json) ===")
    print(json.dumps(build_codex_hooks_config(), ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="One-click installer for codex-bridge MCP, Skill, and Codex Hooks.")
    parser.add_argument(
        "--target",
        action="append",
        choices=["antigravity", "claude-code", "cursor", "gemini-cli", "codex-hooks", "all"],
        help="Target agent(s) to configure. Can be specified multiple times.",
    )
    parser.add_argument("--copy-skill", action="store_true", help="Copy skill directory instead of symlinking.")
    parser.add_argument("--print-configs", action="store_true", help="Print ready-to-use config snippets without writing files.")
    args = parser.parse_args()

    if args.print_configs or not args.target:
        print_configs()
        if not args.target:
            return 0

    targets = set(args.target or [])
    if "all" in targets:
        targets = {"antigravity", "claude-code", "cursor", "gemini-cli", "codex-hooks"}

    handlers = {
        "antigravity": lambda: install_antigravity(copy_skill=args.copy_skill),
        "claude-code": lambda: install_claude_code(copy_skill=args.copy_skill),
        "cursor": lambda: install_cursor(copy_skill=args.copy_skill),
        "gemini-cli": lambda: install_gemini_cli(copy_skill=args.copy_skill),
        "codex-hooks": install_codex_hooks,
    }
    for t in sorted(targets):
        print(f"[{t}]")
        for line in handlers[t]():
            print(f"  - {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
