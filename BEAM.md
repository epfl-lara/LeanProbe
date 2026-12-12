# LeanProbe and Lean Beam

Use **LeanProbe** for Python proof search, snippets with no source file, named
declaration checks, and repeated trials. Use **Beam** for navigation in a saved
project, module checkpoints, and groups of new candidates that can run together.
The [measurements](#measurements) show why both paths are useful.

## Install and connect

Use a built Lake project with a pinned `lean-toolchain`. Install into a persistent environment and choose a client.

```bash
uv tool install --upgrade lean-probe
lean-probe setup --client codex --dry-run
lean-probe setup --client codex
```

Use `--client claude` for Claude Code. If Beam is already registered, keep it.
To register both from scratch, follow [Beam's setup guide](https://github.com/leanprover/lean-beam/blob/main/docs/SETUP.md)
for the project's exact toolchain, put `lean-beam-mcp` on PATH and run
`lean-probe setup --client codex --with-beam`. Restart the client. Confirm
`lean_status` finds your Lake root and Beam's `lean_sync` can open a project file.

- Setup runs the client's CLI and installs or refreshes the bundled LeanProbe
  skill. It leaves same-name server entries alone, including disabled entries.
  For a stale interpreter path, inspect the client configuration before replacing
  that registration. A dry run prints the proposed commands without calling the client.
- Registration is per user. A failure can leave earlier steps in place. Correct
  the reported error and rerun setup. A plain package install changes no client
  settings. LeanInteract may fetch and build a matching REPL on first use.
- For manual Codex registration, enable `supports_parallel_tool_calls = true`
  in `[mcp_servers.lean-beam]` for independent trials. Sequence dependent
  continuations. Python batches set concurrency through `parallelism`.
- Beam is optional. The setup flag registers a local executable. It does not
  install Beam or modify the Lean toolchain. Check [Beam's compatibility policy](https://github.com/leanprover/lean-beam/blob/main/docs/COMPATIBILITY.md).
  At the tested revision the standalone window was 4.34–4.37, with 4.34.1,
  4.35.0, 4.36.0 and 4.37.0-rc1 in its validation matrix. A separate LeanProbe
  smoke test succeeded on 4.31.0. [LeanInteract's version list](https://github.com/augustepoiroux/LeanInteract#key-features)
  describes its backend. LeanProbe has no equivalent full test matrix yet.

## Compare proof bodies

Use [`check_many`](README.md#compare-proofs) for a fixed statement. The
fresh Lean audit handles the saved signature and transitive axioms. For
repeated calls, share a running Beam session in Python.

```python
from lean_probe import LeanProbe
from lean_probe.beam import beam_session


async def compare():
    probe = LeanProbe()
    async with beam_session() as session:
        return await probe.acheck_many(
            "Demo/Main.lean", theorem_id="demo",
            proofs=["by trivial", "by exact 0"], engine="beam",
            session=session, measure_heartbeats=True,
        )
```

## Run a named batch of full commands from Python

For Python imports, install `python -m pip install -U lean-probe` in the environment running
your program. A standalone `uv tool` installation has its own interpreter.
Suppose the saved file `Demo/Main.lean` in the current project contains
`theorem demo : True := trivial`. The following tries two commands at that point.

```python
import asyncio

from lean_probe.beam import beam_session, run_at_target


async def main():
    async with beam_session() as session:
        batch = await run_at_target(
            session,
            "Demo/Main.lean",
            theorem_id="demo",
            commands=["theorem demo : True := by trivial", "theorem demo : True := by exact 0"],
            parallelism=2,
        )
        for trial in batch.results:
            print(trial["success"], trial["messages"])


asyncio.run(main())
```

Keep the session open across batches to reuse Beam. You can also pass an
initialized `mcp.ClientSession` connected to Beam. The helper uses the
[Beam MCP protocol](https://github.com/leanprover/lean-beam/blob/main/docs/MCP.md)
and the existing Python MCP dependency. It starts no LeanInteract worker.
It does not connect to another client's running Beam process.

1. Resolve a unique name as written in the saved file using LeanProbe's
   segmenter. It is a source heuristic. Ambiguous names and declarations inside
   mutual blocks are unsupported. With `cwd`, relative paths start at the Lake root.
2. Call `lean_sync` (or `lean_refresh` with `refresh=True`) and use the returned
   version and the declaration's zero-based starting line. Submit independent
   commands through `lean_run_at`, up to `parallelism` at once (default 8).
   Supply exactly one full command per item. A LeanProbe segment can contain
   a following `alias` or other command that Beam will reject as a sequence.
3. Call `lean_update` and recheck the source. A detected file/version change,
   transport failure or malformed response aborts the batch. Ordinary Lean
   rejections stay in input order. Inspect `batch.sync` for document diagnostics
   and `batch.results` for the original execution results.

## Coordinate dependency changes

After saving a change to `Demo/Dep.lean`, run this inside an async function
with your existing LeanProbe instance and Beam session.

```python
from lean_probe.beam import refresh_dependencies

refresh = await refresh_dependencies(
    probe, session, cwd=".",
    checkpoints=["Demo/Dep.lean"], importers=["Demo/Main.lean"],
)
print(refresh["generation"])
```

Pass dependencies in build order. Each **checkpoint writes compiled artifacts**
through Beam's `lean_save`. Omit `checkpoints` if the artifacts are ready.
LeanProbe retires this project's workers, refreshes the specified importers in
Beam and activates a new generation only after all steps succeed. Reopen
searches and resolve positions again. Other processes and Beam sessions need
their own refresh. Concurrent external writes to build artifacts are unsupported.

A partial failure can leave artifacts on disk. The affected LeanProbe instance
blocks reuse with `dependency_refresh`. Retry the operation or finish an external
rebuild and call `probe.close_project(root)`. Check the returned `success`.

## Branch from a saved position

Place the cursor at a tactic using zero-based LSP coordinates. The initial
tactic should leave goals open. For a conjunction with two goals provable by
`trivial`, try the following inside a Beam session.

```python
from lean_probe.beam import beam_search

async with beam_search(session, "Demo/Main.lean", line=8, character=2, tactic="constructor") as tree:
    left = await tree.step(tree.root, "trivial")
    done = await tree.step(left, "trivial", linear=True)
    alternative = await tree.step(tree.root, "all_goals trivial")
    print(done.result, alternative.tactics)
    await tree.release(alternative)
```

A normal step forks. Linear steps consume their parent. Exiting the block
releases remaining handles. Recheck completed terms with `check_many` or
[`verify_versions`](docs/guide.md#verify-across-lean-versions) before accepting them.

## What to trust

**A name selects a context for raw commands.** Both engines accepted a replacement that changed
the original theorem to `True`, and one with another name. Both rejected a type
error, unsolved goals, use of a later theorem and the tested circular proof.
The bridge accepts complete commands and deliberately supplies no synthetic
`ok` field. Treat candidate code as trusted Lean input.

**Check the whole proof.** LeanProbe's declaration checks returned `ok=false`
for `sorry` and `admit`. Beam reported successful execution with warnings for
both. A Beam branch using `all_goals sorry` even returned zero goals without
a warning. Both engines supported several continuations from one parent.
Retry a rejected LeanProbe step from the parent. Close the LeanProbe proof
session and release retained Beam handles when finished. Handles cannot
cross servers. Save selected edits explicitly and run the project's verifier.

**Refresh both after changing imports.** Speculative commands leave source files
alone. A Beam `lean_save` or `lean_close_save` writes compiled artifacts. In a
two-module test, changing a definition from 11 to 12 and checkpointing it left
the existing LeanProbe worker accepting 11 and rejecting 12.

1. Finish the dependency checkpoint. Refresh affected Beam importers with
   `lean_refresh` and resolve positions again. Before an external build, drop
   affected Beam workspaces and stop their CLI owners per the
   [Beam workflow](https://github.com/leanprover/lean-beam/blob/main/skills/lean-beam/SKILL.md).
2. Once artifacts are ready, pass a **new** project-wide `generation` on the
   next LeanProbe request in each process, or call `probe.close_project(root)`.
   Check cleanup succeeded. Recreate proof sessions. Keep the token stable for
   trials on that build. A file version cannot describe imported artifacts.
3. Here the refreshed Beam session, LeanProbe with a new token, and a fresh
   `lake env lean` all accepted only 12. The old LeanProbe session was invalid.
   We did not reproduce the previously reported macOS cleanup restriction on Linux.

## Audited batches on Mathlib

On Mathlib [`56a00585`](https://github.com/leanprover-community/mathlib4/tree/56a005855ea17e0b0958f73ec801ae140b0a1679)
with Lean 4.35.0, we tried four terms per target using `check_many` with
heartbeat measurement. For each original term `p`, the inputs were `p`,
`by sorry`, `by skip` and `by exact p`. The shared audit rejected the placeholder
and open goals. Both engines accepted both eligible terms at every target.
Fresh full-file checks with `verify_versions` passed on all four originals.

| Declaration | File lines | Original term | Audit heartbeats | LeanInteract batch | Beam batch |
|---|---:|---|---:|---:|---:|
| `one_div_nonpos` | 1,473 | `one_div a ▸ inv_nonpos` | 104 | 9.15 s | 6.51 s |
| `Set.coe_comp_rangeFactorization` | 1,421 | `rfl` | 47 | 7.56 s | 5.69 s |
| `List.of_mem_filter` | 1,194 | `(mem_filter.1 h).2` | 40 | 8.58 s | 6.45 s |
| `Pi.map_id'` | 1,273 | `rfl` | 29 | 4.94 s | 5.08 s |

These are single observations including the audit and first use of each file.
We started a new LeanInteract worker per file, shared one Beam session and
ran LeanInteract first. Treat these as examples of end-to-end costs. The
order and different startup conditions limit direct speed comparisons.

## Measurements

The following measurements cover warm full-command checks. They exclude the
fresh Lean audit in `check_many` and the full-file work in `verify_versions`.

Warm wall time in milliseconds on one Linux x86-64 workstation, shown as
**median / p95**. Each row counts requests or entire batches per engine.
LeanProbe includes the local cache and feedback fixes described below.
Raw Beam calls already have a version and position. LeanProbe resolves a name
and rereads the file on each check. Direct Python calls are serial.

| Workload | Samples | LeanProbe Python | LeanProbe MCP | Beam MCP |
|---|---:|---:|---:|---:|
| New valid Mathlib candidate | 80 | 6.98 / 36.19 | 8.13 / 48.72 | 7.93 / 48.01 |
| New invalid Mathlib candidate | 40 | 8.77 / 18.84 | 10.17 / 20.35 | 5.16 / 10.15 |
| Repeated valid Mathlib candidate | 80 | 0.65 / 3.41 | 2.12 / 7.73 | 8.14 / 43.81 |
| 8 new candidates, serial | 10 | 122.00 / 184.19 | 124.74 / 170.35 | 127.37 / 168.93 |
| 8 new candidates, submitted together | 10 | — | 106.50 / 160.86 | 46.43 / 96.86 |
| 8 repeated candidates, serial | 40 | 5.07 / 10.69 | 14.07 / 27.33 | 107.86 / 177.21 |
| 8 repeated candidates, submitted together | 40 | — | 13.48 / 20.14 | 41.40 / 76.17 |
| Modified proof in Choose, Factorial or Fib | 60 | 9.76 / 31.39 | 11.24 / 37.91 | 11.65 / 37.01 |
| Modified proof in a 1,000+ line file | 120 | 9.44 / 57.65 | 10.62 / 60.22 | 12.22 / 31.66 |
| Replay in a 1,000+ line file | 120 | 1.44 / 3.22 | 2.85 / 4.77 | 11.48 / 30.17 |

A previous pair of passes before the last parser fixes measured 110 vs 47 ms
for eight concurrent new candidates and 14 vs 43 ms for repeats (LeanProbe MCP
vs Beam MCP). Single new candidates varied more across passes. The data support
choosing an engine by workload.

**Long files favor Beam on startup and at the slow end of first attempts.**
On the six longer files the median time to prepare a late target was 3.80 s
in Python and 4.04 s in LeanProbe MCP. Beam synced the document in 1.95 s.
LeanProbe's first-attempt median was slightly lower once warm, but its p95
was nearly twice Beam's. Exact repeats favored LeanProbe.

For **eight variations of one theorem**, five different Mathlib targets gave
first-batch medians of **124 ms** in Python, **131 ms** over LeanProbe MCP,
**49 ms** in raw Beam and **66 ms** through the Python bridge, including sync,
target lookup and the final version check. Replays took **6 / 15 / 45 / 45 ms**
respectively. All four paths agreed on 39 accepted and one rejected candidate.
These five batches are a small, separate sample. A previous run before the
last parser adjustments measured 45 ms in Beam and 48 ms through the bridge.
That variation makes a precise estimate of bridge overhead unreliable.

The repeated Std tests reproduced the earlier qualitative findings. Direct
Python, LeanProbe MCP and Beam MCP medians were 0.50 / 1.63 / 1.97 ms for
`exact` and 0.47 / 1.64 / 6.50 ms for `omega` (60 each). Continuing a branch
took 0.37 / 1.40 / 1.02 ms and closing its goals took 0.58 / 1.60 / 0.97 ms
(30 each). Releasing each Beam child brought its medians to 1.38 and 1.32 ms.
These new Linux runs do not establish the exact earlier Mac timings.

### Workload and limits

- Lean 4.35.0, Mathlib [`56a00585`](https://github.com/leanprover-community/mathlib4/tree/56a005855ea17e0b0958f73ec801ae140b0a1679),
  Beam 0.2.0 [`af3ebb9e`](https://github.com/leanprover/lean-beam/tree/af3ebb9e7a45ce788762ce1739c5bd0ec165c647),
  LeanInteract 0.11.6, REPL `e293e5f7`, Python 3.12.13 and MCP SDK 1.30.0.
  Intel i7-14700KF, affinity limited to eight logical CPUs and eight Lean
  threads. The Mathlib checkout had 8,624 source files. Only selected modules
  were probed. No full-project rebuild speedup is implied.
- Each of two passes used the same shuffled requests across engines, with
  preparation order reversed in pass two. Timed from dispatch to decoded result
  using a monotonic clock. Both stdio clients used MCP 2025-11-25. The first
  request for each file prepared its environment outside the warm timings.
  For the 20-target file, preparing the last target took 2.3–3.1 s on
  LeanProbe versus 4.3–5.2 s for Beam's whole-document sync. With all three
  running, sampled process-tree proportional memory was 2.6–2.7 GiB for
  LeanProbe MCP and 3.6 GiB for Beam MCP. These are shared-memory samples,
  not standalone peaks.
- Under `import Mathlib`, 20 arithmetic, algebra, order, list, set and finite-sum
  theorems each got two different valid alternatives and one deliberately
  invalid proof. Separate `lake env lean --json` runs confirmed the expected
  errors. Both engines matched all 60 labels on both passes. For each fresh
  batch mode, reset workers, warm the saved prefix, then send the 40 distinct
  alternatives once in groups of eight. For replays, sample previously seen
  alternatives. LeanProbe serializes a worker's requests. At ten samples the
  nearest-rank p95 is the maximum. Small differences can reflect machine load.
- In `Mathlib/Data/Nat/{Choose,Factorial,Fib}/Basic.lean`, wrap ten original
  tactic proofs per file in `exact (by …)`. This exercises real prefix handling
  and changed source. It does not measure discovery of new mathematical proofs.
- In a separate pass, sample 20 named multiline proofs spread through each of
  `Mathlib/Data/Set/{Card,Image,Function,Basic,Prod}.lean` and
  `Mathlib/Data/List/Basic.lean` (1,027–1,486 lines, 210–301 segments).
  Insert a no-op `skip` before the original tactics, which can produce a linter
  warning. All six modified copies passed independent Lake checks. Both engines
  accepted all 120 individual commands on their first submission and replay.
- For one cancellation lemma, Mathlib's `#count_heartbeats` gave 18, 44 and
  86 for `exact`, `grind` and `omega` on both warm engines. A separate Lake
  check gave 18, 44 and 87. Use warm counts for triage. Keep the official
  fresh, pinned evaluator for scores.

### What changed from LeanProbe `7786b999`

- Speculative replacements previously displaced saved checkpoints. On the
  same mixed-target schedule, 23 of 40 new submissions per concurrent pass
  rebuilt prior declarations. With saved checkpoints retained and one parsed
  source snapshot per worker, this fell to zero. LeanProbe MCP median time
  for eight new candidates fell from 323 to 107 ms. This measures the changes
  together. It does not isolate the cost of parsing.
- The old segmenter attached an entire attributed lemma ending in `simp […]`
  to its successor. Nine of the ten Fib probes failed during prefix preparation.
  All 30 probes across the three modules now passed on each engine.
- In the first long-file run, LeanProbe reached 97/120. The replacement guard
  rejected five inline attributes and a comment after an attribute stopped
  18 checks during prefix preparation. Both cases are fixed. Beam accepted
  116/120 extracted chunks. Four contained multiple commands. The final run
  kept the same 120 names and Lake inputs, separated a module heading in the
  segmenter and removed three trailing aliases in the benchmark harness only.
  These four failures reflected input construction, not invalid Lean proofs.
- LeanProbe now forwards tactic diagnostics, including rejections with no
  successor. Collecting tactic metadata requests fresh syntax trees while
  keeping the prepared environment. In a stress test of 100 checks followed
  by 100 annotated variations, the previous incremental path returned stale
  tactic text on 90 annotated requests when stderr was drained. With an
  undrained pipe it timed out. All 200 requests now completed with matching
  tactic text and empty stderr. The extra work can slow failures and feedback.
- After updating three examples for Mathlib 4.35, all seven repository
  benchmark files passed Lake and Beam sync and all 40 LeanProbe targets passed.
