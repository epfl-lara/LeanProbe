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


@pytest.mark.parametrize("engine", ["lean_interact", "beam"])
def test_real_guarded_proofs(demo, engine):
    if engine == "beam" and not shutil.which("lean-beam-mcp"):
        pytest.skip("optional lean-beam-mcp executable not found")
    project, file = demo
    file.write_text(
        "import Std\nnamespace Demo\naxiom cheat : False\ntheorem unfinished : False := by sorry\n"
        "set_option maxHeartbeats 200000 in\n"
        "theorem identity (α : Nat) (h : let b := α; b = α) : α = α := by sorry\nend Demo\n",
        encoding="utf-8",
    )
    subprocess.run(["lake", "build", "Demo.Main"], cwd=project, check=True, capture_output=True)
    before = file.read_bytes()
    p = LeanProbe(local_repl_path=os.environ.get("LEAN_PROBE_LOCAL_REPL_PATH"))
    try:
        terms = [
            "by rfl",
            "by sorry",
            "by admit",
            "by skip",
            "by exact 0",
            "False.elim cheat",
            "False.elim unfinished",
            "by rfl\ntheorem extra : True := trivial",
            "theorem changed : True := trivial",
            "theorem identity : True := trivial",
            "by exact h",
            "by omega",
        ]
        r = p.check_many(
            file, theorem_id="identity", proofs=terms, engine=engine, parallelism=2, measure_heartbeats=True
        )
        assert r["success"] and not r["ok"], r
        assert [i for i, row in enumerate(r["results"]) if row["ok"]] == [0, 10, 11], r
        assert r["declaration"] == "Demo.identity" and r["best_index"] in (0, 10, 11)
        assert r["results"][0]["heartbeats"] > 0
        assert "Demo.cheat" in r["results"][5]["axioms"] and "sorryAx" in r["results"][6]["axioms"]
        assert file.read_bytes() == before
    finally:
        p.close()


def test_real_pinned_file_including_suffix(demo):
    from lean_probe import verify_versions

    project, file = demo
    subprocess.run(["lake", "build", "Demo.Main"], cwd=project, check=True, capture_output=True)
    for suffix, ok in [("#check demo", True), ("example : False := demo", False)]:
        file.write_text("theorem demo (α : Type) : True := by sorry\n" + suffix + "\n", encoding="utf-8")
        before = file.read_bytes()
        r = verify_versions("Demo/Main.lean", theorem_id="demo", proof="by trivial", projects=[project])
        assert r["success"] and r["ok"] is ok and r["results"][0]["file_checked"], r
        assert file.read_bytes() == before
    for text in ("#exit\ntheorem demo : True := trivial", "theorem demo : True := trivial\n#exit"):
        file.write_text(text + "\n", encoding="utf-8")
        r = verify_versions("Demo/Main.lean", theorem_id="demo", proof="by trivial", projects=[project])
        assert not r["success"] and not r["ok"] and not r["results"][0]["file_checked"]


