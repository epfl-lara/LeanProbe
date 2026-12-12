from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess

import pytest

from lean_probe.core import LeanProbe

pytestmark = pytest.mark.integration


@pytest.fixture
def demo(tmp_path):
    if os.environ.get("LEAN_PROBE_RUN_INTEGRATION") != "1":
        pytest.skip("set LEAN_PROBE_RUN_INTEGRATION=1 to run real LeanInteract smoke test")
    pytest.importorskip("lean_interact")
    if not shutil.which("lake") or not shutil.which("lean"):
        pytest.skip("Lean and Lake executables required")

    project = tmp_path / "Demo"
    module_dir = project / "Demo"
    module_dir.mkdir(parents=True)
    # LeanInteract infers LocalProject's Lean version from this file.
    version = subprocess.check_output(["lean", "--version"], text=True)
    match = re.search(r"version (\d+\.\d+\.\d+(?:-rc\d+)?)", version)
    assert match, version
    (project / "lean-toolchain").write_text(f"leanprover/lean4:v{match[1]}\n", encoding="utf-8")
    (project / "lakefile.lean").write_text(
        "import Lake\nopen Lake DSL\n\npackage Demo\n\nlean_lib Demo\n",
        encoding="utf-8",
    )
    target = module_dir / "Main.lean"
    target.write_text("theorem demo : True := by\n  trivial\n", encoding="utf-8")
    return project, target


def test_real_lean_interact_check_target_smoke(demo):
    project, target = demo
    probe = LeanProbe(auto_build=True, local_repl_path=os.environ.get("LEAN_PROBE_LOCAL_REPL_PATH"))
    try:
        payload = probe.check_target(target, theorem_id="demo", cwd=project, timeout_s=60)
        assert payload["success"] and payload["ok"], payload
        opened = probe.proof_state_from_code("theorem t (a b : Nat) (h : a = b) : b = a := by sorry", cwd=project)
        assert opened["ok"], opened
        parent = (opened["session_id"], opened["sorries"][0]["proof_state"])
        rejected = probe.tactic_step(*parent, "exact h")
        assert rejected["proof_status"] == "Rejected" and rejected["messages"][0]["message"]
        incomplete = probe.tactic_step(*parent, "exact 0")
        assert not incomplete["ok"] and incomplete["messages"][0]["severity"] == "error"
        assert probe.tactic_step(*parent, "exact h.symm")["ok"]
    finally:
        probe.close()


def test_real_beam_named_trials(demo):
    if not shutil.which("lean-beam-mcp"):
        pytest.skip("optional lean-beam-mcp executable not found")
    from lean_probe.beam import beam_session, run_at_target

    _, target = demo
    commands = [
        "theorem demo : True := trivial",
        "theorem demo : True := by exact 0",
        "theorem demo : True := by sorry",
    ]

    async def check():
        async with beam_session() as session:
            return await run_at_target(session, target, theorem_id="demo", commands=commands)

    batch = asyncio.run(check())
    assert [r["success"] for r in batch.results] == [True, False, True]
    assert "sorry" in batch.results[-1]["messages"][0]["text"]
