# MBS (Merkle Build Service)

MBS lets a developer build and check a Rust repo **on their own machine** and have cicd accept
that result instead of rebuilding it in Roadrunner. Your machine builds; MBS checks the math and
re-runs only what it has never seen. It lives in this app: the **MBS** tab
(`https://cicd.apps.exowatt.com/mbs`), the API under `/api/mbs/v1`, the CLI zipapp served from
`/api/mbs/v1/cli/mbs.pyz`, and the trusted verifier pipeline `.woodpecker/mbs-verify.yaml`.

MBS is **inert until a repo is enabled** in the MBS tab and carries `.mbs/pipeline.json` on its
base branch. Nothing changes for any other repo.

## How a verification flows

1. `mbs run` records the build in the pinned `linux/amd64` toolchain container, using the
   **base branch's** `.mbs/pipeline.json`. Every rustc/clippy call, build-script run, check
   (guard, rustfmt, Verus) and the cargo plan becomes a node `key → output`.
2. `mbs submit --pr N --wait` signs a ~1.2 KB token with the developer's registered SSH key and
   sends it with the node list (64 bytes per node).
3. **T0** (structure, in-process, < 2 s): signature and signer, PR head/label/base, tree, template
   and toolchain digests, DAG root, then every node re-derived from the head tree.
4. **T1** (ledger, < 50 ms): nodes already in the append-only Merkle ledger are hits; the rest is
   the frontier. Only frontier node records and their missing blobs are uploaded (presigned S3).
5. **T2** (re-execution): cicd creates a manual Woodpecker pipeline on `exowatt-oss/cicd@main`
   with `MBS_JOB=…`; `ci-dagger v0.10.1 mbs-verify` re-runs each frontier node (test runs included) in its own jailed
   `linux/amd64` container on the Dagger engines and prints HMAC-signed `MBS-RESULT` lines that
   cicd reads back from the step log. Memory (ci-dagger `mbsadmit`, v0.9.0, admission fixed in
   v0.10.1): at most `MBS_T2_PARALLEL` (4) nodes at once, together reserving at most
   `MBS_T2_MEM_PERCENT` (50) % of the engine VM's RAM, each held to its share (>= 1.5 GiB) by a cgroup
   memory limit without swap, and admitted only while MemAvailable keeps 10 % of RAM free. Heavy nodes
   (the plan node, `-C lto`, optimized bin/dylib/cdylib/staticlib links, `"heavy": true`, every `test`
   node) run alone, after the normal ones, with the whole budget; a lone heavy node needs only a normal
   node's room in MemAvailable, its own `memory.max` bounds the rest. With nothing running, a node that
   still does not fit starts after 5 min (the starve wait). A wait of 5 s or more is logged
   (`admission: waited Xs for memory before <node>`). A normal node killed at its limit is re-run alone.
   A killed or canceled pipeline is still re-dispatched up to twice at a lower `--parallel`.
6. Every frontier output reproduced ⇒ leaves appended, a signed tree head is published, the
   commit status **`mbs/verify`** is posted (by the `exowatt-ci-failsafe` GitHub App), and the
   verified release binary is recorded for the deploy.

## Trust model and decisions

MBS verifies by **re-running on cicd's own machines** (T2). Nothing is accepted on the developer's
signature alone: the signature proves **who** submitted; T2 reproduction or a ledger hit proves **what** is true.

| decision | status | ref |
|---|---|---|
| Tests as signed claims: test nodes `attested` by the signer, an O(1) pass-hash check as the proof | shipped and withdrawn the same day; no template or submission ever used it | #59 7fcfbd8, removed by #60 1bf486f |
| Tests as boxes: per run a `testlist` box and a `test` box; unseen ones re-run in T2 and must reproduce, ledger hits do not re-run | current | #60 1bf486f; T2 on ci-dagger v0.10.0 (ci-dagger #12 29ad149), pinned to v0.10.1 by #62 6bd3789 (ci-dagger #13 ba66596) |
| Hardware attestation (AWS Nitro Enclaves, attestable AMIs) | researched, not pursued: too much work for the gain; devboxes are arm64 m8g, CI is amd64 | |
| Deploy installs the MBS-verified release binary for the exact source tree, falls back to the on-CT build on any miss | current: bingo since its pilot, hypergoose since hypergoose #67 7b47cf1 | |

## Opting in

