"""Drive guarded proof batches with LeanInteract or an explicitly selected Beam session."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .audit import DEFAULT_AXIOMS, Target, inspect_proofs, verdict
from .errors import _error_code_for_exception, hint_for_code

if TYPE_CHECKING:
    from mcp import ClientSession

    from .probe import LeanProbe


def _failed(index: int, error: Exception) -> dict[str, Any]:
    return {
        "index": index,
        "engine_checked": False,
        "success": False,
        "ok": False,
        "status": "error",
        "error_code": _error_code_for_exception(error),
        "error": str(error),
        "heartbeats": None,
        "axioms": None,
    }


def _generation(probe: LeanProbe, target: Target, generation: str | None) -> tuple[str | None, int]:
    with probe._lock:
        active, error = probe._activate_generation(target.root, generation)
        if error:
            raise RuntimeError(error)
        return active, probe._project_epochs.setdefault(str(target.root), 0)


async def check_many(
    probe: LeanProbe,
    file: str | Path,
    *,
    theorem_id: str,
    proofs: Sequence[str],
    engine: str = "lean_interact",
    cwd: str | Path | None = None,
    generation: str | None = None,
    parallelism: int = 8,
    measure_heartbeats: bool = False,
    check_axioms: bool = True,
    allowed_axioms: Sequence[str] = DEFAULT_AXIOMS,
    timeout_s: int = 90,
    session: ClientSession | None = None,
) -> dict[str, Any]:
    """Try proof terms against a fixed declaration. Preserve the input order, including failures."""
    if engine not in {"lean_interact", "beam"} or (session is not None and engine != "beam"):
        raise ValueError("Select lean_interact or beam. Only Beam accepts a connected session.")
    if isinstance(proofs, str) or not proofs or any(not isinstance(p, str) or not p.strip() for p in proofs):
        raise ValueError("Pass a nonempty sequence of nonempty proof terms.")
    if parallelism < 1 or timeout_s <= 0:
        raise ValueError("parallelism and timeout_s must be positive.")
    if isinstance(allowed_axioms, str):
        raise ValueError("Pass a sequence of axiom names.")
    allowed = set(allowed_axioms) if check_axioms else None
    terms = [p.strip() for p in proofs]
    batch: dict[str, Any] = {"action": "check_many", "backend": engine, "target": theorem_id, "best_index": None}
    try:
        target = Target.read(file, theorem_id, cwd)
        identity = _generation(probe, target, generation)
        target = await asyncio.to_thread(target.prepare, probe.lake_path, timeout_s)
        batch.update(file=str(target.path), source_sha256=target.sha256, generation=identity[0], toolchain=target.pin)

        def validate() -> None:
            if _generation(probe, target, None) != identity:
                raise RuntimeError("Project changed during the batch. Discarding results.")
            target.validate()

        audit = await asyncio.to_thread(inspect_proofs, target, terms, probe.lake_path, timeout_s)
        batch.update(lean_version=audit.version, declaration=audit.name)
        validate()
        rows = []
        indices = []
        commands = []
        for i, entry in enumerate(audit.rows):
            row = verdict(entry, allowed, measure_heartbeats)
            row.update(index=i, success=True, status="rejected", engine_checked=False)
            rows.append(row)
            if row["ok"]:
                indices.append(i)
                commands.append(audit.signature + terms[i] + "\n")

        def run_local() -> list[dict[str, Any]]:
            with probe._lock:
                validate()
                results = []
                for command in commands:
                    results.append(
                        probe.check_target(
                            target.path,
                            theorem_id=theorem_id,
                            replacement=command,
                            timeout_s=timeout_s,
                            cwd=target.root,
                        )
                    )
                return results

        async def run_beam() -> list[dict[str, Any]]:
            from .beam import beam_session, run_at_target

            async def run(client: ClientSession) -> list[dict[str, Any]]:
                result = await run_at_target(
                    client,
                    target.path,
                    theorem_id=theorem_id,
                    commands=commands,
                    parallelism=parallelism,
                    cwd=target.root,
                )
                batch["beam_version"] = result.sync["version"]
                return result.results

            if session is not None:
                return await run(session)
            async with beam_session(timeout_s=timeout_s) as client:
                return await run(client)

        if commands:
            raw = await run_beam() if engine == "beam" else await asyncio.to_thread(run_local)
            for i, result in zip(indices, raw, strict=True):
                messages = result.get("messages", [])
                if engine == "beam":
                    success = True
                    ok = (
                        result["success"]
                        and "proof_state" not in result
                        and not any(
                            m.get("severity") == "error" or "uses `sorry`" in m.get("text", "") for m in messages
                        )
                    )
                else:
                    success = result["success"]
                    ok = success and result["ok"]
                rows[i].update(
                    engine_checked=True,
                    success=success,
                    ok=ok,
                    messages=messages,
                    status="accepted" if ok else "rejected" if success else "error",
                    error=result.get("error", ""),
                    error_code=result.get("error_code", ""),
                )
        validate()
        batch.update(success=all(r["success"] for r in rows), ok=all(r["ok"] for r in rows), results=rows)
        if not batch["success"]:
            first = next(row for row in rows if not row["success"])
            batch.update(error=first["error"], error_code=first["error_code"], hint=hint_for_code(first["error_code"]))
        if measure_heartbeats:
            best = min((r for r in rows if r["ok"]), key=lambda r: r["heartbeats"], default=None)
            if best is not None:
                batch["best_index"] = best["index"]
    except Exception as exc:
        # MCP wraps stdio and client failures in nested AnyIO task groups.
        # Report the actionable underlying error, also on Python 3.10.
        nested: Sequence[BaseException]
        while len(nested := getattr(exc, "exceptions", ())) == 1 and isinstance(nested[0], Exception):
            exc = nested[0]
        batch.update(
            success=False,
            ok=False,
            error=str(exc),
            error_code=_error_code_for_exception(exc),
            hint=hint_for_code(_error_code_for_exception(exc)),
            results=[_failed(i, exc) for i in range(len(terms))],
        )
    return batch
