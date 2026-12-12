"""Optional asyncio bridge from LeanProbe declaration names to Lean Beam MCP.

Only explicit calls start Beam. No LeanInteract worker is needed. Keep Beam's
native result semantics: a successful probe can leave goals or use placeholders.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .audit import Target, _settings
from .probe import LeanProbe
from .projects import find_lean_project_root
from .search import Branch


async def _call(session: ClientSession, tool: str, workspace: dict[str, str], **kwargs: Any) -> dict[str, Any]:
    response = await session.call_tool(tool, {"workspace": workspace, **kwargs})
    data = response.structuredContent
    if response.isError:
        raise RuntimeError(f"Beam {tool} failed: {data or response.content}")
    if not isinstance(data, dict) or data.get("workspace") != workspace:
        raise RuntimeError(f"Missing or mismatched Beam workspace in {tool} result")
    return data


@asynccontextmanager
async def beam_session(command: str | None = None, *, timeout_s: int = 600) -> AsyncIterator[ClientSession]:
    """Start one installed Beam server and keep it warm across calls in this context."""
    command = command or os.environ.get("LEAN_PROBE_BEAM_PATH") or "lean-beam-mcp"
    if not shutil.which(command):
        raise RuntimeError(f"Cannot find {command!r}. Install lean-beam-mcp or set LEAN_PROBE_BEAM_PATH.")
    env = {k: os.environ[k] for k in ("ELAN_HOME", "LEAN_NUM_THREADS") if k in os.environ}
    params = StdioServerParameters(command=command, env=env)
    async with (
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=timeout_s)) as session,
    ):
        await session.initialize()
        yield session


@dataclass(frozen=True)
class BeamBatch:
    """The synchronized document and native Beam responses, in input order."""

    sync: dict[str, Any]
    line: int  # zero-based LSP line at the start of the declaration
    results: list[dict[str, Any]]


async def run_at_target(
    session: ClientSession,
    file_path: str | Path,
    *,
    theorem_id: str,
    commands: Sequence[str],
    cwd: str | Path | None = None,
    parallelism: int = 8,
    refresh: bool = False,
) -> BeamBatch:
    """Try independent commands at one unambiguous saved declaration in Beam.

    Pass a connected Beam MCP session. Each command is a full Lean command,
    e.g. a replacement theorem. The name locates the context only. Beam's
    ``success`` is execution feedback, never a proof certificate. Transport,
    snapshot and protocol failures abort the batch. Use ``refresh=True`` to
    reopen an importer after checkpointing its dependencies.
    """
    if isinstance(commands, str):
        raise ValueError("Pass a sequence of commands, not a string.")
    commands = tuple(commands)
    if not commands or any(not isinstance(c, str) or not c.strip() for c in commands):
        raise ValueError("Pass a nonempty sequence of Lean commands.")
    if parallelism < 1:
        raise ValueError("parallelism must be positive")
    target = Target.read(file_path, theorem_id, cwd)
    root, path = target.root, target.path
    line = target.segment.start_line - 1
    workspace = {"root": str(root)}
    relative = path.relative_to(root).as_posix()

    async def call(tool: str, **kwargs: Any) -> dict[str, Any]:
        return await _call(session, tool, workspace, path=relative, **kwargs)

    sync = await call("lean_refresh" if refresh else "lean_sync")
    version = sync.get("version")
    target = target.after_setup()
    if sync.get("path") != relative or type(version) is not int or version < 0:
        raise RuntimeError("Beam document changed or has no version. Resolve the target again.")

    async def trial(command: str) -> dict[str, Any]:
        result = await call("lean_run_at", version=version, line=line, character=0, text=command)
        if not isinstance(result.get("success"), bool) or not isinstance(result.get("messages"), list):
            raise RuntimeError("Unexpected Beam lean_run_at result")
        return result

    results = []
    for start in range(0, len(commands), parallelism):
        # Drain the entire wave even if one request failed before reusing the session.
        wave = await asyncio.gather(*(trial(c) for c in commands[start : start + parallelism]), return_exceptions=True)
        for item in wave:
            if isinstance(item, BaseException):
                raise item
            results.append(item)
    end = await call("lean_update")
    target.validate()
    if end.get("path", relative) != relative or end.get("version") != version or end.get("changed") is not False:
        raise RuntimeError("Beam document changed during the batch. Discarding results.")
    return BeamBatch(sync, line, results)


async def refresh_dependencies(
    probe: LeanProbe,
    session: ClientSession,
    *,
    cwd: str | Path,
    importers: Sequence[str | Path],
    checkpoints: Sequence[str | Path] = (),
    generation: str | None = None,
) -> dict[str, Any]:
    """Optionally save dependencies in order, refresh importers, then publish a new generation.

    Checkpoints write Beam build artifacts. After partial failure or cancellation, retry the
    refresh, or prepare the artifacts externally and call probe.close_project before reuse.
    """
    root = find_lean_project_root(cwd)
    if root is None or not importers or isinstance(importers, (str, Path)) or isinstance(checkpoints, (str, Path)):
        raise ValueError("Supply a Lake root, a nonempty importer list and optional checkpoint list.")
    workspace = {"root": str(root)}
    paths = [(root / p).resolve(strict=True) for p in (*checkpoints, *importers)]
    if any(not p.is_file() or not p.is_relative_to(root) or p.suffix != ".lean" for p in paths):
        raise ValueError("Use saved project .lean files.")
    sources = {p: p.read_bytes() for p in paths}
    settings = _settings(root)
    token = uuid.uuid4().hex if generation is None else generation
    saved = []
    refreshed = []
    with probe._dependency_refresh(root, token):
        for i, p in enumerate(paths):
            path = p.relative_to(root).as_posix()
            data = await _call(session, "lean_refresh", workspace, path=path)
            if data.get("path") != path or type(data.get("version")) is not int:
                raise RuntimeError("Beam refresh returned a mismatched document.")
            if i < len(checkpoints):
                if p.read_bytes() != sources[p]:
                    raise RuntimeError("Dependency changed before checkpoint.")
                result = await _call(session, "lean_save", workspace, path=path)
                if result.get("path") != path or not result.get("olean") or result.get("version") != data["version"]:
                    raise RuntimeError("Beam did not confirm the requested checkpoint.")
                saved.append(result)
            else:
                refreshed.append(data)
        if _settings(root) != settings or any(p.read_bytes() != source for p, source in sources.items()):
            raise RuntimeError("Source changed during dependency refresh. Retry with the saved files.")
    return {"generation": token, "checkpoints": saved, "importers": refreshed}


class BeamSearch:
    """Own Beam handles for one saved file. Successful execution can still leave open goals."""

    def __init__(self, session: ClientSession, workspace: dict[str, str], path: Path):
        self._session = session
        self._workspace = workspace
        self._path = path
        self._relative = path.relative_to(workspace["root"]).as_posix()
        self._source = path.read_bytes()
        self._handles: dict[Branch, dict[str, Any]] = {}
        self._uncertain: set[Branch] = set()
        self._lock = asyncio.Lock()
        self._closed = False
        self.root: Branch

    def _keep(self, steps: tuple[str, ...], result: dict[str, Any]) -> Branch:
        handle = result.pop("next_handle", None)
        branch = Branch(steps, result)
        if handle is not None:
            self._handles[branch] = handle
        if self._path.read_bytes() != self._source:
            raise RuntimeError("Beam document changed. Reopen the search.")
        return branch

    async def step(self, parent: Branch, tactic: str, *, linear: bool = False) -> Branch:
        """Branch from a retained state or consume it with Beam's linear continuation."""
        async with self._lock:
            if self._closed or parent not in self._handles or parent in self._uncertain or not tactic.strip():
                raise ValueError("Expected an active branch and a nonempty tactic.")
            if self._path.read_bytes() != self._source:
                raise RuntimeError("Beam document changed. Reopen the search.")
            tool = "lean_run_with_linear" if linear else "lean_run_with"
            try:
                result = await _call(
                    self._session, tool, self._workspace, path=self._relative, handle=self._handles[parent], text=tactic
                )
            except BaseException:
                # A lost response cannot tell us whether Beam consumed the
                # parent. Retain it for cleanup only, never for another step.
                if linear:
                    self._uncertain.add(parent)
                raise
            if linear:
                del self._handles[parent]
            return self._keep((*parent.tactics, tactic), result)

    async def release(self, branch: Branch) -> None:
        async with self._lock:
            if branch in self._handles:
                await _call(
                    self._session, "lean_release", self._workspace, path=self._relative, handle=self._handles[branch]
                )
                del self._handles[branch]
                self._uncertain.discard(branch)

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            branches = list(self._handles)
        errors = []
        for branch in branches:
            try:
                await self.release(branch)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError(f"Could not release all Beam handles: {errors}")


