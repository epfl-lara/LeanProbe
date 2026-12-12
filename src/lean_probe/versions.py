"""Fresh Lean checks against independently built, pinned Lake workspaces."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .audit import DEFAULT_AXIOMS, Target, _lake, inspect_proofs, verdict
from .errors import _error_code_for_exception, hint_for_code


def verify_versions(
    file: str | Path,
    *,
    theorem_id: str,
    proof: str,
    projects: Sequence[str | Path],
    allowed_axioms: Sequence[str] = DEFAULT_AXIOMS,
    parallelism: int = 1,
    timeout_s: int = 120,
    lake_path: str | Path = "lake",
) -> dict[str, Any]:
    """Audit one term and compile the entire modified file in each project, in input order."""
    if isinstance(projects, (str, Path)) or not projects or Path(file).is_absolute():
        raise ValueError("Supply a project-relative file and a sequence of prepared Lake roots.")
    if not proof.strip() or timeout_s <= 0 or parallelism < 1 or isinstance(allowed_axioms, str):
        raise ValueError("Pass a proof, a list of allowed axioms and positive timeout and parallelism.")
    roots = [Path(p).expanduser().resolve() for p in projects]
    if len(roots) != len(set(roots)):
        raise ValueError("Each project must be a distinct Lake root.")
    proof = proof.strip()
    lake = Path(lake_path)
    allowed = set(allowed_axioms)

    def one(root: Path) -> tuple[dict[str, Any], Target | None]:
        row: dict[str, Any] = {"project_root": str(root), "success": False, "ok": False, "file_checked": False}
        target = None
        try:
            target = Target.read(file, theorem_id, root)
            if target.root != root:
                raise ValueError("The project path must be the exact Lake root.")
            row.update(source_sha256=target.sha256, toolchain=target.pin)
            target = target.prepare(lake, timeout_s, require_pin=True)
            audit = inspect_proofs(target, [proof], lake, timeout_s)
            row.update(
                lean_version=audit.version,
                declaration=audit.name,
                signature_sha256=hashlib.sha256(audit.signature.encode()).hexdigest(),
            )
            row.update(verdict(audit.rows[0], allowed, True))
            if not row["ok"]:
                row["success"] = True
                return row, target
            text = audit.replace(target, proof)
            # A successful exit alone can mean Lean saw #exit and skipped the
            # rest of the file. Require a fresh end-of-input receipt.
            marker = f"LeanProbe-{uuid.uuid4().hex}"
            compiled = _lake(root, lake, ["--stdin", "--json"], text + f'\n#check "{marker}"\n', timeout_s)
            target.validate()
            messages = []
            complete = False
            for line in compiled.stdout.splitlines():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("severity") == "information" and marker in str(msg.get("data", "")):
                    complete = True
                elif msg.get("severity"):
                    messages.append(msg)
            errors = [m for m in messages if m["severity"] == "error"]
            if compiled.returncode and (compiled.returncode != 1 or not errors):
                raise RuntimeError("Lean process failed. " + (compiled.stderr + compiled.stdout).strip()[-1500:])
            if not complete and not errors:
                raise RuntimeError("Lean did not confirm reaching the end of the file. Check for #exit.")
            row.update(
                success=True,
                ok=compiled.returncode == 0 and not errors,
                file_checked=True,
                returncode=compiled.returncode,
                messages=(errors or messages)[:12],
                error=str(errors[0].get("data", "Lean error")) if errors else "",
            )
        except Exception as exc:
            row.update(success=False, ok=False, error_code=_error_code_for_exception(exc), error=str(exc))
        return row, target

    with ThreadPoolExecutor(max_workers=min(parallelism, len(roots))) as workers:
        outcomes = list(workers.map(one, roots))
    rows = []
    for row, target in outcomes:
        if target is not None and row["success"]:
            try:
                target.validate()
            except (OSError, RuntimeError) as exc:
                row.update(success=False, ok=False, error_code=_error_code_for_exception(exc), error=str(exc))
        if not row["success"]:
            row["hint"] = hint_for_code(row["error_code"])
        rows.append(row)
    statements = {(r["declaration"], r["signature_sha256"]) for r in rows if "declaration" in r}
    success = all(r["success"] for r in rows)
    result = {
        "action": "verify_versions",
        "success": success,
        "ok": success and len(statements) == 1 and all(r["ok"] for r in rows),
        "error": "Saved signatures or names differ across projects." if len(statements) > 1 else "",
        "results": rows,
    }
    if not success:
        first = next(row for row in rows if not row["success"])
        result.update({key: first[key] for key in ("error", "error_code", "hint")})
    return result