- **Repo:** a cicd admin enables it from the CLI or the MBS page, optionally with *artifact deploy*.
  The repo's base branch must carry `.mbs/pipeline.json` (enabling first is fine; submissions are
  `repo_not_opted_in` until the template lands).

  ```bash
  mbs repo list                                   # anyone: opted-in repos, template present, 30-day stats
  mbs repo enable Exowatt-Labs/<name> [--base main] [--artifact-deploy]
  mbs repo disable Exowatt-Labs/<name>            # rollback: submissions refused, artifacts no longer served
  ```

  Who may change a repo (`PUT /api/mbs/v1/repos/<owner>/<name>`): signed in, an e-mail in
  `ROADRUNNER_ADMINS`; with a GitHub token (what `mbs` sends), the same admins as `gh rr mode` writes:
  a login in `ROADRUNNER_ADMIN_LOGINS`, an owner of `ROADRUNNER_ORG`, or an active member of
  `ROADRUNNER_ADMIN_TEAM`. Without OWNER/NAME the CLI uses the current checkout's origin. Every change
  is an MBS event (`repo_update`, with who and what).
- **PR:** add the label `mbs` (`mbs pr optin N`). The repo's Woodpecker steps that MBS covers are
  gated on that label; remove it (`mbs pr optout N`) and the next push runs the full Roadrunner CI.
- **Developer:** install the CLI and register a signing key once:

```bash
curl -fsSL -H "Authorization: Bearer $(gh auth token)" https://cicd.apps.exowatt.com/api/mbs/v1/cli/install.sh | sh
mbs doctor
mbs keys register            # uploads ~/.ssh/id_ed25519.pub (MBS_SIGNING_KEY overrides)
```

Agents: install the `use-mbs` skill (`hub_install exowatt/use-mbs`, or the setup prompt on the
MBS tab), canonical source `mbs/skill/use-mbs/SKILL.md`.

## Woodpecker wiring (this repo)

| file | what |
|---|---|
| `.woodpecker/mbs-verify.yaml` | `event: manual`, `branch: main`, `evaluate: 'MBS_JOB != nil && MBS_JOB != ""'`; one step `ci-dagger v0.10.1 mbs-verify --job=env://MBS_JOB --pg-admin-url=file:///etc/woodpecker/pg-mbs-t2-admin-url …`. Manual pipelines run `main`'s config, so a PR can never change the verifier. |
| `.woodpecker/ci.yaml`, `deploy.yaml` | the `[push, manual]` rule carries `evaluate: 'MBS_JOB == nil \|\| MBS_JOB == ""'`, so an MBS job never runs cicd's CI or redeploys cicd. |
| `.woodpecker/ci.yaml` step `mbs` | `python -m unittest` for the `mbs/` package. |

## Pilot repo wiring (bingo)

- `.mbs/pipeline.json` on `main`: image `rust:1.99.1-bookworm` pinned by amd64 digest, toolchain
  digests from `mbs template digests`, stages clippy/build/release, checks guard + rustfmt +
  `verus:bingo-core`.
- `.woodpecker/ci.yaml`: `no-python`, `rust` and `verus` are skipped on PRs labelled `mbs`;
  `frontend` always runs (no npm nodes in the template). Pushes to `main` run everything.
- `scripts/ct-build.sh`: before compiling, asks
  `GET /api/mbs/v1/artifacts/Exowatt-Labs/bingo/tree/<HEAD^{tree}>/release` (unauthenticated,
  allow-listed in `app-manifest.yml`); on a hit it checks sha256 and `--version`, installs it and
  logs `installed MBS-verified bin/bingo`; any miss falls back to `cargo build`. Set
  `MBS_ARTIFACTS=0` to skip the lookup.

## Verus nodes and pinned tool archives

A `verus` check pins one x86-linux Verus zip (upstream `verus-x86-linux/` layout) in the template's
`verus` block: `version`, `asset_sha256` (the zip), `digest` (`verus_digest` of the unpacked binaries:
the recorder puts it in the token, submission rejects a mismatch as `toolchain_not_allowed`, T2 checks it
as `toolchain_drift`), `url` and `mirror`. Upstream deletes the assets
of Verus' rolling releases after about a day, so a repo builds the pinned commit once and publishes it
as a release asset under a `verus-dist/*` tag (bingo: `.github/workflows/verus-dist.yml`); that URL is
`mirror`.

