# LeanProbe

[![PyPI](https://img.shields.io/pypi/v/lean-probe.svg?cacheSeconds=3600)](https://pypi.org/project/lean-probe/)

Fast Lean 4 proof feedback for AI agents — an MCP server, CLI, and Python API.

LeanProbe keeps a [LeanInteract](https://github.com/augustepoiroux/LeanInteract)
REPL warm for fast feedback on snippets and declarations. Use it to try several
proofs of a fixed theorem, inspect goals, or recheck a proof across pinned Lean
versions. [Lean Beam](https://github.com/leanprover/lean-beam) is an optional
second engine for saved files, parallel trials and proof search.

**New in 0.5.0** · [Fixed-statement batches](#compare-proofs) ·
[Version checks](#verify-across-lean-versions) ·
[Proof search](#branch-a-proof-search) ·
[Beam and dependency refresh](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md)

## Quickstart

Install the CLI with its MCP server, then choose a client.

```bash
uv tool install --upgrade lean-probe
lean-probe setup --client codex  # or --client claude
```

For the Python API, install into your application's environment instead.
The same CLI commands work from that environment.

```bash
python -m pip install -U lean-probe
```

`setup` calls the selected client's CLI, keeps existing MCP entries and installs
or updates the bundled LeanProbe skill. Use `--dry-run` to preview the commands
and skill path. The client will use this installation's launcher, so
keep the environment in place. Restart the client to load the new tools.

Already using **[Lean Beam](https://github.com/leanprover/lean-beam)**? Keep its
registration and use the same setup command above. To also register a compatible
`lean-beam-mcp` executable on PATH, run `lean-probe setup --client codex --with-beam`.
Beam is optional and installed separately. See the [Beam guide](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md)
for supported versions, session reuse, dependency refresh and measurements.

For slow first calls in Codex, set `tool_timeout_sec = 600` under
`[mcp_servers.lean-probe]` in `~/.codex/config.toml`. For concurrent Beam
calls, set `supports_parallel_tool_calls = true` under `[mcp_servers.lean-beam]`.
Setup prints these settings and leaves manual configuration intact.
When registering both servers, setup also passes the location of Beam to
LeanProbe. For an existing registration, set `LEAN_PROBE_BEAM_PATH` to the
absolute executable path if the client starts with a different PATH.

For manual registration in **Claude Code**, run

```bash
claude mcp add lean-probe --env LEAN_PROBE_AUTO_BUILD=0 -- lean-probe mcp
```

Try a check in a built Lake project.

```bash
lean-probe check --cwd /path/to/lake-project --code "example : 2 + 2 = 4 := rfl"
```

**Optional for manual setup.** So your agents know the LeanProbe tool
contract without you pasting it, you can additionally install it as a skill. It
ships inside the wheel (no repo clone), and this step is purely opt-in — a plain
`pip install` never touches `~/.claude` or `~/.codex`:

```bash
lean-probe install-skill        # → ~/.claude/skills + ~/.codex/skills (whichever exist)
```

This drops the [LeanProbe skill](https://github.com/epfl-lara/LeanProbe/blob/main/src/lean_probe/skill/SKILL.md) into each present
client as `skills/lean-probe/SKILL.md`. Use `--client claude|codex` to force one,
`--skills-dir PATH` for a project-local `.claude/skills`, or `--dry-run` to preview.
The skill only documents the tools — keep the `claude mcp add` / Codex config above
so the `lean-probe` MCP server is actually connected.

## Requirements

- Python 3.10+.
- Lean 4 + Lake via [elan](https://github.com/leanprover/elan), with `lake` on
  `PATH` (or set `LEAN_PROBE_LAKE_PATH`).
- A built Lake project with a `lean-toolchain` pin and any imports you need.
  LeanInteract may download and build a matching REPL on first use. For an
  existing build, point `LEAN_PROBE_LOCAL_REPL_PATH` at its checkout for MCP.

The first call boots the REPL and elaborates imports. `lean_status` with
`warm=true` starts the snippet worker. File checks warm their own imports and
declaration prefixes on first use. Keep `LEAN_PROBE_AUTO_BUILD=0` for MCP
clients: build output on stdout would corrupt the JSON-RPC stream, so build the
project from a terminal first.

## Add to other clients

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.lean-probe]
command = "lean-probe"
args = ["mcp"]
tool_timeout_sec = 600          # the first Mathlib call is slow

[mcp_servers.lean-probe.env]
LEAN_PROBE_AUTO_BUILD = "0"
```

**Any MCP client** (generic `mcpServers` JSON):

```json
{
  "mcpServers": {
    "lean-probe": { "command": "lean-probe", "args": ["mcp"], "env": { "LEAN_PROBE_AUTO_BUILD": "0" } }
  }
}
```

If the client launches the server outside your environment, use an absolute path
to `lean-probe`, or `"command": "uvx", "args": ["lean-probe", "mcp"]`.

## Tools

The server advertises these eight tools and usage instructions on connect.

| Tool | Purpose |
|---|---|
| `lean_check` | Verify any standalone snippet — the default. |
| `lean_check_target` | Check or replace a declaration in a project file (warm, sub-second). |
| `lean_check_many` | Compare proof terms for a fixed theorem using LeanInteract or Beam. |
| `lean_verify_versions` | Check one proof and the entire file in each pinned project. |
| `lean_status` | Readiness; `warm=true` pre-boots the REPL. |
| `lean_proof_state` · `lean_tactic` · `lean_close_proof` | Explore a `sorry` tactic by tactic. |

For checks, **`success`** says whether the tool ran and **`ok`** says whether
the submitted code passed. Batches require every row to pass for `ok=true`.
Inspect `error`, `messages` and individual `results` on failure. See the [LeanProbe skill](https://github.com/epfl-lara/LeanProbe/blob/main/src/lean_probe/skill/SKILL.md) for the
full contract — parameters, `feedback_lean`, and every error code.

## Without MCP

Run a quick check from the terminal.

```bash
lean-probe status --cwd /path/to/lake-project
lean-probe check-target File.lean my_theorem --cwd /path/to/lake-project --pretty
```

Keep a Python instance open to reuse its prepared environments.

```python
from lean_probe import LeanProbe

probe = LeanProbe()
result = probe.check_target("File.lean", theorem_id="my_theorem", cwd="/path/to/lake-project")
print(result["ok"], result["elapsed_s"])
probe.close()
```

## Compare proofs

Suppose `Demo/Main.lean` contains `theorem same (n : Nat) : n = n := by sorry`.
Run from the project root. Add `--engine beam` to use an installed `lean-beam-mcp`.

```bash
lean-probe check-many Demo/Main.lean same --proof 'by rfl' --proof 'by omega' --measure-heartbeats --pretty
```

```python
from lean_probe import LeanProbe

probe = LeanProbe()
try:
    batch = probe.check_many(
        "Demo/Main.lean", theorem_id="same",
        proofs=["by rfl", "by omega", "by sorry"],
        engine="lean_interact", measure_heartbeats=True,
    )
    for row in batch["results"]:
        print(row["index"], row["status"], row["axioms"], row["heartbeats"])
    print("Best accepted index", batch["best_index"])
finally:
    probe.close()
```

- Supply **proof terms only** for one uniquely named theorem or lemma written
  with `:=`. The saved declaration must elaborate. A placeholder is fine in the
  original. Lean parses the body boundary, rejects extra commands and compares
  the elaborated name, universe parameters and type. Unsupported forms fail
  explicitly. Use `check_target` to explore changes to an entire declaration.
- A fresh Lean process audits the file prefix and all candidates once per batch.
  LeanProbe sends eligible terms to a warm LeanInteract worker or to Beam with
  bounded concurrency (`parallelism=8` by default). In async Python, use
  `await probe.acheck_many(..., engine="beam", session=session)` to reuse Beam.
  The fresh audit adds startup cost even on a warm engine.
  `timeout_s` covers the entire audit, including the prefix and every term.
  Split slow batches or raise the limit. A timeout discards all audit results.
- Rows stay in input order. `status` is `accepted`, `rejected` or `error`.
  `engine_checked` records which candidates reached the selected engine.
  The default axiom policy permits only `propext`, `Classical.choice` and
  `Quot.sound`. Pass `allowed_axioms=[]` to require an axiom-free proof.
  Python's `check_axioms=False` permits custom axioms. Transitive dependence on
  `sorryAx` always fails, including through another theorem.
- Optional heartbeats count local command elaboration in the audit, in thousands
  of internal heartbeats. `best_index` selects the lowest count among accepted
  proofs or is null when unmeasured or none passed. Compare similar runs on
  one toolchain and use the official evaluator for competition scores.

## Verify across Lean versions

Prepare separate, built Lake projects. Each needs an exact release or release
candidate in `lean-toolchain`. Put Elan's `lake` proxy on PATH so each checkout
selects its own Lean. Keep the relative filename and saved signature identical.

```bash
lean-probe verify-versions Demo/Main.lean same --proof 'by rfl' \
  --project /path/project-4.31 --project /path/project-4.35 --pretty
```

The Python equivalent is `lean_probe.verify_versions("Demo/Main.lean",
theorem_id="same", proof="by rfl", projects=[root_a, root_b])`. Each project
gets a fresh proof audit and, if accepted, a full-file `lake env lean --stdin
--json` check with the replacement in memory. Check the per-project Lean version,
`file_checked` and diagnostics. Aggregate `ok` also requires matching declaration
names and saved signature text. Imports may have different meanings across pins.
This checks the target's axiom dependencies. Other declarations can still
contain placeholders. Both new CLI commands exit zero only on aggregate `ok`.

Checks run **trusted Lean code** in the supplied projects. They leave the source
unchanged. Lake may create a missing manifest on first use. Apply the selected
proof yourself and run `lake build` for final project validation.

We verified one small file across Lean **4.26.0-rc2, 4.27.0-rc1, 4.28.0,
4.30.0-rc2, 4.31.0, 4.33.1, 4.35.0 and 4.36.0**. The helper uses Lean's
parser and elaborator APIs. Earlier versions are untested. An incompatible
helper reports `audit_failed`. The live Beam comparison used Lean 4.35.0.

## Branch a proof search

```python
from lean_probe import LeanProbe

probe = LeanProbe()
code = "theorem t (a b : Nat) (h : a = b) : b = a ∧ a = b := by sorry"
with probe.proof_search(code, cwd=".") as tree:
    parent = tree.step(tree.root, "constructor")
    left = tree.step(parent, "exact h.symm")
    done = tree.step(left, "exact h", linear=True)
    alternative = tree.step(parent, "all_goals first | exact h | exact h.symm")
    print(done.tactics, alternative.result["ok"])
    tree.release(parent)
```

Use `tree.roots` for multiple holes. Steps normally retain the parent.
`linear=True` consumes it. A rejected tactic has no successor. Releasing a
LeanInteract branch forgets it locally, and leaving the context closes the
whole session. Recheck the assembled proof with `check_many`. See
[Beam search and refresh](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#coordinate-dependency-changes)
for explicit server handle release and checkpointing.

## Warm worker lifecycle and freshness

LeanProbe bounds workers separately for file target checks (4 by default),
standalone snippet checks (2), and interactive proof states (16). Each family
evicts its least recently used worker when its limit is reached. A file evicted
from the pool rebuilds its imports and declaration prefix on its next check;
an evicted proof session returns `unknown_session` and must be recreated.
These limits bound process count, not total memory or the environments retained
inside an individual REPL. Set `max_file_sessions`, `max_scratch_sessions`, and
`max_code_sessions` on the Python constructor; MCP clients can set
`LEAN_PROBE_MAX_FILE_SESSIONS`, `LEAN_PROBE_MAX_SCRATCH_SESSIONS`, and
`LEAN_PROBE_MAX_CODE_SESSIONS` to positive integers. `lean_status` reports the
limits and live pools.
Eviction and project/generation cleanup verify worker exit before releasing
ownership or starting replacements. If a worker remains alive or its exit
cannot be verified, the operation returns `session_cleanup_failed` and retains
ownership and the previous generation. Arrange termination and retry cleanup;
partial cleanup counts include only workers verified stopped.
Such workers are quarantined: old-token checks and tactic steps cannot reuse
them or trigger replacement through dead-server recovery. `close()` remains a
best-effort shutdown for ordinary workers; quarantined workers retain ownership
until their exit is verified, including across `close()` calls.

Each file worker keeps one parsed snapshot and compares it with the current
source on every request. Trial replacements leave the saved declaration
checkpoints available for later targets. Collecting tactic feedback reuses the
prepared environment but requests fresh tactic metadata from LeanInteract.
Changes to imported source files or compiled artifacts at the same
paths are **not automatically detected**. The caller must first prepare current
dependencies, then supply a new `generation` token to existing MCP check,
target, batch, status, or proof-state tools, or to the corresponding Python methods.
The token is a caller-owned build/dependency identity: LeanProbe does not compute
or validate it and does not trigger a project build by default. A changed
explicit token discards all three worker families for that project, including
interactive proof states, while preserving workers for other projects.
Keep the token unchanged during proof-body iterations against the same prepared
dependencies. Omitting it retains the active token, so existing unversioned
callers retain their previous freshness responsibility.

Python callers can alternatively run `probe.close_project(project_root)` after
preparing changed dependencies to close only that project's workers. Use
`probe.close()` for full shutdown. Warm results still cover the submitted code
and its prepared environment; independently verify installed source and run
`lake build` as the final project gate.

Python clients can require `API_REVISION >= 1` for native scoped parsing,
linear response reading, bounded pools and generations. Revision 2 adds
audited batches, pinned verification and context-managed proof search.

## Benchmarks

The [Mathlib comparison with Beam](https://github.com/epfl-lara/LeanProbe/blob/main/BEAM.md#measurements) separates new
candidates, replays and concurrent batches. See [BENCHMARKS.md](https://github.com/epfl-lara/LeanProbe/blob/main/BENCHMARKS.md)
for the earlier same-file comparison with full-file Lake checks.

## More

- [SKILL.md](https://github.com/epfl-lara/LeanProbe/blob/main/src/lean_probe/skill/SKILL.md) — the full MCP contract (using
  LeanProbe), installable into agents with `lean-probe install-skill`.
- [AGENTS.md](https://github.com/epfl-lara/LeanProbe/blob/main/AGENTS.md) — the contributor guide (working on this repo).
- [BENCHMARKS.md](https://github.com/epfl-lara/LeanProbe/blob/main/BENCHMARKS.md) — benchmark methodology and results.
- [CONTRIBUTING.md](https://github.com/epfl-lara/LeanProbe/blob/main/CONTRIBUTING.md) — dev setup and checks.