@asynccontextmanager
async def beam_search(
    session: ClientSession,
    file_path: str | Path,
    *,
    line: int,
    character: int,
    tactic: str,
    cwd: str | Path | None = None,
) -> AsyncIterator[BeamSearch]:
    """Mint a root at a zero-based LSP position and release every retained handle on exit."""
    file = Path(file_path).expanduser()
    root = find_lean_project_root(cwd or file)
    if root is None or line < 0 or character < 0 or not tactic.strip():
        raise ValueError("Supply an in-project position and initial tactic.")
    path = (root / file if cwd else file).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix != ".lean" or not path.is_file():
        raise ValueError("Expected a saved project file.")
    relative = path.relative_to(root).as_posix()
    workspace = {"root": str(root)}
    tree = BeamSearch(session, workspace, path)
    sync = await _call(session, "lean_sync", workspace, path=relative)
    if sync.get("path") != relative or type(sync.get("version")) is not int or path.read_bytes() != tree._source:
        raise RuntimeError("Beam document changed or missing version.")
    try:
        result = await _call(
            session,
            "lean_run_at_handle",
            workspace,
            path=relative,
            version=sync["version"],
            line=line,
            character=character,
            text=tactic,
        )
        tree.root = tree._keep((tactic,), result)
        if tree.root not in tree._handles:
            raise RuntimeError(f"Beam did not return a root handle: {result.get('messages')}")
        yield tree
    except BaseException as original:
        try:
            await tree.close()
        except Exception as cleanup:
            raise original from cleanup
        raise
    else:
        await tree.close()
