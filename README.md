# LeanProbe

[![PyPI](https://img.shields.io/pypi/v/lean-probe.svg)](https://pypi.org/project/lean-probe/)
[![CI](https://github.com/epfl-lara/LeanProbe/actions/workflows/ci.yml/badge.svg)](https://github.com/epfl-lara/LeanProbe/actions/workflows/ci.yml)

**Try Lean 4 proofs without editing the file.** Compare proof terms from Python, the CLI or an MCP client.
Reuse a [LeanInteract](https://github.com/augustepoiroux/LeanInteract) session for quick retries or run trials in parallel with [Lean Beam](#leanprobe-and-lean-beam).

[Quickstart](#quickstart) · [What stays warm?](#what-stays-warm) · [Compare proofs](#compare-proofs) · [Lean Beam](#leanprobe-and-lean-beam) · [Tools](#tools)

<a name="warm-worker-lifecycle-and-freshness"></a>

## What stays warm?

The first `check_target` loads imports and checks every declaration before the theorem.
Keep the same Python instance or MCP server running and each retry starts at the theorem.

![One prepared Lean environment branches into three attempts at addition commutativity. rfl fails. Nat.add_comm and omega both work.](https://raw.githubusercontent.com/epfl-lara/LeanProbe/main/docs/warm-checks.svg)

| What changed? | What to do |
|---|---|
| Just the proof | Keep the session and try another proof. |
| Earlier lines in the file | Save and retry. LeanProbe reuses the unchanged prefix. |
| Imports or toolchain | Rebuild, then pass a new [`generation`](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#refresh-after-a-build). |
| A dependency saved in Beam | [Refresh both engines](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#coordinate-dependency-changes) before retrying. |

LeanProbe rereads the target file but cannot detect rebuilt imports at the same paths.
A new `generation` closes that project's workers, including open proof sessions.

[Worker limits, eviction and recovery](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#worker-limits)

## Quickstart

Start with Python 3.10+ and a built Lake project with a pinned Lean toolchain.

```bash
uv tool install --upgrade lean-probe
lean-probe setup --client codex
```

For Claude Code, use `--client claude`. Restart the client to load the tools.
You can also try a check from the project root. The first call may build a matching REPL.

```bash
lean-probe check \
  --code 'example : 2 + 2 = 4 := rfl'
```

[Manual setup and other clients](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#connect-a-client) · [Install alongside Beam](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#install-and-connect)

## Compare proofs

Run `python -m pip install -U lean-probe` in your Python environment.
Save this example in `Demo/Main.lean`.

```lean
import Std

theorem add_flip (a b : Nat) :
    a + b = b + a := by sorry
```

From the project root, pass **proof terms only** to `check_many`. Lean checks that the statement stays fixed
and reports which axioms each proof uses.

```python
from lean_probe import LeanProbe

probe = LeanProbe()
try:
    batch = probe.check_many(
        "Demo/Main.lean",
        theorem_id="add_flip",
        proofs=[
            "by rfl",
            "Nat.add_comm a b",
            "by omega",
        ],
        measure_heartbeats=True,
    )
finally:
    probe.close()

for r in batch["results"]:
    print(r["status"], r["heartbeats"])
```

| Proof | Result | Heartbeats |
|---|---|---:|
| `by rfl` | Rejected | — |
| `Nat.add_comm a b` | Accepted | 14 |
| `by omega` | Accepted | 59 |

`rfl` fails because the two sides aren't definitionally equal. The batch has `ok=false`, but `best_index=1`
points to the cheaper of the two accepted proofs. These heartbeat estimates come from Lean 4.35.0.

[Check one declaration](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#check-one-declaration) · [Axiom policy and timeouts](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#compare-proof-terms)

## LeanProbe and Lean Beam

Add `engine="beam"` to the call above to use [Lean Beam](https://github.com/leanprover/lean-beam).
LeanProbe first audits the batch in a fresh Lean process. Beam then tries the eligible proofs in parallel
at the theorem's location in the file.

We also tested the two MCP servers separately on Mathlib. **Beam was faster on batches of new proofs.
LeanProbe was faster on repeats.**

![Median time for eight new commands was 106.50 ms with LeanProbe MCP and 46.43 ms with Beam MCP. Replays took 13.48 ms and 41.40 ms respectively.](https://raw.githubusercontent.com/epfl-lara/LeanProbe/main/docs/beam-comparison.svg)

These are warm MCP checks of complete declarations submitted together on one Linux machine with Lean 4.35.0.
The timings exclude startup and the `check_many` audit.

[Benchmark method and p95](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#measurements) · [Audited batches](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#audited-batches-on-mathlib) · [Lake baseline](https://github.com/epfl-lara/LeanProbe/blob/main/BENCHMARKS.md)

## Tools

| MCP tool | Use it to |
|---|---|
| `lean_check` | Check a standalone snippet |
| `lean_check_target` | Retry one declaration in a file |
| `lean_check_many` | Compare proofs of a fixed statement |
| <a name="verify-across-lean-versions"></a>`lean_verify_versions` | [Check one proof across Lean versions](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#verify-across-lean-versions) |
| `lean_status` | Inspect live workers |
| <a name="branch-a-proof-search"></a>`lean_proof_state` | [Start a search](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md#branch-a-proof-search) from a `sorry` |
| `lean_tactic` | Try a tactic from a chosen state |
| `lean_close_proof` | Release the session |

For checks, `success` means the tool ran. `ok` means the submitted code passed.
Run only trusted Lean code. Save your chosen proof and run `lake build` for the final project check.

[Agent skill](https://github.com/epfl-lara/LeanProbe/blob/main/src/lean_probe/skill/SKILL.md) · [Usage guide](https://github.com/epfl-lara/LeanProbe/blob/main/docs/guide.md) · [Changelog](https://github.com/epfl-lara/LeanProbe/blob/main/CHANGELOG.md) · [Contributing](https://github.com/epfl-lara/LeanProbe/blob/main/CONTRIBUTING.md)
