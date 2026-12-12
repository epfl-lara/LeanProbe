"""The Python bridge uses an existing MCP session without starting a REPL."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from lean_probe.beam import run_at_target


class _Beam:
    def __init__(self):
        self.calls = []
        self.active = self.peak = 0
        self.version = 4
        self.changed = False

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        data = {"workspace": args["workspace"]}
        if name in ("lean_sync", "lean_refresh"):
            data.update(version=4, path=args["path"])
        elif name == "lean_update":
            data.update(version=self.version, changed=self.changed)
        else:
            assert name == "lean_run_at"
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            text = args["text"]
            if text == "stale":
                return SimpleNamespace(isError=True, structuredContent={"code": "contentModified"})
            if text == "unknown":
                return SimpleNamespace(isError=False, structuredContent=data)
            data.update(success=text != "bad", messages=[{"text": text}])
        return SimpleNamespace(isError=False, structuredContent=data)


def test_beam_batch_uses_saved_position_and_keeps_execution_results(lean_project):
    project, target = lean_project("import Std\n\n/-- doc -/\n@[simp]\ntheorem trial : True := trivial\n")
    session = _Beam()
    commands = ["good", "bad", "sorry", "good", "other"]
    batch = asyncio.run(
        run_at_target(session, "Demo/Main.lean", theorem_id="trial", cwd=project, commands=commands, parallelism=2)
    )
    assert batch.line == 2 and batch.sync["version"] == 4
    assert [r["messages"][0]["text"] for r in batch.results] == commands
    assert not batch.results[1]["success"]
    assert "ok" not in batch.results[2]
    assert session.peak == 2
    assert [name for name, _ in session.calls] == ["lean_sync", *(["lean_run_at"] * len(commands)), "lean_update"]
    for _, args in session.calls[1:-1]:
        assert args["workspace"] == {"root": str(project.resolve())}
        assert args["path"] == target.relative_to(project).as_posix()
        assert (args["version"], args["line"], args["character"]) == (4, 2, 0)


@pytest.mark.parametrize("mode", ["edit", "version", "changed", "stale", "unknown"])
def test_beam_discards_inconsistent_or_failed_batches(mode, lean_project):
    _, target = lean_project("theorem t : True := trivial\n")

    class EditingBeam(_Beam):
        async def call_tool(self, name, args):
            result = await super().call_tool(name, args)
            if name == "lean_run_at" and mode == "edit":
                target.write_text("\ntheorem t : True := trivial\n", encoding="utf-8")
            return result

    session = EditingBeam()
    if mode == "version":
        session.version += 1
    session.changed = mode == "changed"
    with pytest.raises(RuntimeError, match="changed|contentModified|Unexpected"):
        asyncio.run(run_at_target(session, target, theorem_id="t", commands=[mode, "other"], refresh=True))
    assert session.calls[0][0] == "lean_refresh"
    assert session.active == 0


def test_beam_requires_unique_exact_target_inside_workspace(lean_project, tmp_path):
    project, target = lean_project("namespace A\ntheorem t : True := trivial\nend A\ntheorem t : True := trivial\n")
    outside = tmp_path / "Other.lean"
    outside.write_text("theorem t : True := trivial\n")
    session = _Beam()
    for name, file in [("t", target), ("missing", target), ("t", outside)]:
        with pytest.raises(ValueError):
            asyncio.run(run_at_target(session, file, theorem_id=name, commands=["trial"], cwd=project))
    assert not session.calls


@pytest.mark.parametrize(("commands", "limit"), [([], 1), ([" "], 1), ("wrong", 1), (["x"], 0)])
def test_beam_requires_nonempty_batch_and_positive_limit(lean_project, commands, limit):
    _, target = lean_project("theorem t : True := trivial\n")
    with pytest.raises(ValueError):
        asyncio.run(run_at_target(_Beam(), target, theorem_id="t", commands=commands, parallelism=limit))
