"""Use the project's Lean parser and elaborator to audit proof bodies, without editing a file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .errors import AuditError, ErrorCode
from .projects import find_lean_project_root
from .segmentation import LeanIncrementalSegment, segment_file

DEFAULT_AXIOMS = ("propext", "Classical.choice", "Quot.sound")
_PIN = re.compile(r"(?:leanprover/lean4:)?v?(\d+\.\d+\.\d+(?:-rc\d+)?)")


def _settings(root: Path) -> tuple[bytes | None, ...]:
    return tuple(
        p.read_bytes() if p.is_file() else None
        for p in (root / "lean-toolchain", root / "lakefile.toml", root / "lakefile.lean", root / "lake-manifest.json")
    )


@dataclass(frozen=True)
class Target:
    root: Path
    path: Path
    data: bytes
    settings: tuple[bytes | None, ...]
    segment: LeanIncrementalSegment
    source: str

    @property
    def pin(self) -> str:
        return (self.settings[0] or b"").decode().strip()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    def validate(self) -> None:
        if self.path.read_bytes() != self.data or _settings(self.root) != self.settings:
            raise RuntimeError("Source or project settings changed during the check. Discarding results.")

    def after_setup(self) -> Target:
        """Lake may create the first manifest during setup, before any trials."""
        target = self
        if self.settings[-1] is None:
            target = replace(self, settings=(*self.settings[:-1], _settings(self.root)[-1]))
        target.validate()
        return target

    def prepare(self, lake: Path, timeout_s: int, *, require_pin: bool = False) -> Target:
        if self.segment.kind not in ("theorem", "lemma"):
            raise AuditError(ErrorCode.ORIGINAL_DECL_FAILED, "Proof-only checks require a theorem or lemma.")
        if require_pin and not _PIN.fullmatch(self.pin):
            raise AuditError(
                ErrorCode.AUDIT_FAILED, "Verification requires an exact Lean release or RC in lean-toolchain."
            )
        if self.settings[-1] is not None:
            return self
        # Establish the manifest before the audit, never during candidate evaluation.
        result = _lake(self.root, lake, ["--version"], "", timeout_s)
        if result.returncode:
            raise AuditError(ErrorCode.AUDIT_FAILED, "Lake setup failed. " + (result.stderr + result.stdout)[-1500:])
        return self.after_setup()

    @classmethod
    def read(cls, file: str | Path, name: str, cwd: str | Path | None) -> Target:
        path = Path(file).expanduser()
        root = find_lean_project_root(cwd or path)
        if root is None:
            raise AuditError(
                ErrorCode.NO_PROJECT_ROOT, "Lean project root not detected. Supply cwd or an absolute project file."
            )
        if cwd:
            path = root / path
        path = path.resolve()
        if not path.is_file():
            raise AuditError(ErrorCode.FILE_NOT_FOUND, f"Lean file not found: {path}")
        if not path.is_relative_to(root) or path.suffix != ".lean":
            raise ValueError("Choose a saved .lean file inside the project.")
        data = path.read_bytes()
        text = data.decode("utf-8").replace("\r\n", "\n")
        matches = [s for s in segment_file(text)[1] if s.name and s.name == name]
        if len(matches) != 1:
            raise AuditError(
                ErrorCode.TARGET_NOT_FOUND, f"Expected one declaration named {name!r} as written, found {len(matches)}."
            )
        return cls(root, path, data, _settings(root), matches[0], text)


def _lake(root: Path, lake: Path, args: list[str], text: str, timeout: int) -> subprocess.CompletedProcess[str]:
    """Keep project chatter off MCP stdout. Retire the Lake/Lean process group on timeout."""
    command = [str(lake), "env", "lean", *args]
    with subprocess.Popen(
        command,
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=os.name == "posix",
    ) as proc:
        try:
            out, err = proc.communicate(text, timeout=timeout)
        except BaseException:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait()
            raise
        return subprocess.CompletedProcess(command, proc.returncode, out, err)


@dataclass(frozen=True)
class Audit:
    version: str
    name: str
    signature: str
    end: int
    rows: list[dict[str, Any]]

    def replace(self, target: Target, proof: str) -> str:
        # Lean uses UTF-8 byte offsets. Python string indices count code points.
        tail = target.source[target.segment.start :].encode()[self.end :].decode()
        return target.source[: target.segment.start] + self.signature + proof + "\n" + tail


def inspect_proofs(target: Target, proofs: list[str], lake: Path, timeout_s: int) -> Audit:
    seg = target.segment
    pin = _PIN.fullmatch(target.pin)
    relative = target.path.relative_to(target.root)
    marker = f"LeanProbe-{uuid.uuid4().hex}:"
    declaration = target.source[seg.start : seg.end]
    request = {
        "file": relative.as_posix(),
        "moduleName": ".".join(relative.with_suffix("").parts),
        "before": target.source[: seg.start],
        "declaration": declaration,
        "lineOffset": seg.start_line - 1,
        "name": seg.name,
        "proofs": proofs,
        "marker": marker,
    }
    result = _lake(
        target.root,
        lake,
        ["--run", str(Path(__file__).with_name("Inspect.lean"))],
        json.dumps(request, ensure_ascii=False) + "\n",
        timeout_s,
    )
    records = [s[len(marker) :] for s in result.stdout.split("\n") if s.startswith(marker)]
    if result.returncode or len(records) != 1:
        raise AuditError(
            ErrorCode.AUDIT_FAILED, "Lean proof audit failed. " + (result.stderr + result.stdout).strip()[-1500:]
        )
    payload = json.loads(records[0])
    if "error" in payload:
        phase = payload.get("phase", "setup")
        code = {
            "header": ErrorCode.HEADER_FAILED,
            "prefix": ErrorCode.PRIOR_DECL_FAILED,
            "declaration": ErrorCode.ORIGINAL_DECL_FAILED,
        }.get(phase, ErrorCode.AUDIT_FAILED)
        raise AuditError(code, f"Lean audit failed during {phase}. {payload['error']}")
    audit = Audit(**payload)
    if pin and audit.version != pin[1]:
        raise AuditError(ErrorCode.AUDIT_FAILED, f"Project pins {target.pin}, but Lake ran Lean {audit.version}.")
    if (
        not audit.signature
        or not declaration.startswith(audit.signature)
        or not (len(audit.signature.encode()) < audit.end <= len(declaration.encode()))
        or len(audit.rows) != len(proofs)
    ):
        raise RuntimeError("Incomplete Lean audit or inconsistent declaration range.")
    target.validate()
    return audit


def verdict(row: dict[str, Any], allowed: set[str] | None, measure: bool) -> dict[str, Any]:
    if "error" in row:
        return {"ok": False, "error": row["error"], "axioms": None, "heartbeats": None}
    axioms = row["axioms"]
    forbidden = sorted(a for a in axioms if a == "sorryAx" or (allowed is not None and a not in allowed))
    return {
        "ok": not forbidden,
        "error": "Disallowed axiom dependencies: " + ", ".join(forbidden) if forbidden else "",
        "axioms": axioms,
        "heartbeats": row["heartbeats"] if measure else None,
    }
