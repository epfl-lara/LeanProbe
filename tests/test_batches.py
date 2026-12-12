"""The audit precedes engine execution. Discard partial results on infrastructure failures."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from lean_probe import LeanProbe, audit, batches, cli, verify_versions
from lean_probe.audit import Audit, Target
from lean_probe.mcp_server import create_server

SOURCE = "theorem t (α : Type) : True := by trivial\n#check t\n"
SIGNATURE = SOURCE.split("by trivial")[0]
END = len((SIGNATURE + "by trivial").encode())


@pytest.fixture
def pinned(lean_project):
    root, file = lean_project(SOURCE)
    (root / "lean-toolchain").write_text("leanprover/lean4:v4.35.0")
    (root / "lake-manifest.json").write_text("{}")
    return root, file


def simulate(monkeypatch, *, numbers=(5,), version="4.35.0"):
    """Stand in for the native helper, including unrelated stdout from project commands."""
    calls = []

    def fake_lake(root, lake, args, text, timeout):
        calls.append((root, args, text))
        if args[0] == "--stdin":
            data = text.splitlines()[-1].removeprefix("#check ") + " : String"
            return SimpleNamespace(
                stdout=json.dumps({"severity": "information", "data": data}), stderr="", returncode=0
            )
        request = json.loads(text)
        response = {
            "version": version,
            "signature": SIGNATURE,
            "end": END,
            "name": "t",
            "rows": [{"axioms": [], "heartbeats": n} for n in numbers],
        }
        return SimpleNamespace(
            stdout="project logs\n" + request["marker"] + json.dumps(response), stderr="", returncode=0
        )

    monkeypatch.setattr(audit, "_lake", fake_lake)
    monkeypatch.setattr("lean_probe.versions._lake", fake_lake)
    return calls


def test_batch_preserves_positions_and_only_ranks_accepted(pinned, fake_backend, monkeypatch):
    root, file = pinned
    state = fake_backend()
    rows = [
        {"heartbeats": 33, "axioms": ["Classical.choice"]},
        {"heartbeats": 1, "axioms": ["sorryAx"]},
        {"heartbeats": 2, "axioms": ["custom"]},
        {"error": "type mismatch"},
        {"heartbeats": 12, "axioms": []},
        {"heartbeats": 3, "axioms": []},
    ]
    monkeypatch.setattr(batches, "inspect_proofs", lambda *a: Audit("4.35.0", "t", SIGNATURE, END, rows))
    probe = LeanProbe()
    report = probe.check_many(
        "Demo/Main.lean",
        cwd=root,
        theorem_id="t",
        proofs=["trivial", "sorry", "cheat", "0", "by simp", "bad"],
        generation="g",
        measure_heartbeats=True,
    )
    assert report["success"] and not report["ok"]
    assert report["best_index"] == 4 and report["generation"] == "g"
    assert [r["index"] for r in report["results"]] == list(range(6))
    assert [r["engine_checked"] for r in report["results"]] == [True, False, False, False, True, True]
    assert [r["ok"] for r in report["results"]] == [True, False, False, False, True, False]
    assert report["results"][1]["axioms"] == ["sorryAx"]
    assert report["results"][3]["error"] == "type mismatch"
    assert report["results"][-1]["messages"][0]["severity"] == "error"
    commands = [run["cmd"].strip() for run in state["servers"][0].runs if "theorem t" in run["cmd"]]
    # The feedback retry may run the last, rejected command again.
    assert list(dict.fromkeys(commands)) == [SIGNATURE + p for p in ("trivial", "by simp", "bad")]
    assert file.read_text(encoding="utf-8") == SOURCE
    probe.close()


@pytest.mark.parametrize("skip", [False, True])
def test_axiom_policy_never_allows_sorry(skip, pinned, fake_backend, monkeypatch):
    fake_backend()
    rows = [{"heartbeats": 10, "axioms": [a]} for a in ("sorryAx", "custom")]
    monkeypatch.setattr(batches, "inspect_proofs", lambda *a: Audit("4.35.0", "t", SIGNATURE, END, rows))
    p = LeanProbe()
    report = p.check_many(
        pinned[1], theorem_id="t", proofs=["sorry", "custom"], check_axioms=not skip, allowed_axioms=["sorryAx"]
    )
    assert [r["ok"] for r in report["results"]] == [False, skip]
    assert report["best_index"] is None and report["results"][1]["heartbeats"] is None
    p.close()


@pytest.mark.parametrize("change", ["generation", "close", "source", "lakefile", "manifest", "timeout"])
def test_batch_rejects_changes_during_audit(change, pinned, monkeypatch):
    root, file = pinned
    p = LeanProbe()

    def inspect(*args):
        if change == "generation":
            p.capabilities(root, generation="two")
            p.capabilities(root, generation="one")
        elif change == "close":
            p.close_project(root)
        elif change == "timeout":
            raise subprocess.TimeoutExpired("lean", 10)
        else:
            path = {"source": file, "lakefile": root / "lakefile.lean", "manifest": root / "lake-manifest.json"}[change]
            path.write_text("changed")
        return Audit("4.35.0", "t", SIGNATURE, END, [{"heartbeats": 1, "axioms": []}] * 2)

    monkeypatch.setattr(batches, "inspect_proofs", inspect)
    r = p.check_many(file, theorem_id="t", proofs=["trivial"] * 2, generation="one", measure_heartbeats=True)
    assert not r["success"] and not r["ok"] and r["best_index"] is None
    assert [row["status"] for row in r["results"]] == ["error", "error"]
    if change == "timeout":
        assert r["error_code"] == "timeout"
    else:
        assert "changed" in r["error"]


@pytest.mark.parametrize(
    "options",
    [{"proofs": "x"}, {"proofs": []}, {"proofs": [" "]}, {"engine": "auto"}, {"parallelism": 0}, {"timeout_s": 0}],
)
def test_bad_options_do_not_start_workers(options):
    with pytest.raises(ValueError):
        LeanProbe().check_many("file", theorem_id="t", **({"proofs": ["by rfl"]} | options))


def test_async_call_requires_async_api():
    async def check():
        with pytest.raises(RuntimeError, match="acheck_many"):
            LeanProbe().check_many("file", theorem_id="t", proofs=["trivial"])

    asyncio.run(check())


def test_versions_replace_utf8_body_and_keep_trailing_commands(pinned, monkeypatch):
    root, file = pinned
    calls = simulate(monkeypatch)
    r = verify_versions("Demo/Main.lean", theorem_id="t", proof="by simp", projects=[root])
    assert r["ok"] and r["results"][0]["file_checked"]
    assert r["results"][0]["lean_version"] == "4.35.0"
    assert json.loads(calls[0][2])["proofs"] == ["by simp"]
    assert calls[1][1] == ["--stdin", "--json"]
    assert calls[1][2].startswith(SIGNATURE + 'by simp\n\n#check t\n\n#check "LeanProbe-')
    assert file.read_text(encoding="utf-8") == SOURCE


def test_versions_report_failures_in_input_order(pinned, monkeypatch):
    root, file = pinned
    other = shutil.copytree(root, root.parent / "project2")
    (other / "lean-toolchain").write_text("leanprover/lean4:v4.31.0")
    calls = simulate(monkeypatch)
    r = verify_versions(file.relative_to(root), theorem_id="t", proof="trivial", projects=[other, root], parallelism=2)
    assert not r["success"] and not r["ok"]
    a, b = r["results"]
    assert "4.31.0" in a["error"] and not a["file_checked"]
    assert b["ok"] and len(calls) == 3
    (other / "lean-toolchain").write_text("stable")
    r = verify_versions("Demo/Main.lean", theorem_id="t", proof="trivial", projects=[other])
    assert "exact Lean release" in r["results"][0]["error"] and len(calls) == 3
    for path, projects in [(file, [root]), ("Demo/Main.lean", [root, root]), ("Demo/Main.lean", [])]:
        with pytest.raises(ValueError):
            verify_versions(path, theorem_id="t", proof="trivial", projects=projects)


def test_versions_require_same_saved_statement_and_working_suffix(pinned, monkeypatch):
    root, file = pinned
    other = shutil.copytree(root, root.parent / "other")
    (other / "Demo/Main.lean").write_text(SOURCE.replace("True", "1 = 1"), encoding="utf-8")

    def audit_term(target, proofs, lake, timeout):
        sig = target.source.split("by trivial")[0]
        return Audit("4.35.0", "t", sig, len((sig + "by trivial").encode()), [{"axioms": [], "heartbeats": 1}])

    monkeypatch.setattr("lean_probe.versions.inspect_proofs", audit_term)
    simulate(monkeypatch)
    r = verify_versions("Demo/Main.lean", theorem_id="t", proof="by simp", projects=[root, other])
    assert r["success"] and not r["ok"] and "differ" in r["error"]
    assert all(row["ok"] for row in r["results"])
    monkeypatch.setattr(
        "lean_probe.versions._lake",
        lambda *a: SimpleNamespace(returncode=1, stderr="", stdout='{"severity":"error","data":"bad suffix"}'),
    )
    r = verify_versions("Demo/Main.lean", theorem_id="t", proof="by simp", projects=[root])
    assert r["success"] and not r["ok"] and r["results"][0]["error"] == "bad suffix"


def test_incomplete_audit_fails_closed(monkeypatch, pinned):
    simulate(monkeypatch, numbers=())
    p = LeanProbe()
    report = p.check_many(pinned[1], theorem_id="t", proofs=["trivial"])
    assert not report["success"] and "Incomplete" in report["error"]
    with pytest.raises(ValueError, match="Expected one"):
        Target.read(pinned[1], "missing", None)


def test_cli_and_mcp_batch_and_versions(monkeypatch, pinned, fake_backend, capsys):
    root, file = pinned
    fake_backend()
    simulate(monkeypatch)
    assert cli.main(["check-many", str(file), "t", "--proof", "trivial", "--measure-heartbeats"]) == 0
    assert json.loads(capsys.readouterr().out)["best_index"] == 0
    assert cli.main(["check-many", str(file), "t", "--proof", "bad"]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
    assert cli.main(["verify-versions", "Demo/Main.lean", "t", "--proof", "trivial", "--project", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["file_checked"]
    p = LeanProbe()
    tools = create_server(probe=p)._tool_manager._tools
    r = asyncio.run(tools["lean_check_many"].fn(file=str(file), name="t", proofs=["trivial"], allowed_axioms=[]))
    assert r["ok"]
    r = asyncio.run(
        tools["lean_verify_versions"].fn(file="Demo/Main.lean", name="t", proof="trivial", projects=[str(root)])
    )
    assert r["ok"]
    p.close()


def test_beam_missing_executable_is_an_environment_error(monkeypatch, pinned):
    simulate(monkeypatch)
    monkeypatch.delenv("LEAN_PROBE_BEAM_PATH", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    report = LeanProbe().check_many(pinned[1], theorem_id="t", proofs=["trivial"], engine="beam")
    assert not report["success"] and "lean-beam-mcp" in report["error"]
    assert report["results"][0]["status"] == "error"


def test_engine_errors_do_not_become_lean_rejections(monkeypatch, pinned):
    simulate(monkeypatch)
    p = LeanProbe()
    monkeypatch.setattr(
        p, "check_target", lambda *a, **kw: {"success": False, "error_code": "timeout", "error": "timeout"}
    )
    r = p.check_many(pinned[1], theorem_id="t", proofs=["trivial"], measure_heartbeats=True)
    assert not r["success"] and r["error_code"] == "timeout" and r["best_index"] is None
    assert r["results"][0]["status"] == "error"


def test_versions_detect_edits_to_earlier_projects(monkeypatch, pinned):
    root, file = pinned
    second = shutil.copytree(root, root.parent / "second")
    simulate(monkeypatch)
    from lean_probe import versions

    compile = versions._lake

    def edit(project, *args):
        if project == second:
            file.write_text("changed")
        return compile(project, *args)

    monkeypatch.setattr(versions, "_lake", edit)
    x = verify_versions("Demo/Main.lean", theorem_id="t", proof="trivial", projects=[root, second])
    assert not x["success"] and "changed" in x["error"]
    assert not x["results"][0]["ok"] and x["results"][1]["ok"]


def test_audit_failures_use_source_codes_even_when_name_contains_timeout(pinned):
    root, file = pinned
    p = LeanProbe()
    for path, name, code in [
        (file, "timeout", "target_not_found"),
        (file.with_name("timeout.lean"), "t", "file_not_found"),
    ]:
        report = p.check_many(path, theorem_id=name, proofs=["by trivial"])
        assert not report["success"] and report["error_code"] == code and report["hint"]
    file.write_text("def t := 1\n")
    report = p.check_many(file, theorem_id="t", proofs=["by trivial"])
    assert report["error_code"] == "original_decl_failed"
