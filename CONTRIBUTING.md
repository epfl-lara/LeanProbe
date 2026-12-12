# Contributing

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e ".[dev]"
```

LeanProbe tests use fake LeanInteract backends by default. Real Lean tests are
opt-in.

## Checks

```bash
pre-commit run --all-files
python -m mypy src tests
python -m pytest -q
python -m build
python -m twine check dist/*
```

The integration suite builds disposable Lake projects. It exercises the Lean
audit and LeanInteract, plus Beam if `lean-beam-mcp` is on PATH. For an existing
matching REPL checkout, set `LEAN_PROBE_LOCAL_REPL_PATH`.

```bash
LEAN_PROBE_RUN_INTEGRATION=1 python -m pytest tests/test_integration.py -q
```

For the multi-version regression, install the desired toolchains with Elan
and point `LEAN_PROBE_LAKE_PATH` at its proxy. For example, run

```bash
LEAN_PROBE_RUN_INTEGRATION=1 LEAN_PROBE_TEST_PINS=4.31.0,4.35.0 \
  LEAN_PROBE_LAKE_PATH="$HOME/.elan/bin/lake" python -m pytest tests/test_integration.py -q
```

## Development Notes

- Keep LeanProbe independent of downstream projects.
- Keep `TOOL_NAMES` in `src/lean_probe/mcp_server.py` and the tool table in the skill
  (`src/lean_probe/skill/SKILL.md`) in sync (a test asserts this); changing tool names
  is a breaking change.
- Update `src/lean_probe/skill/SKILL.md` when tool semantics or payload fields change;
  it is the single source of truth for the agent contract and ships in the wheel.
  Re-run `lean-probe install-skill` to refresh installed copies.
- CI runs mypy after installing the package with development dependencies; the
  pre-commit hooks handle formatting and fast lint checks.
- CI does not run the real LeanInteract integration test. Run it locally before
  changing REPL/session behavior.
- Keep generated benchmark result files out of commits.
