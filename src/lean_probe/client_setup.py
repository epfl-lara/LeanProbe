"""Opt-in MCP registration via the clients' own CLIs. Never rewrite their config files."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .skills import CLIENT_BASES, SkillTarget, install_skill


def _codex_servers(executable: str) -> set[str]:
    # "codex mcp add" can overwrite an existing entry, including custom settings.
    result = subprocess.run([executable, "mcp", "list", "--json"], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError("Cannot list Codex MCP servers. Check 'codex mcp list --json' before retrying.")
    try:
        records = json.loads(result.stdout)
        if not isinstance(records, list) or not all(
            isinstance(r, dict) and isinstance(r.get("name"), str) for r in records
        ):
            raise ValueError
        return {r["name"] for r in records}
    except ValueError as exc:
        raise RuntimeError("Unrecognized Codex MCP server list. No registrations changed.") from exc


def setup_client(client: str, *, with_beam: bool, dry_run: bool) -> None:
    """Register a persistent LeanProbe install, optionally alongside an existing Beam executable."""
    base_var = "CODEX_HOME" if client == "codex" else "CLAUDE_CONFIG_DIR"
    base = Path(os.environ.get(base_var) or Path.home() / CLIENT_BASES[client]).expanduser()
    target = SkillTarget(client, base / "skills", base)
    executable = client if dry_run else shutil.which(client)
    if not executable:
        raise RuntimeError(f"Install the {client} CLI and add it to PATH first.")

    # Keep the actual launcher, including its virtual environment. Plain
    # python -m would import a workspace's lean_probe.py before this package.
    launcher = Path(sys.argv[0]).absolute()
    if launcher.name in {"lean-probe", "lean-probe.exe"} and launcher.is_file():
        command = [str(launcher), "mcp"]
    else:
        command = [sys.executable, "-P" if sys.version_info >= (3, 11) else "-I", "-m", "lean_probe.mcp_server"]
    servers = {"lean-probe": command}
    if with_beam:
        beam = shutil.which("lean-beam-mcp")
        if not beam and not dry_run:
            raise RuntimeError("Install lean-beam-mcp on PATH first, or omit --with-beam to set up LeanProbe alone.")
        servers["lean-beam"] = [str(Path(beam).absolute()) if beam else "lean-beam-mcp"]

    existing = _codex_servers(executable) if client == "codex" and not dry_run else set()
    for name, command in servers.items():
        if name in existing:
            print(f"{name} already registered, leaving it unchanged.")
            continue
        args = [executable, "mcp", "add"]
        if client == "claude":
            args.extend(["--scope", "user"])
        args.append(name)
        if name == "lean-probe":
            args.extend(["--env", "LEAN_PROBE_AUTO_BUILD=0"])
            if with_beam:
                # A desktop client may not inherit the invoking shell's PATH.
                args.extend(["--env", f"LEAN_PROBE_BEAM_PATH={servers['lean-beam'][0]}"])
        args.extend(["--", *command])
        if dry_run:
            print(f"[dry-run] {shlex.join(args)}")
            continue
        # Claude refuses duplicates. Avoid 'claude mcp get', which can start a server.
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if result.returncode:
            detail = (result.stderr or result.stdout).strip()
            if client == "claude" and f"MCP server {name} already exists in user config" in detail:
                print(f"{name} already registered, leaving it unchanged.")
                continue
            raise RuntimeError(f"Failed to register {name} with {client}: {detail}")
        print(f"Registered {name} with {client}.")

    if client == "codex":
        print(
            f"For slow first checks, set tool_timeout_sec = 600 in [mcp_servers.lean-probe] in {base / 'config.toml'}."
        )
        if with_beam:
            print("For concurrent Beam calls, set supports_parallel_tool_calls = true in [mcp_servers.lean-beam].")
    result_skill = install_skill([target], dry_run=dry_run)[0]
    print(f"LeanProbe skill {result_skill.action} at {target.skill_file}")
