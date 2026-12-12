"""Optional asyncio bridge from LeanProbe declaration names to Lean Beam MCP.

Only explicit calls start Beam. No LeanInteract worker is needed. Keep Beam's
native result semantics: a successful probe can leave goals or use placeholders.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .projects import find_lean_project_root
from .segmentation import segment_file


@asynccontextmanager
async def beam_session(command: str = "lean-beam-mcp", *, timeout_s: int = 600) -> AsyncIterator[ClientSession]:
    """Start one installed Beam server and keep it warm across calls in this context."""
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
    file = Path(file_path).expanduser()
    root = find_lean_project_root(cwd or file)
    if root is None:
        raise ValueError("No Lake project found. Supply cwd or an absolute project file.")
    path = (root / file if cwd else file).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix != ".lean" or not path.is_file():
        raise ValueError("Beam requires a saved .lean file inside the workspace.")
    source = path.read_bytes()
    _, segments = segment_file(source.decode("utf-8").replace("\r\n", "\n"))
    matches = [s for s in segments if s.name and s.name == theorem_id]
    if len(matches) != 1:
        raise ValueError(f"Expected one declaration named {theorem_id!r} as written, found {len(matches)}.")
    line = matches[0].start_line - 1
    workspace = {"root": str(root)}
    document = {"workspace": workspace, "path": path.relative_to(root).as_posix()}

    async def call(tool: str, **kwargs: Any) -> dict[str, Any]:
        response = await session.call_tool(tool, {**document, **kwargs})
        data = response.structuredContent
        if response.isError:
            raise RuntimeError(f"Beam {tool} failed: {data or response.content}")
        if not isinstance(data, dict) or data.get("workspace") != workspace:
            raise RuntimeError(f"Missing or mismatched Beam workspace in {tool} result")
        return data

    sync = await call("lean_refresh" if refresh else "lean_sync")
    version = sync.get("version")
    if sync.get("path") != document["path"] or type(version) is not int or version < 0 or path.read_bytes() != source:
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
    if end.get("version") != version or end.get("changed") is not False or path.read_bytes() != source:
        raise RuntimeError("Beam document changed during the batch. Discarding results.")
    return BeamBatch(sync, line, results)
