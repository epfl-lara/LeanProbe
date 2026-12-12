"""Owned proof-state branches. Search strategy and final verification stay with the caller."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .errors import ErrorCode

if TYPE_CHECKING:
    from .probe import LeanProbe


@dataclass(frozen=True, eq=False)
class Branch:
    """One search result. Object identity prevents mixing states from different searches."""

    tactics: tuple[str, ...]
    result: dict[str, Any]


class ProofSearch:
    """Manage the states of a single LeanInteract REPL with a context manager."""

    def __init__(self, probe: LeanProbe, code: str, *, cwd: str | Path | None, generation: str | None, timeout_s: int):
        self._probe = probe
        self._code = code
        self._cwd = cwd
        self._generation = generation
        self._timeout = timeout_s
        self._session: str | None = None
        self._states: dict[Branch, int] = {}
        self.roots: tuple[Branch, ...] = ()

    def __enter__(self) -> ProofSearch:
        if self._session:
            raise RuntimeError("Proof search already open.")
        opened = self._probe.proof_state_from_code(
            self._code, cwd=self._cwd, generation=self._generation, timeout_s=self._timeout
        )
        self._session = opened.get("session_id")
        try:
            if not self._session or not opened.get("ok"):
                raise RuntimeError(f"Could not open a proof state: {opened.get('error') or opened.get('messages')}")
            self.roots = tuple(Branch((), s) for s in opened["sorries"])
            self._states = {b: b.result["proof_state"] for b in self.roots}
            return self
        except BaseException:
            self.close()
            raise

    @property
    def root(self) -> Branch:
        if len(self.roots) != 1:
            raise ValueError("Expected one hole. Choose a branch from roots.")
        return self.roots[0]

    def step(self, parent: Branch, tactic: str, *, linear: bool = False) -> Branch:
        """Fork by default. A linear step retires its parent, even on tactic rejection."""
        if not self._session or parent not in self._states:
            raise ValueError("Inactive or foreign proof branch.")
        if not tactic.strip():
            raise ValueError("Supply a tactic.")
        result = self._probe.tactic_step(self._session, self._states[parent], tactic, timeout_s=self._timeout)
        if linear:
            self.release(parent)
        if not result["success"]:
            if result.get("error_code") in (ErrorCode.UNKNOWN_SESSION, ErrorCode.SESSION_DEAD):
                self._states.clear()
            raise RuntimeError(result["error"])
        child = Branch((*parent.tactics, tactic), result)
        if (
            isinstance(result.get("proof_state"), int)
            and result.get("goals")
            and not any(m.get("severity") == "error" for m in result.get("messages", []))
        ):
            self._states[child] = result["proof_state"]
        return child

    def release(self, branch: Branch) -> None:
        """Forget a branch locally. LeanInteract reclaims all states when the session closes."""
        self._states.pop(branch, None)

    def close(self) -> None:
        if self._session is not None:
            result = self._probe.close_state(self._session)
            if not result["success"] and result.get("error_code") != ErrorCode.UNKNOWN_SESSION:
                raise RuntimeError(result["error"])
            self._session = None
        self._states.clear()
        self.roots = ()

    def __exit__(self, *exc: Any) -> None:
        self.close()