- `GET /api/mbs/v1/artifacts/blob/<sha256>` serves a pinned tool archive too (unauthenticated): the
  first request for a sha256 that GitHub reports as the digest of a `verus-dist/*` asset of an enabled
  repo copies the asset into the CAS (sha256-checked, `tool_mirrored` event, `mbs_tool_mirrored` log)
  and records a `tool` row in `mbs_artifacts`; every request answers `307` to a presigned GET of the
  CAS copy (follow redirects). Unknown hashes cost one release listing per repo per 5 min. This URL is
  the template's `url` and what Roadrunner's `verus` step and `install-verus.sh` fetch.
- Recording: `mbs run` stages the zip in the local CAS first (`url`, else `mirror` with
  `gh auth token`); the container unpacks it into the `mbs-tools` volume.
- T2: T0b lists the zip among a frontier verus node's blobs; the server provides it from the mirror,
  so the client uploads it only when the mirror cannot. The plan carries its presigned URL and
  `node-exec` unpacks it before the drift check.
- Output: exit status + the last `verification results::` line + the sorted distinct `error`/`warning`
  headers, timings removed (`execnode.verus_summary`). Notes and diagnostic order do not count.

## Tests as steps (`tests` block)

Without a `tests` block MBS verifies builds and checks only, and the repo's CI keeps re-running its
test suites (hypergoose: 22.5 min of e2e journeys). The optional `tests` block makes test runs nodes
like any other: cicd verifies them by **re-running them on its own machines** (T2), never on the
developer's word. A test node whose key is already in the ledger (same test executable, same binaries
it runs, same test list, same run spec, same fixtures, same input trees, same toolchain) is a ledger
hit and is not re-run; an unseen one is re-executed by T2, its output must reproduce, and only then is
it appended. Unchanged test runs are free; a change re-runs only the boxes whose key changed.

```json
"tests": {
  "stage": {"name": "test-build", "args": ["test", "--workspace", "--locked", "--offline", "--no-run",
                                         "--message-format=json-render-diagnostics"]},
  "fixtures": {"previous_bin": {"sha256": "<hex>", "url": "<https, optional>",
                                "mirror": "<GitHub release asset URL, optional>", "mode": "0755"}},
  "runs": [{"name": "e2e", "package": "hypergoose", "target": "e2e", "kind": null, "filter": [], "exact": false,
            "args": ["--test-threads=4"], "env": {"HYPERGOOSE_E2E_ADMIN_URL": "$PG_ADMIN_URL",
                                                 "HYPERGOOSE_E2E_PREVIOUS_BIN": "$FIXTURE/previous_bin"},
            "services": ["postgres"], "repeat": 1, "concurrency": 1, "timeout": 900, "inputs": ["backend"]}]
}
```

| field | rule |
|---|---|
| `stage` | an extra cargo stage, `test … --no-run … --message-format=json…` (cargo builds, MBS runs). Recorded like any stage: its rustc nodes (the linked test executables included) are ordinary build nodes for T1/T2, and the plan node replays it. Its name counts for `requires`. |
| `fixtures` | files pinned by `sha256`. `mbs run` stages them in the local CAS (`url`, then `mirror` with `gh auth token`; a file already in the CAS needs neither) and mounts them read-only at `/mbs/fixtures`; `$FIXTURE/<name>` in a run's `env` is that file. `mode` `0644` (default) or `0755`. |
| `runs[].package/target/kind` | the test executable: the `profile.test` artifact cargo reports for that target of that package. `kind` (`lib`, `bin`, `test`) picks one when a lib and a bin share a name; it needs `CARGO_BIN_NAME` and `CARGO_TARGET_TMPDIR` in `rustc.keep`. |
| `filter`, `exact`, `args` | libtest selection: filters, `--exact`, and from `args` only `--skip X`, `--test-threads=N`, `--ignored`, `--include-ignored`, `--show-output` (MBS sets the output format). |
| `env` | extra environment of each test process; `$PG_ADMIN_URL` (needs `services: ["postgres"]`) and `$FIXTURE/<name>` are substituted; `MBS_*` is reserved. |
| `repeat`, `concurrency`, `timeout` | `repeat` processes (1–100), at most `concurrency` at once (1–32), each killed with its process group after `timeout` s (1–14400, default 900). |
| `inputs` | git paths the tests may read, part of the test node's key and extracted for T2 (default: the workspace). |

Two nodes per run, both verified:

