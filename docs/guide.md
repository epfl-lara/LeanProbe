# Using LeanProbe

[Connect a client](#connect-a-client) · [Check a declaration](#check-one-declaration) · [Compare proofs](#compare-proof-terms) · [Verify versions](#verify-across-lean-versions) · [Branch a search](#branch-a-proof-search) · [Manage workers](#worker-limits)

Run the examples from a built Lake project with the [sample theorem](../README.md#compare-proofs) in
`Demo/Main.lean`. Only run Lean code and projects you trust. LeanProbe tries replacements in memory.
Lake may create a missing manifest.

## Connect a client

1. Install Python 3.10+ and [Elan](https://github.com/leanprover/elan). Make sure `lake` is on PATH or set
   `LEAN_PROBE_LAKE_PATH`. Pin Lean in `lean-toolchain` and run `lake build` from a terminal.
2. [Install the CLI](../README.md#quickstart) or run `python -m pip install -U lean-probe` in the environment
   where you'll import the Python API. A `uv tool` installation has its own interpreter.
3. Choose Codex or Claude Code. Preview the changes with `--dry-run`, then run setup and restart the client.

```bash
lean-probe setup --client codex --dry-run
lean-probe setup --client codex
```

For Claude Code use `--client claude`. Setup calls the client's CLI, keeps existing server entries and
installs or updates the [agent skill](../src/lean_probe/skill/SKILL.md). Keep the launcher's environment
in place. Installing the package alone leaves client settings untouched.

**Already using Beam?** Keep its registration. To register both servers from scratch, put a compatible
`lean-beam-mcp` on PATH and add `--with-beam`. See [Beam setup](../BEAM.md#install-and-connect).

<details>
<summary>Manual server registration for Codex, Claude Code and other MCP clients</summary>

Keep `LEAN_PROBE_AUTO_BUILD=0` for stdio clients. Project build logs on stdout can interrupt JSON-RPC.
If the client has a different PATH, use the full path to `lean-probe` or launch `uvx lean-probe mcp`.

**Codex** · Add this to `~/.codex/config.toml`. Allow extra time for the first Mathlib call.

```toml
[mcp_servers.lean-probe]
command = "lean-probe"
args = ["mcp"]
tool_timeout_sec = 600

[mcp_servers.lean-probe.env]
LEAN_PROBE_AUTO_BUILD = "0"
```

For concurrent Beam trials, set `supports_parallel_tool_calls = true` under `[mcp_servers.lean-beam]`.
If needed, set `LEAN_PROBE_BEAM_PATH` to the absolute Beam executable path in LeanProbe's environment.

**Claude Code** · Run this in the terminal.

```bash
claude mcp add lean-probe --env LEAN_PROBE_AUTO_BUILD=0 -- lean-probe mcp
```

**Other clients** · Use this entry if the client accepts `mcpServers` JSON.

```json
{
  "mcpServers": {
    "lean-probe": {
      "command": "lean-probe",
      "args": ["mcp"],
      "env": { "LEAN_PROBE_AUTO_BUILD": "0" }
    }
  }
}
```

</details>

<details>
<summary>Install or update the agent skill separately</summary>

The skill documents the tools. Manual setup requires both a server registration and a client restart.
By default, `install-skill` copies the bundled guide to `skills/lean-probe/SKILL.md` under each
existing client directory (`~/.claude`, `~/.codex`).

```bash
lean-probe install-skill --dry-run
lean-probe install-skill
lean-probe install-skill --client claude
lean-probe install-skill --skills-dir ./.claude/skills
lean-probe install-skill --print
```

</details>

Ask the client to run `lean_status` to check project discovery. On first use LeanInteract may download
and build a matching REPL. To reuse a built checkout, set `LEAN_PROBE_LOCAL_REPL_PATH` for the MCP server.

## Check one declaration

Use `check_target` to test a whole declaration, including edits to its statement.
Omit `--replacement` to check the saved declaration. Add `--with-feedback` for tactic diagnostics.

```bash
lean-probe status --cwd .
lean-probe check-target Demo/Main.lean add_flip \
  --replacement 'theorem add_flip (a b : Nat) : a + b = b + a := by omega' --pretty
```

Each CLI invocation starts a new process. Reuse one Python instance or MCP server to
[keep imports and earlier declarations warm](../README.md#what-stays-warm).

```python
from lean_probe import LeanProbe

probe = LeanProbe()
try:
    for proof in ["by rfl", "Nat.add_comm a b", "by omega"]:
        result = probe.check_target(
            "Demo/Main.lean",
            theorem_id="add_flip",
            replacement=f"theorem add_flip (a b : Nat) : a + b = b + a := {proof}",
        )
        print(proof, result["ok"], result["elapsed_s"])
finally:
    probe.close()
```

A name selects the point in the file where Lean checks the replacement.
Use the next example when the statement must stay fixed.

## Compare proof terms

```bash
lean-probe check-many Demo/Main.lean add_flip \
  --proof 'Nat.add_comm a b' --proof 'by omega' --measure-heartbeats --pretty
```

1. **Choose a target.** Use a unique theorem or lemma with a simple `:=` body. The saved
   declaration must elaborate. A saved `by sorry` is fine.
2. **Pass only proof terms.** A fresh Lean process checks the prefix and all terms once per batch.
   Lean parses the proof boundary, rejects extra commands and compares the elaborated name,
   universe parameters and type. The audit adds startup time even with a warm worker.
3. **Choose the engine.** LeanInteract checks eligible terms serially. Add `--engine beam` for
   parallel trials (default limit 8). In Python, [share a Beam session](../BEAM.md#compare-proof-bodies)
   across calls to `probe.acheck_many` and set `parallelism` to control concurrency.

The audit's `timeout_s` covers the prefix and **all** terms together. On timeout, LeanProbe discards
the entire audit. Split the batch or raise `--timeout-s`.

| Result | How to read it |
|---|---|
| `results` | One row per input, in order. Inspect `status` (`accepted`, `rejected` or `error`), `messages` and `error`. |
| `engine_checked` | Whether the candidate reached the chosen engine after the audit. |
| `axioms` | Transitive axiom dependencies of an elaborated proof. |
| `heartbeats` | Optional local elaboration cost in thousands of internal heartbeats. Compare on the same toolchain. |
| `best_index` | Zero-based index of the cheapest accepted term. Null if measurement is off or none passed. |

The default policy permits `propext`, `Classical.choice` and `Quot.sound`.
In Python, pass `allowed_axioms=[]` to require an axiom-free proof or `check_axioms=False` to allow custom
axioms. Dependence on `sorryAx` always fails, including through other theorems.

For checks, `success` reports whether the tool ran. A batch has `ok=true` only if every row passes.
Both `check-many` and `verify-versions` exit zero only on aggregate `ok`. Use the intended evaluator
for official scores.

## Verify across Lean versions

Prepare one built checkout per exact release or release candidate in `lean-toolchain`.
Use Elan's `lake` proxy so each checkout picks up its own pin. Keep the relative file path,
declaration name and saved signature text identical.

```bash
lean-probe verify-versions Demo/Main.lean add_flip --proof 'Nat.add_comm a b' \
  --project /path/project-4.31 --project /path/project-4.35 --pretty
```

```python
from lean_probe import verify_versions

report = verify_versions(
    "Demo/Main.lean",
    theorem_id="add_flip",
    proof="Nat.add_comm a b",
    projects=["/path/project-4.31", "/path/project-4.35"],
)
print(report["ok"])
```

Each project gets a fresh audit. If the proof passes, `lake env lean --stdin --json` checks the
whole file with the proof inserted in memory, including later declarations. Inspect the reported Lean
version, `file_checked` and diagnostics for each project. Aggregate `ok` also requires matching names and
signatures. Imports can differ across pins and other declarations may still contain placeholders.

We tested one small file on Lean 4.26.0-rc2, 4.27.0-rc1, 4.28.0, 4.30.0-rc2, 4.31.0, 4.33.1,
4.35.0 and 4.36.0. The helper uses Lean's parser and elaborator APIs. An incompatible helper reports
`audit_failed`. The [Beam comparison](../BEAM.md#measurements) used Lean 4.35.0.

## Branch a proof search

Try two ways to close the same pair of goals. Keep the state after `constructor` so the second
attempt can start there too.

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

- Use `tree.roots` when there are multiple holes. A normal step keeps its parent.
  A linear step consumes it. A rejected tactic has no successor.
- `tree.release` forgets a LeanInteract branch locally. Leaving the context closes the session.
  For saved files, [Beam search](../BEAM.md#branch-from-a-saved-position) supports explicit handle release.
- Recheck a completed term with `check_many`, save the chosen proof and run `lake build`.

## Worker limits

`lean_status` or `probe.capabilities()` reports live workers and limits. Setting `warm=true`
starts only the snippet worker. The first file check loads that file's imports and earlier declarations.

| Worker | Default | Python constructor | MCP environment |
|---|---:|---|---|
| File | 4 | `max_file_sessions` | `LEAN_PROBE_MAX_FILE_SESSIONS` |
| Snippet | 2 | `max_scratch_sessions` | `LEAN_PROBE_MAX_SCRATCH_SESSIONS` |
| Proof state | 16 | `max_code_sessions` | `LEAN_PROBE_MAX_CODE_SESSIONS` |

Use positive integers. Each pool evicts its least recently used worker when full.
These settings limit worker counts. Memory use also depends on the environments inside each REPL.
An evicted file rebuilds its prefix on the next check.

LeanProbe compares the current source with one snapshot per file worker. Trial replacements leave
saved declaration checkpoints available for later targets. Tactic feedback requests fresh metadata
from LeanInteract in the prepared environment.

## Refresh after a build

LeanProbe cannot detect rebuilt dependencies at unchanged paths. After the build finishes, choose a
new identifier for that build and pass it on the next request in each running LeanProbe process.

```python
result = probe.check_target("Demo/Main.lean", theorem_id="add_flip", generation="build-42")
```

- Reuse the identifier while the build stays the same. Omitting it keeps the active generation.
  LeanProbe trusts the value you supply. It does not compute it or run the build for you.
- A new identifier retires all three pools **for that project**, including interactive proofs.
  MCP clients can supply `generation` on check, target, batch, status and proof-state requests.
- In Python, `probe.close_project(root)` also retires just that project's workers.
  Check the returned `success`. Use `probe.close()` for full shutdown.
- If Beam is open, [coordinate refresh](../BEAM.md#coordinate-dependency-changes) so its importers
  also see the new artifacts. Reopen searches after refresh.

### Recover a session

| Error | What to do |
|---|---|
| `unknown_session` | Recreate the proof session and replay the tactics you kept. |
| `dependency_refresh` | Wait for the current refresh or retry the failed refresh. After an external rebuild, call `close_project` and check `success`. |
| `session_cleanup_failed` | Check that the affected worker has exited, then retry cleanup before reusing the project. |

Eviction and project cleanup verify worker exit before starting replacements.
If LeanProbe cannot confirm an exit, it keeps ownership of that worker and the previous generation.
It blocks further checks and tactic steps on that worker. Cleanup counts include only confirmed exits.
`close()` is best effort for ordinary workers. Quarantined workers remain tracked until exit is verified.

Python clients can check `lean_probe.API_REVISION`. Revision 1 introduced scoped parsing,
linear response reading, bounded pools and generations. Revision 2 adds audited batches,
pinned verification and context-managed proof search.
