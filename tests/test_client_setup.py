from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from lean_probe import cli, client_setup, skills


@pytest.mark.parametrize(("client", "var"), [("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")])
def test_setup_preview_never_writes_or_runs_clients(client, var, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(var, str(tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected invocation"))
    assert cli.main(["setup", "--client", client, "--with-beam", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"{client} mcp add" in out and "lean-beam-mcp" in out and str(tmp_path) in out
    assert not list(tmp_path.iterdir())


def test_setup_codex_registers_only_missing_servers(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(client_setup.shutil, "which", lambda name: "/bin/" + name)
    launcher = tmp_path / "lean-probe"
    launcher.touch()
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout='[{"name":"lean-beam"},{"name":"other"}]')

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["setup", "--client", "codex", "--with-beam"]) == 0
    assert calls == [
        ["/bin/codex", "mcp", "list", "--json"],
        [
            "/bin/codex",
            "mcp",
            "add",
            "lean-probe",
            "--env",
            "LEAN_PROBE_AUTO_BUILD=0",
            "--env",
            f"LEAN_PROBE_BEAM_PATH={Path('/bin/lean-beam-mcp').absolute()}",
            "--",
            str(launcher),
            "mcp",
        ],
    ]
    out = capsys.readouterr().out
    assert "lean-beam already registered" in out
    assert "tool_timeout_sec = 600" in out and "supports_parallel_tool_calls = true" in out
    assert (tmp_path / "skills/lean-probe/SKILL.md").read_text(encoding="utf-8") == skills.read_skill_text()


@pytest.mark.parametrize("output", ["bad", "{}", "[{}]"])
def test_setup_unknown_codex_inventory_aborts(output, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(client_setup.shutil, "which", lambda name: name)

    def run(args, **kwargs):
        assert args == ["codex", "mcp", "list", "--json"]
        return subprocess.CompletedProcess(args, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["setup", "--client", "codex"]) == 1
    assert not list(tmp_path.iterdir())


def test_setup_claude_user_scope_and_existing_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    beam = tmp_path / "some folder" / "lean-beam-mcp"
    monkeypatch.setattr(client_setup.shutil, "which", lambda name: str(beam) if name == "lean-beam-mcp" else name)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "lean-probe" in args:
            return subprocess.CompletedProcess(
                args, 1, stdout="", stderr="MCP server lean-probe already exists in user config"
            )
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["setup", "--client", "claude", "--with-beam"]) == 0
    assert calls[1] == ["claude", "mcp", "add", "--scope", "user", "lean-beam", "--", str(beam)]
    assert (tmp_path / "skills/lean-probe/SKILL.md").is_file()


def test_setup_missing_beam_aborts_before_registration(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(client_setup.shutil, "which", lambda name: None if name == "lean-beam-mcp" else name)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected invocation"))
    assert cli.main(["setup", "--client", "codex", "--with-beam"]) == 1
    assert "omit --with-beam" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