- **`testlist:<run>`**: `<exe> --list --format terse <selection>` and the same with `--ignored`,
  network off. Inputs: the executable's file sha (from its rustc node), the selection, the toolchain.
  Output `H({"status", "tests": listed − ignored, "ignored"})`, both sorted; the names ride in the node
  record. cicd, not the developer, fixes the set of tests a run must pass.
- **`test:<run>`**: the run's repetitions; in **every** repetition exactly the testlist's expected set
  (listed − ignored; with `--ignored` only the ignored ones, with `--include-ignored` both) must
  report `ok`, nothing may fail, the exit must be 0. Then

  ```
  run_spec = H({"v": "mbs-test-run/1", "run": <run, defaults filled>, "fixtures": {name: {sha256, mode}},
                "stage": <test-build args>})
  output   = H(["mbs-test-pass/1", <testlist output>, <run_spec>])   # sha256 of cjson
  ```

  The pass output depends on nothing about timing or logs, so an honest pass reproduces exactly.
  Otherwise `status != 0`, `output = H({"status", "failure"})` (failing test names, per repetition),
  `all_pass=false`, `mbs run` prints the failing tests, and a submission is `outcome_failing`. The key
  covers the executable, every binary it runs (`CARGO_BIN_EXE_<name>`: the uplifted output of the
  package's `bin` rustc node, e.g. `$TARGET/debug/hypergoose`; a change to the binary alone is not a
  ledger hit), the testlist key and output, the run spec hash, the fixtures, the input trees and the
  image. `mbs run` also reuses a passing result with the same key from `~/.cache/mbs/tests` (it says
  `CACHED`; `--clean` or `MBS_TEST_CACHE=0` re-runs); that only saves local time, cicd still re-runs an
  unseen key.

**T0b (a cheap pre-filter, not the proof).** For every run of the BASE template, cicd re-derives both
nodes' commands and inputs from the base template and this DAG (the executable is the one `--test`
rustc node of `package`/`target`) and checks that `test.output` is
`H(["mbs-test-pass/1", testlist.output, run_spec])`. A run with no node is `tests_missing`; any other
difference (a weaker selection, a pass hash for another list, test nodes the base template does not
have) is `tests_mismatch`. `requires` may name the stage and `testlist:*` / `test:*` patterns.

