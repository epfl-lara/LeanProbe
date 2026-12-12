"""Search state ownership and coordinated project refresh."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from lean_probe import LeanProbe
from lean_probe.beam import beam_search, refresh_dependencies

CODE = "theorem t : True := by sorry"


class Client:
    def __init__(self):
        self.calls = []
        self.fail = ""
        self.before = None

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        if self.before:
            self.before()
        if self.fail == name:
            raise RuntimeError(name)
        data = {"workspace": args["workspace"], "path": args["path"], "version": 2}
        if name == "lean_save":
            data["olean"] = "test.olean"
        elif name.startswith("lean_run"):
            data.update(success=True, next_handle={"id": len(self.calls)})
        return SimpleNamespace(isError=False, structuredContent=data)


def test_owned_leaninteract_search_rejects_foreign_and_spent_states(lean_project, fake_backend):
    root, file = lean_project(CODE)
    state = fake_backend()
    p = LeanProbe()
    with p.proof_search(CODE, cwd=root) as a, p.proof_search(CODE, cwd=root) as b:
        root_a = a.root
        with pytest.raises(ValueError):
            b.step(root_a, "trivial")
        assert a.step(root_a, "trivial").result["ok"]
        last = a.step(root_a, "exact True.intro", linear=True)
        assert last.tactics == ("exact True.intro",)
        for branch in (last, root_a):
            with pytest.raises(ValueError):
                a.step(branch, "skip")
        b.release(b.root)
        with pytest.raises(ValueError):
            b.step(b.root, "skip")
    assert all(s.killed for s in state["servers"])
    with pytest.raises(RuntimeError, match="Could not open"):
        with p.proof_search("example : True := trivial", cwd=root):
            pytest.fail("No hole")
    assert not p.capabilities(root)["code_sessions"]


def test_beam_search_releases_only_live_handles_on_exception(lean_project):
    root, file = lean_project(CODE)
    s = Client()

    async def check():
        with pytest.raises(RuntimeError, match="aborted"):
            async with beam_search(s, file, line=0, character=20, tactic="skip") as tree:
                parent = tree.root
                left = await tree.step(parent, "skip")
                right = await tree.step(parent, "skip", linear=True)
                assert right.tactics == ("skip", "skip")
                with pytest.raises(ValueError):
                    await tree.step(parent, "skip")
                await tree.release(left)
                await tree.release(left)
                raise RuntimeError("aborted")
        with pytest.raises(ValueError):
            await tree.step(right, "skip")

    asyncio.run(check())
    assert [name for name, _ in s.calls] == [
        "lean_sync",
        "lean_run_at_handle",
        "lean_run_with",
        "lean_run_with_linear",
        "lean_release",
        "lean_release",
    ]
    assert [a["handle"]["id"] for n, a in s.calls if n == "lean_release"] == [3, 4]
    assert all(a["path"] == "Demo/Main.lean" for n, a in s.calls)


def test_beam_search_detects_source_change(lean_project):
    _, file = lean_project(CODE)
    s = Client()

    async def change():
        async with beam_search(s, file, line=0, character=20, tactic="skip") as tree:
            file.write_text("changed")
            with pytest.raises(RuntimeError, match="changed"):
                await tree.step(tree.root, "skip")

    asyncio.run(change())
    assert s.calls[-1][0] == "lean_release"


def test_refresh_retires_all_workers_and_publishes_after_importers(lean_project, fake_backend):
    root, file = lean_project("theorem t : True := trivial")
    dep = file.with_name("Dep.lean")
    dep.write_text("def dep := 42")
    state = fake_backend()
    p = LeanProbe()
    p.check_code("example : True := trivial", cwd=root, generation="before")
    p.check_target(file, theorem_id="t")
    session = p.proof_state_from_code(CODE, cwd=root)["session_id"]
    assert len(state["servers"]) == 3
    s = Client()

    def during_refresh():
        assert all(w.killed for w in state["servers"])
        assert p.check_code(CODE, cwd=root)["error_code"] == "dependency_refresh"
        assert p.tactic_step(session, 5, "trivial")["error_code"] == "unknown_session"

    s.before = during_refresh
    r = asyncio.run(refresh_dependencies(p, s, cwd=root, checkpoints=[dep], importers=[file], generation="after"))
    assert [name for name, _ in s.calls] == ["lean_refresh", "lean_save", "lean_refresh"]
    assert r["generation"] == "after" and p.capabilities(root)["generation"] == "after"
    with pytest.raises(ValueError, match="new nonempty"):
        asyncio.run(refresh_dependencies(p, s, cwd=root, importers=[file], generation="after"))
    assert len(s.calls) == 3


@pytest.mark.parametrize("mode", ["fail", "cancel", "edit", "close"])
def test_failed_refresh_prevents_warm_reuse_until_recovery(mode, lean_project, fake_backend):
    root, file = lean_project(CODE)
    fake_backend()
    p = LeanProbe()
    s = Client()

    def interrupt():
        if mode == "fail":
            raise RuntimeError("failed")
        if mode == "cancel":
            raise asyncio.CancelledError
        if mode == "close":
            p.close_project(root)
        if mode == "edit":
            file.write_text("changed")

    s.before = interrupt
    with pytest.raises(asyncio.CancelledError if mode == "cancel" else RuntimeError):
        asyncio.run(refresh_dependencies(p, s, cwd=root, importers=[file]))
    assert p.check_code(CODE, cwd=root, generation="other")["error_code"] == "dependency_refresh"
    s.before = None
    r = asyncio.run(refresh_dependencies(p, s, cwd=root, importers=[file]))
    assert p.capabilities(root)["generation"] == r["generation"]
    assert p.check_code("example : True := trivial", cwd=root)["ok"]
    p.close()


def test_refresh_validates_all_paths_before_any_checkpoint(lean_project, tmp_path):
    root, file = lean_project(CODE)
    outside = tmp_path / "Else.lean"
    outside.write_text(CODE)
    s = Client()
    with pytest.raises(ValueError):
        asyncio.run(refresh_dependencies(LeanProbe(), s, cwd=root, checkpoints=[file], importers=[outside]))
    assert not s.calls


def test_failed_search_close_retains_ownership_for_retry(lean_project, fake_backend, monkeypatch):
    root, _ = lean_project(CODE)
    state = fake_backend()
    p = LeanProbe()
    with pytest.raises(RuntimeError, match="still alive"):
        with p.proof_search(CODE, cwd=root) as tree:
            server = state["servers"][0]
            kill = server.kill
            monkeypatch.setattr(server, "kill", lambda: None)
    monkeypatch.setattr(server, "kill", kill)
    tree.close()
    assert server.killed and not p.capabilities(root)["code_sessions"]


def test_beam_failed_linear_call_never_reuses_parent_or_masks_failure(lean_project):
    _, file = lean_project(CODE)
    client = Client()

    async def check():
        async with beam_search(client, file, line=0, character=20, tactic="skip") as tree:
            client.fail = "lean_run_with_linear"
            try:
                await tree.step(tree.root, "skip", linear=True)
            except RuntimeError:
                client.fail = "lean_release"
                with pytest.raises(ValueError):
                    await tree.step(tree.root, "skip")
                raise

    with pytest.raises(RuntimeError, match="lean_run_with_linear") as failure:
        asyncio.run(check())
    assert "lean_release" in str(failure.value.__cause__)
