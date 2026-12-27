# mbs — MBS (Merkle Build Service) client + shared verification library

Stdlib-only Python package (host part ≥ 3.9, container part = the image's Python 3.11).
Imported by the cicd backend (`app/mbs/**`) and served as a zipapp at `/api/mbs/v1/cli/mbs.pyz`.
Protocol and wire formats: `CONTRACT.md` of the MBS project (§4–§8, §15, §21).

| module | what |
|---|---|
| `common` | cjson / `H`, RFC 6962 MTH, multiproofs, consistency proofs, path roots, local CAS, git helpers |
| `wire` | `nodes_bin` (sorted `key‖output` pairs), v1 `dag_root`, frontier bundle (gzip-6 cjson) |
| `token` | token v1 schema + canonical-bytes check (`TokenError`) |
| `tree` | `TreeSource`, `ListingTree` (GitHub trees API), `GitTree` (local commit) |
| `dagutil` | node model: key/output, inputs re-derivation, check rendering, plan inputs, tooling digest |
| `t0` | `check_token_static` (§8.1 items 1, 7, 8, 9) and `t0b` (§8.3), `Reject(tier, code, message)` |
| `testnodes` | template `tests` block: rules, `testlist` / `test` node derivation (both verified: a ledger hit or T2 reproduction; the test key covers the executable, the `CARGO_BIN_EXE_*` binaries, list, run spec, fixtures, input trees), run spec + pass hash, the T0 structural pre-filter (`tests_missing` / `tests_mismatch`), libtest list/run parsing + judging, the repetitions shared by the recorder and T2 (`run_repetitions`), T2 `exec_testlist` / `exec_test` |
| `pgsock` | PostgreSQL for tests without a network: Unix socket → one TCP server forwarder run by trusted code (T2 `node-exec`, `mbs record-tests`); the tests' URL names the socket dir as a percent-encoded host |
| `services` | host side of `services: ["postgres"]` for `mbs run`: an isolated native PostgreSQL cluster (never a container) with a `LOGIN CREATEDB` tests' role like T2's, and the container → host address (Linux bridge, Colima, overrides) |
| `wrapper` | RUSTC_WRAPPER recorder / plan replayer + build-script shim (in container) |
| `execnode`, `jail` | toolchain digests + component add/cache, check runner, T2 `node-exec` + unshare/setpriv jail (test nodes: loopback up, nothing else) |
| `record` | `mbs run` (host: source sync, docker linux/amd64 recorder, DAG/token, run dir; test runs: fixtures, native PostgreSQL, local result cache) + `mbs record` / `mbs record-tests` (container) |
| `client`, `sign`, `doctor`, `cli` | `/api/mbs/v1` client + submit flow, ssh-keygen signing, prerequisites, argparse CLI |
| `tomlmini` | minimal TOML reader for Cargo.toml/Cargo.lock on Python < 3.11 |

Template `workspace` = repo dir of the workspace Cargo.toml; `""` = repo root: plan-tree/`ws-skeleton` then list every repo
file, a root package (member `"."`) takes the whole tree as input, nested non-member Cargo.toml files (e.g. `client/`) are
plain manifests, never members (cargo ignores them too). `tests/test_workspace_root.py` pins `backend/` renderings.

CLI: `mbs version|doctor|run|submit|status|pr optin/optout|proof|log|skill|keys register/list/revoke|template digests|self-update`
(internal: `record`, `record-tests`, `node-exec`, `wrapper`, `jail-probe`). Exit codes 0 ok · 1 rejected/failed · 2 usage/config ·
3 infrastructure; nothing prompts. Agent workflow: `skill/use-mbs/SKILL.md`.

Build the zipapp: `python3 scripts/build_pyz.py dist/mbs.pyz` (deterministic; prints its sha256).

Tests: `cd mbs && python3 -m unittest discover -s tests` (stdlib unittest; PoC golden tests skip without
the PoC data).