def test_real_search_and_dependency_refresh(demo):
    if not shutil.which("lean-beam-mcp"):
        pytest.skip("optional lean-beam-mcp executable not found")
    from lean_probe.beam import beam_search, beam_session, refresh_dependencies, run_at_target

    root, file = demo
    dep = file.with_name("Dep.lean")
    dep.write_text("def dep : Nat := 11\n")
    code = "theorem branchTrial (a b : Nat) (h : a = b) : b = a ∧ a = b := by\n"
    file.write_text(
        "import Demo.Dep\ntheorem test : True := trivial\n" + code + "  constructor\n  · exact h.symm\n  · exact h\n",
        encoding="utf-8",
    )
    subprocess.run(["lake", "build", "Demo.Main"], cwd=root, check=True, capture_output=True)
    p = LeanProbe(local_repl_path=os.environ.get("LEAN_PROBE_LOCAL_REPL_PATH"))
    commands = [f"theorem test : dep = {n} := rfl" for n in (11, 12)]

    def local():
        return [p.check_target(file, theorem_id="test", replacement=c)["ok"] for c in commands]

    async def check():
        async with beam_session() as session:

            async def beam():
                r = await run_at_target(session, file, theorem_id="test", commands=commands)
                return [x["success"] for x in r.results]

            assert await beam() == local() == [True, False]
            dep.write_text("def dep : Nat := 12\n")
            refresh = await refresh_dependencies(p, session, cwd=root, checkpoints=[dep], importers=[file])
            assert refresh["generation"] and refresh["checkpoints"][0]["olean"]
            assert await beam() == local() == [False, True]
            async with beam_search(session, file, line=3, character=2, tactic="constructor") as tree:
                first = await tree.step(tree.root, "exact h.symm")
                done = await tree.step(first, "exact h", linear=True)
                assert not done.result["proof_state"]["goals"]
                other = await tree.step(tree.root, "all_goals first | exact h | exact h.symm")
                assert not other.result["proof_state"]["goals"]
                await tree.release(other)

    try:
        with p.proof_search(code + "  sorry", cwd=root) as search:
            parent = search.step(search.root, "constructor")
            assert not search.step(parent, "exact h").result["ok"]
            left = search.step(parent, "exact h.symm")
            assert search.step(left, "exact h", linear=True).result["ok"]
            assert search.step(parent, "all_goals first | exact h | exact h.symm").result["ok"]
        asyncio.run(check())
    finally:
        p.close()


def test_real_distinct_lean_versions(demo, tmp_path):
    """Set LEAN_PROBE_TEST_PINS=4.31.0,4.35.0 and use Elan's Lake proxy."""
    from lean_probe import verify_versions

    pins = [pin.strip() for pin in os.environ.get("LEAN_PROBE_TEST_PINS", "").split(",") if pin.strip()]
    if not pins:
        pytest.skip("set LEAN_PROBE_TEST_PINS to two or more Lean versions for the matrix test")
    assert len(set(pins)) >= 2
    project, _ = demo
    lake = os.environ.get("LEAN_PROBE_LAKE_PATH", "lake")
    roots = []
    for index, pin in enumerate(pins):
        root = shutil.copytree(project, tmp_path / f"pin-{index}")
        (root / "lean-toolchain").write_text(f"leanprover/lean4:v{pin}\n", encoding="utf-8")
        subprocess.run([lake, "build", "Demo.Main"], cwd=root, check=True, capture_output=True)
        roots.append(root)
    result = verify_versions(
        "Demo/Main.lean",
        theorem_id="demo",
        proof="by exact True.intro",
        projects=roots,
        parallelism=2,
        lake_path=lake,
    )
    assert result["ok"] and all(row["file_checked"] for row in result["results"]), result
    assert [row["lean_version"] for row in result["results"]] == pins


def test_real_protected_target_and_audit_failures(demo):
    from lean_probe import verify_versions

    root, file = demo
    # Start without a manifest so Lake must initialize the project.
    for source, expected in [
        ("namespace N\nprotected theorem demo : True := by sorry\nend N", None),
        ("import LeanProbeMissingModule\ntheorem demo : True := trivial", "header_failed"),
        ("example : False := by exact 0\ntheorem demo : True := trivial", "prior_decl_failed"),
        ("import Std\n\ntheorem demo : True := by exact 0", "original_decl_failed"),
    ]:
        file.write_text(source + "\n", encoding="utf-8")
        r = verify_versions("Demo/Main.lean", theorem_id="demo", proof="by trivial", projects=[root])
        if expected:
            assert not r["success"] and r["error_code"] == expected and "Demo/Main.lean:" in r["error"], r
            if expected == "original_decl_failed":
                assert "Demo/Main.lean:3:" in r["error"]
        else:
            assert r["ok"] and r["results"][0]["declaration"] == "N.demo", r