**T2.** An unseen test node is a frontier node like any build node. The plan entry carries the test
list (node-exec checks it hashes to the node's testlist input), `services` and a wall budget
(`timeout_s` = waves of repetitions × `timeout` + 15 min). `mbs node-exec` does the trusted prep with
network (toolchain digests, the executable and the binaries it runs from their blobs, the fixtures
sha256-checked, the input trees checked against their git ids), then runs the repetitions with **the
same code as the recorder** (`testnodes.run_repetitions` + `judge`) in the jail: no network (only
loopback, so tests can talk to their own servers on 127.0.0.1), uid 65534, no capabilities, env -i.
Test nodes run alone on the engine, one at a time after the normal nodes (`mbsadmit`: heavy), so their
timing is not squeezed by parallel compiles. A run that fails in T2 where the developer's passed is `t2_mismatch`, naming the failing
tests (`test:e2e did not reproduce | tests did not pass in T2 (1 of 1 repetitions failed): j2_…`).

Fixtures in T2: T0b lists them among the test node's blobs; the server first tries to fetch each one
itself into the MBS CAS (sha256-checked, like the pinned Verus zip): `mirror`/`url` naming a GitHub
release asset (`https://github.com/<repo>/releases/download/<tag>/<name>`) of an enabled MBS repo is
read with the server's GitHub App credentials (private repos work); any other `url` only over https
to a public address (never into the lab network). Only when that fails does the client upload the
copy `mbs run` staged.

The submission gains `tests` (runs, expected count, passed, per run `testlist_proof` / `test_proof` =
`t2` or `ledger`, `root` = MTH of the test nodes' `(key, output)`), shown on the submission page and
by `mbs status`/`submit`. The accepted `mbs/verify` description ends `· tests 7/7 re-run` (every test
node reproduced on T2), `· tests 7/7 (ledger)` (all ledger hits) or `· tests 9/9 (2 re-run)` (mixed),
≤ 140 chars. An all-hit resubmission is accepted without a T2 job.

**Services: PostgreSQL without a network.** `services: ["postgres"]` never means a database container,
anywhere. The tests reach PostgreSQL only through a Unix socket: trusted code next to them runs a tiny
forwarder (`mbs/src/mbs/pgsock.py`: `/mbs/pg/.s.PGSQL.5432` → one TCP address) and `$PG_ADMIN_URL` is
`postgresql://<role>:<password>@%2Fmbs%2Fpg/postgres` (the percent-encoded host is the socket
directory for libpq and sqlx alike; unlike `?host=/mbs/pg` it survives harnesses that replace the text
after the last `/`, such as hypergoose's e2e support). The role in both places is `LOGIN CREATEDB`,
never a superuser, so tests create and drop their own databases.

- **T2:** for that node only, ci-dagger `mbs-verify` creates a throwaway role
  `mbs_t2_<job8>_<rand8>` (`LOGIN CREATEDB`) on the engine VM's **native** PostgreSQL 18 through
  `--pg-admin-url=file:///etc/woodpecker/pg-mbs-t2-admin-url` (role `mbs_t2_admin`: `LOGIN CREATEDB
  CREATEROLE`, nothing else), with a random password sent as a SCRAM verifier, `CONNECTION LIMIT 64`,
  `VALID UNTIL` now + the node's budget + 30 min, under `createrole_self_grant = 'set, inherit'` (so
  `mbs_t2_admin` can drop the role's databases). The role's URL reaches the node container as
  the Dagger secret env `MBS_PG_ADMIN_URL` (never node.json, never logged); `node-exec` forwards the
  socket to it. After the node, always (pass, failure, timeout): the role's sessions are terminated,
  every database it owns is dropped `WITH (FORCE)`, then the role. Leftovers after a crash: every
  mbs-verify job with such a node first sweeps `mbs_t2_*` roles whose `VALID UNTIL` has passed, and the VM's
  `ci-mbs-pg-reap` timer (ci-dagger `vm/ci-mbs-pg-reap`, installed by `vm/provision-mbs-t2.sh`) does the same hourly; `ci-pg-reap`
  keeps reaping `ci_*` databases.
- **`mbs run`:** an isolated native cluster on the host (`MBS_PG_BIN`, `PATH`,
  `/opt/homebrew/opt/postgresql*/bin`, `/usr/local/opt/postgresql*/bin`, `/usr/lib/postgresql/*/bin`,
  `/usr/local/pgsql/bin`, `/opt/homebrew/bin`, `/usr/local/bin`),
  `initdb` under `~/.cache/mbs/pg`, a random port, scram-sha-256, the tests' role `mbs_test`
  (`LOGIN CREATEDB`, created in single-user mode; passwords on stdin, never argv or a file), stopped
  and deleted afterwards. Its URL goes to the test container as `MBS_PG_ADMIN_URL` (environment only)
  and `mbs record-tests` forwards the socket exactly like node-exec. The container reaches the host at
  `host.docker.internal`: Linux listens on the docker bridge gateway with
  `--add-host=host.docker.internal:host-gateway`; macOS Colima listens on 127.0.0.1 and maps the name
  to 192.0.2.52; Docker Desktop/OrbStack resolve it themselves. `MBS_PG_LISTEN` / `MBS_PG_HOST`
  override both sides. No binaries: `mbs run` exits 2 with the install command.

Local and T2 runs use the same repetition, judging and socket code, the same uid (65534) and the same
environment. Locally the test container is not network-isolated (Docker does not give it the
namespace capability), so a test that needs the network passes on your machine and fails in T2
(`t2_mismatch`): tests must be hermetic.

Compatibility: node keys and outputs of every existing kind are unchanged (proved on the recorded
hypergoose and bingo DAGs and on the synthetic golden values in `mbs/tests/test_testnodes.py`);
templates without `tests` produce the same DAG byte for byte. The tooling digest changes, so the
first `mbs run` after the upgrade rebuilds its target once; ledger hits keep hitting.

## Platform support (v1)

| host | recording | status |
|---|---|---|
| x86_64 Linux + Docker | native | supported |
| Apple Silicon + Docker Desktop/OrbStack, or Colima `--vm-type vz --vz-rosetta` (Rosetta) | emulated by Rosetta | supported |
| aarch64 Linux + Docker + qemu binfmt for amd64 | QEMU user mode, `--ulimit stack=-1:-1` | supported, slow (bingo cold ≈ 45 min, 1-line change ≈ 12 min) |
| anything else | — | `mbs run` refuses with `platform_unsupported` and the fix |

## How it works page and time saved

`/mbs/how-it-works` explains MBS in a 27-slide deck in six chapters (why, a box, the tree, a real
check, faster over time, time saved; `?slide=<id>` links one; a "?" glossary explains each term),
then walks through one real submission (`?run=<id>`, default: hypergoose PR #69's day-to-day push
`a293bfb1`; the slides tell the story with bingo PR #64), stage by stage, ending with the time it saved.
The page never presents a signature as proof: the signature says who submitted a run; a box is
proven by a ledger hit or by re-running it in T2. Tests are boxes like any other (`testlist` +
`test`, see "Tests as steps"); the tests slide shows a real run's test boxes, and notes that each
test box re-runs alone in T2 against a throwaway role on the engine VM's native PostgreSQL.

The time-saved numbers come from `GET /api/mbs/v1/submissions/{id}/savings`, which reads Roadrunner's recorded
durations (the analytics collector's `an_pipelines`) next to the submission's own tier timings:

- **Check the PR:** without MBS = the same git tree pushed to the base branch, every check
  (MEASURED); with MBS = the PR's own Roadrunner run (MBS-covered steps skipped) + MBS's
  T0a/T1/T0b/upload/T2 wall (MEASURED). No same-tree push yet ⇒ a median of pushes that ran
  every check (ESTIMATED). A PR whose Roadrunner run skipped nothing gets no credit.
- **Deploy:** without MBS = the median of the repo's deploys that compiled since its first MBS
  submission (ESTIMATED); with MBS = this tree's deploy, which pulled the verified binary
  (MEASURED). Pulled vs compiled is inferred: a verified release existed before the deploy started.
- Recording on the developer's machine is not counted in these bars. No analytics DB ⇒ the page
  says so and draws no bars.
- **From scratch (`work`, C10):** every box of the run's DAG, test boxes included, at the T2 seconds
  recorded when it entered the ledger, summed per kind (MEASURED machine time), with what this run
  re-ran and which submissions verified the boxes it reused (`origins`, across repos).
- **Push to green (hypergoose PR #69, push 2):** 15m 43s with MBS (record 7m 04s, 6.4 min of it the
  e2e journeys, + MBS verify 8m 22s) vs 21m 36s–24m 57s for the GitHub Actions Rust job with E2E
  (MEASURED, linked runs); with the `mbs` label that job takes 1m 49s (E2E skipped). These clock times
  are recorded constants in `lib/mbsStory.ts` (`GREEN`), not read from the API.
- **Not normal:** hypergoose PR #69 push 1 (T2 56m 30s) and PR #66's first run were slowed by a T2
  admission bug (heavy boxes waited out the 5-min starve), fixed in ci-dagger v0.10.1 (cicd #62).
  The "faster" chart marks them † and leaves them off its scale; push to green leaves push 1 out.
- **Per week (`deploy.cadence`):** successful deploys in the history window read; the page shows
  `(compile median − pull median) × deploys ÷ days × 7`, labelled ESTIMATED with the formula.

## Operations

- **State:** Postgres tables `mbs_*` (migrated idempotently at startup), blobs in the app's
  SeaweedFS bucket (`services: [postgres, minio]`, `cas/<sha256>` gzip-1, `src/<owner>/<name>/<tree>.tar.gz`).
  The ledger's Ed25519 log key is generated on first boot and stored in `mbs_config`; its public
  key is served by `GET /api/mbs/v1/version` and `/log`.
- **Public paths:** `GET /api/mbs/v1/version` and `GET /api/mbs/v1/artifacts/*` only.
- **T2 poller:** in-process, every 3 s, singleton via the `t2-poller` lease row; a pipeline that
  ends without a valid result is retried once, then the submission goes to `error`. A pipeline
  Woodpecker reports `killed`/`canceled` (no result) counts as infrastructure instead: the same plan
  is re-dispatched up to 2 more times on its own budget, each at half the node `--parallel`
  (8 → 4 → 3), since an engine VM that runs out of memory and swap stalls the agent past its
  1-minute workflow lease and ends the run exactly like a cancel. A third kill is `t2_error`.
- **Pipeline timeout:** Roadrunner onboards repos at a 45-min Woodpecker timeout, which kills a
  longer T2 run ("Canceled" at 2700 s). Before its first dispatch per process the poller raises the
  `MBS_WOODPECKER_REPO` timeout to `MBS_JOB_TIMEOUT_S` (120 min) through the bot's admin token and
  records a `wp_timeout_raised` event (before/after); re-onboarding never lowers it again.
- **Presign fallback:** if `s3.example.com` is unreachable for a client or engine, the CLI and
  `node-exec` fall back to `PUT/GET /api/mbs/v1/blobs/<sha256>` (authenticated, hash-checked).
- **Reject codes** are stable (`bad_token … superseded`); the MBS tab explains each one.
- **Rollback:** `mbs repo disable <owner/name>` or the switch on `/mbs/repos` (submissions refused,
  artifacts no longer served),
  or revert the merge. Removing the `mbs` label on a PR restores the full Roadrunner CI for it.
- `mbs/verify` is **not** a required check; making it one is a repo setting.
- **T2 memory admission** (ci-dagger v0.10.1, `mbsadmit`): budget `mbs_t2_mem_percent` (50) % of the
  engine VM's MemTotal, `mbs_t2_parallel` (4) slots, node limit budget/slots (>= 1.5 GiB), headroom 10 %
  of RAM, starve 5 min. Heavy nodes, `test` nodes included, run alone after the others with the whole
  budget. Since v0.10.1 a lone heavy node is admitted when a normal node's room is free; v0.10.0 asked
  for budget + headroom (11.7 + 2.35 GiB) while VM 153 idles at about 12.0 of 23.5 GiB available
  (the engine's resident memory), so every heavy node sat out the full 5-min starve: hypergoose #69
  push 1's first attempt (Woodpecker #179) had a T2 wall of 2761 s for 954 s of work, the accepted
  retry took 56m30s, and #66 push 1 got only 1.14x parallelism. Waits of
  5 s or more are logged: `admission: waited Xs for memory before <node>` in the step log.

### T2 PostgreSQL provisioning (engine VMs)

Test boxes with `services: ["postgres"]` use the native PostgreSQL 18.6 on the engine VMs (VM 153 =
192.0.2.18, VM 154 = 192.0.2.19; listens on localhost and docker0 192.0.2.71). Host side:
the proxmox-management page
[Woodpecker CI + Dagger, MBS T2](https://proxmox.docs.exowatt.com/services/infrastructure/woodpecker/#mbs-t2-merkle-build-service-verifier).

| what | on each VM |
|---|---|
| admin role | `mbs_t2_admin`: `LOGIN CREATEDB CREATEROLE NOSUPERUSER NOREPLICATION NOBYPASSRLS` |
| secret file | `/etc/woodpecker/pg-mbs-t2-admin-url` = `postgresql://mbs_t2_admin:<pw>@192.0.2.71:5432/postgres`, root:woodpecker 0640, **no trailing newline** (115 bytes); passed by `.woodpecker/mbs-verify.yaml` as `--pg-admin-url` |
| pg_hba | `host all /^mbs_t2_ 192.0.2.0/16 scram-sha-256` (line 134), after the `ci_test` line |
| reaper | `ci-mbs-pg-reap.timer`, hourly, runs `/usr/local/sbin/ci-mbs-pg-reap`: drops `mbs_t2_<8 hex>_<8 hex>` roles past `VALID UNTIL` and their databases (same SQL as the per-job sweep; a ci-dagger unit test keeps them identical) |
| unchanged | role `ci_test` (`LOGIN CREATEDB`, not `CREATEROLE`: every PR CI job sees its password), `/etc/woodpecker/pg-ci-test-url`, `ci-pg-reap` (drops `ci_*` databases older than 6 h, never roles) |

Per-node roles can `CONNECT` to other databases (the PUBLIC default) but cannot read tables owned by
`ci_test`. After hypergoose #69, 0 `mbs_t2_<job>` roles were left on either VM.

- **Provision** (done on both VMs on 2026-10-28): on the VM, from a ci-dagger checkout,
  `sudo bash vm/provision-mbs-t2.sh`. Idempotent: creates the role and the secret file, appends the
  pg_hba line (reload + parse-error check), installs `ci-mbs-pg-reap` + `.service`/`.timer`, then
  checks the login.
- **Rotate** the admin password: delete `/etc/woodpecker/pg-mbs-t2-admin-url` and re-run the script
  on that VM (a present file is kept).
- **Check the login** the way an engine container makes it, from the Dagger engine's network
  namespace (from the VM host itself, 192.0.2.71 is reached from 192.0.2.1xx, which pg_hba refuses):

  ```bash
  PGPASSWORD=… nsenter -t $(pgrep -o -x dagger-engine) -n psql -h 192.0.2.71 -U mbs_t2_admin -d postgres
  ```

- **`t2_error` `services_unavailable: …`**: T2 could not give a test node its database. `services_unavailable:
  the node needs PostgreSQL and mbs-verify has no --pg-admin-url` means the pipeline lacks the flag;
  `services_unavailable: create role …` means `mbs_t2_admin` could not log in or create the role.
  Check the file (exists, 0640 root:woodpecker, no trailing newline: `sudo tail -c1 <file> | od -c` must not print `\n`), the
  pg_hba line, and the login above. Incident: hypergoose #69 push 1's first submission (`6156d365`)
  failed this way because the file ended in a newline (psql asked for database `postgres\n`); fixed on
  both VMs, and ci-dagger v0.10.1 trims `--pg-admin-url`.

## Measured runs

hypergoose (template: build boxes from hypergoose #65, test boxes from #68). Recorded on an Apple
Silicon Mac (Colima + Rosetta); PRs #66 and #69 were opened to measure and closed. All ACCEPTED.

| PR, push | commit | submission | boxes | ledger hits | re-run | upload | T2 | total | notes |
|---|---|---|---|---|---|---|---|---|---|
| #66, 1 | 28176a1 | `26b1a47f-f5a3-4725-a9ee-620a26e5d060` | 728 | 468 (from bingo, cross-repo) | 260 | 4m43s (383 blobs, 943.7 MB raw / 289 MB) | 15m13s | 20m10s | build boxes only |
| #66, 2 | 1285afd | `5960f78a-dffe-48de-a258-b9eed9cce9c5` | 728 | 719 | 9 | 0.4 s | 52 s | 1m08s | |
| #69, 1 | 7f475a3 | `1da673a3-ee11-429b-914c-37fdce69159a` | 1202 | 1040 | 162, all 10 test boxes | 3.9 s | 56m30s | 56m48s | record 808 s; T2 inflated by the v0.10.0 admission bug; `tests 11/11 re-run` |
| #69, 2 | 735ca29 | `a293bfb1-3d7e-4195-a01e-fa69099588ff` | 1202 | 1183 | 19 | 0.3 s | 8m03s (cpu 11m58s) | 8m22s | ci-dagger v0.10.1; record 7m04s; `tests 11/11 re-run` |

- #69 boxes: rustc 1103, build-run 77, clippy 7, fmt 2, guard 1, plan 1, verus 1, testlist 5, test 5.
  Test boxes re-ran on the engine VM's native PostgreSQL.
- #69 push 2 recording, journeys: `e2e` 7/7 77 s, j6 serial x20 72 s, j6 x10/4 11 s, j7 serial x20 191 s,
  j7 x10/4 31 s. Copy to the submitting machine 4 s. Slowest T2 boxes: `test:e2e-j7-serial` 2m00s,
  `test:e2e` 1m12s, `test:e2e-j6-serial` 59 s.
- Push to green, #69 push 2: 15m43s (7m04s record + 0m17s copy/submit + 8m22s verify), against about
  22-25 min for the GitHub Actions Rust job alone before MBS.
- GitHub Actions `tests.yml` Rust job: 24m57s on hypergoose #65 before MBS (E2E alone 1353 s); on #69,
  21m36s for push 1 (started on PR open, before the `mbs` label, so E2E ran) and 1m49s for push 2
  (E2E skipped).

## Known limits

- `mbs submit --wait` stops watching after 30 min (exit 3, `still verifying after the watch timeout`)
  while T2 continues: follow with `mbs watch <id> --timeout 3600`.
- `mbs watch` (native binary) has no `--once` and rejects it; for one snapshot use `mbs status`. Older
  copies of the use-mbs skill still mention `--once`.
- The Rosetta warning names only Docker Desktop/OrbStack; Colima with `--vm-type vz --vz-rosetta`
  works too.
- The T2 step log is buffered to `/tmp/mbs-dagger.err` and only tailed at the end: no live progress
  in `gh rr logs` while it runs.
- Recording on one machine and submitting from another means copying the run dir **and every CAS blob
  the run references**, not only blobs newer than the run: a blob already in the recorder's cache is
  still needed (#69 push 1's first submit was `blobs_missing` until 830 blobs were copied).
- Test boxes run one at a time in T2 (heavy). `mbs run` also runs the tests locally (about 6.5 min
  for hypergoose) even though T2 re-runs unseen ones. Both are deliberate for now.
- Locally the test container has network (Docker gives no namespace capability); in T2 only
  loopback. A non-hermetic test passes locally and fails in T2 as `t2_mismatch` naming the tests.
