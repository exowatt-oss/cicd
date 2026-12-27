---
name: use-mbs
description: Verify a Rust PR with MBS (Merkle Build Service) instead of waiting for full CI — record the base branch's pipeline locally with the `mbs` CLI, submit the signed result, and let cicd re-run only the build steps its ledger has never seen. Use when the user says "use MBS", "/use-mbs", "verify locally", "mbs submit", "mbs run", "mbs repo enable", "opt a repo in to MBS", "Merkle Build Service", or works on a PR labelled `mbs` in an opted-in repo (e.g. Exowatt-Labs/bingo).
---

# use-mbs — MBS (Merkle Build Service)

MBS lets your machine do the build and cicd check the math: `mbs run` records the base branch's
pipeline (`.mbs/pipeline.json`) in the pinned linux/amd64 toolchain container, `mbs submit` sends a
signed token; cicd verifies structure (T0), looks every build step up in its append-only ledger (T1)
and re-executes only the steps it has never seen (T2). The PR gets the `mbs/verify` commit status.

Rules for every command below: run it with a timeout (your tool's timeout or `timeout N`), never
interactively — `export GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1`; ssh with
`-o BatchMode=yes -o ConnectTimeout=10`. `mbs` itself never prompts. Exit codes: 0 ok · 1
rejected/failed · 2 usage/config (fix and retry) · 3 infrastructure (retry later or fall back).

## 1. One-time setup

```bash
# mbs: one static binary (macOS/Linux) at ~/.local/bin/mbs; needs gh logged in
timeout 180 sh -c "gh api repos/Exowatt-Labs/mbs/contents/install.sh -H 'Accept: application/vnd.github.raw' | sh"
# Python-only fallback (the recorder zipapp, Python >= 3.9):
#   timeout 180 sh -c 'curl -fsSL --max-time 60 -H "Authorization: Bearer $(gh auth token)" \
#     https://cicd.apps.exowatt.com/api/mbs/v1/cli/install.sh | MBS_FORCE_PYZ=1 sh'
timeout 300 mbs setup           # idempotent, never prompts; re-run until it says "ready"
timeout 30 mbs agent-guide      # native mbs: the full loop, exit codes, reject → fix table
```

`mbs setup` checks Docker, linux/amd64 execution (Apple Silicon: Rosetta in Docker Desktop/OrbStack,
or Colima started with `--vm-type vz --vz-rosetta`, which works although the warning names only the first two;
aarch64 Linux: `docker run --privileged --rm tonistiigi/binfmt --install amd64`), `gh auth`, your
SSH signing key (default `~/.ssh/id_ed25519`, override `MBS_SIGNING_KEY`; passphrase keys must be in
`ssh-agent`; `sk-*` keys are refused) and registers it, then prints next steps. Every ✗ line carries
its exact fix. Exit 0 ready · 2 fix needed · 3 cicd unreachable. Track setup on
https://cicd.apps.exowatt.com/mbs ("Get started" ticks itself).

## 2. Opt in

* Repo: a cicd admin enables it — `timeout 60 mbs repo enable <owner/name>` (or the cicd UI, MBS →
  Repositories) — and the base branch carries `.mbs/pipeline.json`. Otherwise every submission is
  `repo_not_opted_in` — use normal CI. `mbs repo list` shows what is enabled (anyone may list; changing
  needs a cicd admin, else `needs_admin`). Never enable or disable a repo without the user's intent.
* PR: add the label `mbs` — `timeout 60 mbs pr optin <N>` (= `gh pr edit <N> --add-label mbs`).
  Labelled PRs skip the Rust steps of Roadrunner CI; the `mbs/verify` status replaces them.
  Never submit for an unlabelled PR, and never add the label without the user's intent.

## 3. The loop (every push)

```bash
git fetch origin                                   # base must be current: origin/<base>
timeout 7200 mbs run                               # record HEAD (warm runs rebuild only what changed)
git push                                           # the token binds the exact head commit + tree
timeout 1900 mbs submit --pr <N> --wait            # T0 → T1 → upload → T2 → verdict
```

* `mbs run` options: `--commit SHA`, `--base origin/<base>` (default `origin/main`), `--jobs N`,
  `--clean`. It prints the node count, `all_pass`, failing node names and the run dir
  (`~/.cache/mbs/runs/<owner>__<repo>/<head12>/`). If `all_pass=false`, fix the code first —
  submitting a failing run is rejected (`outcome_failing`).
* Tests: when the base template has a `tests` block, `mbs run` also builds the test executables (the
  `test-build` stage), lists them and runs every template run (`test:<run>: 7/7 tests passed`, or
  `FAILED …: <test names>` — fix those tests). A run with `services: ["postgres"]` needs native
  PostgreSQL binaries on the host (`brew install postgresql@17` / `apt-get install postgresql`; MBS
  starts and deletes its own throwaway cluster, never a container). A passing run with the same key is
  reused from `~/.cache/mbs/tests` and printed as `CACHED`. cicd fixes WHICH tests must pass and
  verifies THAT they pass by re-running every test run it has not seen before on its own machines
  (T2); an unchanged run is a ledger hit and costs nothing. The PR status says `tests N/N re-run` or
  `tests N/N (ledger)`. Tests must be hermetic: in T2 they have no network (loopback only) and reach
  PostgreSQL only through `$PG_ADMIN_URL` (a `LOGIN CREATEDB` role, not a superuser).
* Commit and push exactly what you recorded: a different head is `head_mismatch`; record again
  after every new commit (and after the base branch's template changes: `template_changed`).
* `mbs submit` refuses an unlabelled PR and prints `mbs pr optin <N>`; `--no-wait` returns after
  sealing; `mbs status [ID | --pr N]` shows the latest verdict later.
* `mbs submit --wait` stops following after 30 min (`--timeout`, default 1800 s): exit 3 "still verifying
  after the watch timeout" while T2 keeps running. Do not resubmit; follow it with
  `timeout 3700 mbs watch <ID> --timeout 3600`.
* `timeout 3700 mbs watch [ID | --pr N] --timeout 3600` follows a submission live (stage times, T2
  elapsed against its estimate, then the verdict); without `--timeout` it gives up after 1800 s. For one
  snapshot use `mbs status`; `mbs watch` has no `--once`. Exit codes as `mbs submit`.
* Recording on one machine and submitting from another: copy the run dir AND every CAS blob the run
  references (`~/.cache/mbs/cas`), including blobs that were cached before the run; otherwise the
  submission is `blobs_missing`.
* Disk: `timeout 600 mbs gc [--keep N] [--dry-run]` keeps the newest N runs per repo (default 2) and the blobs they use.

## 4. Reading results

`mbs submit --wait` / `mbs status` / `mbs watch` print the tier timeline (T0a, T1, T0b, upload, T2
wall/sum), nodes · ledger hits · frontier, the final state (`ACCEPTED`, `REJECTED at <tier>: <code> —
<title>`, `ERROR`) and the page `https://cicd.apps.exowatt.com/mbs/submissions/<id>` (also the PR
status link). A reject also prints `fix:` (plain words) and `run:` (the exact command) — follow those
first; the table below is the same mapping.

| code | meaning → action |
|---|---|
| `pr_not_opted_in` | PR lacks label `mbs` → `mbs pr optin N` (if intended) |
| `repo_not_opted_in` | repo disabled or no template on the base → `mbs repo list`; a cicd admin runs `mbs repo enable <owner/name>` (if intended), else use normal CI |
| `platform_unsupported` | no linux/amd64 recording → the `mbs setup` amd64 fix |
| `sig_unknown_key` / `sig_invalid` / `sig_key_type` | → `mbs keys register`; ed25519 key |
| `signer_mismatch` | token signer ≠ your `gh` login → re-run `mbs run` logged in as yourself |
| `head_mismatch` / `tree_mismatch` / `base_mismatch` | pushed head ≠ recorded → `git push`, `mbs run`, resubmit |
| `template_changed` / `pipeline_root` / `client_outdated` | base template or server changed → `mbs self-update`, `mbs run` |
| `toolchain_not_allowed` / `toolchain_drift` | toolchain ≠ template's pinned digests → `mbs self-update`; don't patch the template |
| `outcome_failing` | a check/build failed locally → fix the code |
| `dag_root` `key_payload` `output_payload` `inputs` `cycle` `plan` `release` `checks_missing` `checks_differ` `requires_missing` `forbidden_flag` `unsupported_kind` | the recording does not match the base pipeline → `mbs run --clean`, resubmit; if it persists, fall back |
| `tests_missing` | a test run of the base template's `tests` block has no node → `mbs self-update`, `git fetch origin`, `mbs run --clean`, resubmit |
| `tests_mismatch` | a test node is not the pass hash of its verified test list under the base template's run spec (weaker selection, other list, extra test nodes) → `mbs run --clean`, resubmit; if it persists, fall back |
| `ledger_conflict` / `t2_mismatch` | a step did not reproduce (non-determinism or tampering) → fall back to normal CI and report it. For a `test:<run>` node the message names the tests that failed on cicd's machine: they pass locally but not hermetically (network, timing, host state) → fix them |
| `blobs_missing` / `blob_hash` | upload incomplete → resubmit (`mbs run` again if the local CAS was cleaned) |
| `t2_error` / `dispatch_filtered` / `superseded` | infra / newer submission → resubmit or fall back |

Ledger proofs: `mbs log` (signed tree head), `mbs proof --submission ID` (log consistency since
acceptance), `mbs proof --key K` (node membership).

## 5. Fall back (any time)

```bash
timeout 60 mbs pr optout <N>     # removes label `mbs`
git commit --allow-empty -m "ci: rerun" && git push   # next push runs the normal Roadrunner CI
```

Fall back when MBS rejects with a code you cannot fix, T2 errors twice, the server is unreachable
(exit 3), or your host cannot record linux/amd64. Test suites run under MBS only when the base
template has a `tests` block; otherwise (e.g. suites not listed there) they stay in normal CI.

Template `tests` block (base branch `.mbs/pipeline.json`; details in cicd `docs/mbs.md`):

```json
"tests": {"stage": {"name": "test-build", "args": ["test", "--workspace", "--locked", "--offline", "--no-run", "--message-format=json-render-diagnostics"]},
          "fixtures": {"<name>": {"sha256": "<hex>", "url": "<optional>", "mirror": "<optional release asset>", "mode": "0755"}},
          "runs": [{"name": "e2e", "package": "<pkg>", "target": "<test target>", "kind": "lib|bin|test (optional)",
                    "filter": [], "exact": false, "args": ["--test-threads=4"],
                    "env": {"DB_URL": "$PG_ADMIN_URL", "BIN": "$FIXTURE/<name>"}, "services": ["postgres"],
                    "repeat": 1, "concurrency": 1, "timeout": 900}]}
```

A fixture's `mirror` / `url` lets cicd fetch it itself (a GitHub release asset of an MBS repo, or a
public https URL); otherwise `mbs submit` uploads the copy `mbs run` staged.

## Never

* Never edit `.mbs/pipeline.json` in the same PR to make MBS pass — the base branch's template is the
  one that counts (a PR-side edit is ignored and never yields a deployable artifact).
* Never submit for an unlabelled PR or a commit you have not pushed.
* Never run any of these commands unbounded or interactively; never paste tokens (`gh auth token`)
  into chat, files or commits.
