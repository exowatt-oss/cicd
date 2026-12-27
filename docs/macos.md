# macOS builds and releases on Roadrunner

Roadrunner's engine VMs are Linux. macOS work (Xcode, Swift, `.app` bundles, `hdiutil`, `notarytool`)
runs on a dedicated Woodpecker agent on an Apple silicon Mac, labelled `!tier=macos`. It takes **only**
workflows that ask for it. A workflow that does not ask for it never lands there, and a workflow that
asks for it never lands on Linux.

The lane has one agent, `rr-macos-1` (Woodpecker id 70), on a company-owned office Mac mini
([Host](#install)). It runs one workflow at a time; others queue. Personal machines must never be
registered as Roadrunner agents. The same Mac also hosts a Linux engine VM (agents
`dagger-ci-mini-1/-2`) that takes ordinary Roadrunner work (pull requests, push CI, deploys) next
to VM 153/154 and pauses while `rr-macos-1` builds ([Shared Mac mini yield](roadrunner.md#shared-mac-mini-yield)).

Releases (GitHub Release, Homebrew tap) and Node SEA / Go / Rust cross-builds do **not** need the Mac:
they run on the Linux agents (see `Exowatt-Labs/devbox` `.woodpecker/release.yaml`, below).

## Use it

Add this to the workflow file (one `.woodpecker/*.yaml` = one workflow):

```yaml
labels:
  platform: darwin/arm64
  tier: macos
when:
  - event: [push, tag, manual]   # never pull_request (see "Rules")
steps:
  - name: build
    image: bash                  # local backend: the "image" is the Mac's own bash
    commands:
      - xcodebuild -version
      - pnpm install --frozen-lockfile && pnpm build
```

What a step gets (as set up by [`install.sh`](#operations)):

| | |
|---|---|
| User | `roadrunner` (uid 451): a standard account, not admin, no sudo, no password, no GitHub/AWS/SSH credentials; cannot read any other user's home |
| `HOME`, cwd | a fresh `…/woodpecker-local-*/home` and `…/workspace` per workflow, deleted when it ends |
| Node | 24.22.2 (official build, `/opt/roadrunner/tools/node24`) |
| pnpm / yarn | corepack shims: the version in the repo's `packageManager` (cache `~roadrunner/.cache/corepack`) |
| Rust | rustup stable + `x86_64-apple-darwin` target in `~roadrunner/.cargo`; `rustup target add` / `rust-toolchain.toml` work |
| Xcode | the host's `/Applications/Xcode.app` (`DEVELOPER_DIR`; `xcodebuild`, `xcrun`, `swiftc`, `notarytool`, `stapler`); installed by the host's admin. `SDKROOT` is that Xcode's macOS SDK, so a newer Command Line Tools SDK on the host is never picked |
| Signing | `exo-macsign` (Exowatt-Labs/exo-macsign `a663466`) and `rcodesign` (apple-codesign 0.29.0) in `/opt/roadrunner/bin`; `EXO_MACSIGN_RCODESIGN` points at it. See [Code signing](#code-signing-and-notarization) |
| Rosetta | installed: `arch -x86_64 …` runs x64 binaries (boot checks of x64/universal builds) |
| Homebrew | `/opt/homebrew/bin` read-only (`gh`, `git`, `git-lfs`, `jq`, …, installed by the host's admin); `brew install` is not possible from a pipeline |
| `hdiutil` (disk images) | `/opt/roadrunner/bin/hdiutil` wraps `/usr/bin/hdiutil`, because the host's endpoint security (Palo Alto Cortex XDR, MDM-managed) holds files on freshly mounted images and a plain `hdiutil create -srcfolder` of a large app then fails with `Resource busy`: the wrapper makes `-srcfolder` images itself (empty image, private mount, `ditto`, detach, `convert`) and retries a busy `detach`/`eject` for up to 3 min before `-force`; other verbs pass straight through. dmgbuild (electron-builder's DMG step) runs `/usr/bin/hdiutil` by full path and skips the wrapper, but it copies with `ditto` too and has not hit the problem |
| Capacity | 1 workflow at a time by default (`MAX_WORKFLOWS`): keep artifacts small, publish them, do not leave them |
| No | Docker, Dagger, `ci-dagger`, the zot cache, a Postgres: plain host commands only |

Checks: `gh rr status|watch|logs` as for every Roadrunner repo.

## Rules

- **Push, tag and manual events only.** The [PR host guard](roadrunner.md#pr-host-guard) fails every
  pull-request step that is not a `ci-dagger` call, and there is no `ci-dagger` on the Mac. PR checks
  stay on Linux.
- **Trusted code only.** Every `tier: macos` workflow runs as the same uid on a host that can reach
  the Woodpecker server, so it has a path into the lab network. Workflows of different repos share `~roadrunner/.cargo` and the corepack cache, and
  can read the agent secret, exactly like the Linux agents' `woodpecker` user. Only private Exowatt
  repos with trusted writers. The account cannot reach any admin's files or credentials.
- **Secrets** are Woodpecker repo secrets restricted to the events that need them (signing and
  publishing: `tag`), referenced with `from_secret` in the one step that uses them. Never in a file.
- Leave the Mac for work that needs macOS. Cross-builds that Linux can do belong on Linux.

## Publish a GitHub Release (any agent)

Proven in `Exowatt-Labs/devbox` (`.woodpecker/release.yaml`, `config/scripts/release.sh`): a pushed
`v*` tag runs verify → build → publish, and publish is

```yaml
  - name: publish
    image: bash
    environment:
      GH_TOKEN:
        from_secret: github_release_token
    commands:
      - gh release create "$$CI_COMMIT_TAG" dist/* --repo "$$CI_REPO" --verify-tag --generate-notes
```

On Linux, pin `gh` by version and sha256 into the checkout as devbox does. On the Mac it is in
`/opt/homebrew/bin`. The release is authored by `exowatt-woodpecker-bot`.

One-time setup per repo (operator laptop or devbox; the token is never printed):

```bash
repo=Exowatt-Labs/<name>
# 1. the bot can push (releases need write); onboarded repos already have it
gh api -X PUT "orgs/${repo%%/*}/teams/woodpecker-bot/repos/$repo" -f permission=push
# 2. repo secret github_release_token = the bot's GitHub token, tag events only
WP=https://ci.dev.exowatt.com/api; AUTH="Authorization: Bearer $(cat ~/.config/exowatt/ci/woodpecker-api-token)"
id=$(curl -fsS -H "$AUTH" "$WP/repos/lookup/$repo" | jq .id)
jq -n --rawfile v ~/.config/exowatt/ci/woodpecker-bot-github-token \
  '{name: "github_release_token", value: ($v | rtrimstr("\n")), events: ["tag"]}' |
  curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' -d @- "$WP/repos/$id/secrets" >/dev/null
```

Use the same `jq | curl` for any other secret: `value` from a file, `events` as narrow as possible. Change a secret with `PATCH $WP/repos/$id/secrets/<name>`. A `401` from `gh` means the bot
token was rotated: set the secret again.

### Homebrew tap

Use the same bot token: give the `woodpecker-bot` team push on the tap repo (step 1 with the tap's
name) and write the cask/formula with the contents API. You need neither git nor a deploy key, so the
GitHub Actions `TAP_DEPLOY_KEY` secrets are not carried over:

```yaml
  - name: tap
    image: bash
    environment:
      GH_TOKEN:
        from_secret: github_release_token
    commands:
      - bash scripts/render-cask.sh "$$CI_COMMIT_TAG" > forca.rb     # version + sha256 from dist/SHA256SUMS
      - >-
        gh api -X PUT repos/Exowatt-Labs/homebrew-forca/contents/Casks/forca.rb
        -f message="forca $$CI_COMMIT_TAG" -f content="$$(base64 < forca.rb | tr -d '\n')"
        -f sha="$$(gh api repos/Exowatt-Labs/homebrew-forca/contents/Casks/forca.rb -q .sha)"
```

## Code signing and notarization

### What exists (2026-11-27)

- **Developer ID.** Exowatt Inc, Apple team `62D5L6T44Y`: a Developer ID Application certificate
  (`.p12`) and an App Store Connect API key (role Developer) for notarization. Held by Felipe in
  `~/.config/exowatt-apple-signing` (0700, files 0600).
- **[exo-macsign](https://github.com/Exowatt-Labs/exo-macsign)** (private): one bash script over
  `rcodesign` that signs, notarizes and staples from the `.p12` **file**. It never reads or writes a
  keychain, so it runs the same on the Mac and on a Linux agent. The Mac agent has it on `PATH`
  (`/opt/roadrunner/bin/exo-macsign`, pinned to `a663466`) with `rcodesign` 0.29.0, and `install.sh`
  keeps both current.
- **Repo secrets** (Woodpecker, events `push`, `tag`, `manual`, `cron`, `deployment`; never
  `pull_request`). They are already set on `copper-browser/Copper`, `Exowatt-Labs/p3code` and
  `Exowatt-Labs/forca`:

  | Secret | → step env | What |
  |---|---|---|
  | `exo_macsign_p12_base64` | `EXO_MACSIGN_P12_BASE64` | Developer ID Application cert + key, base64 `.p12` (3DES, rcodesign can read it) |
  | `exo_macsign_p12_password` | `EXO_MACSIGN_P12_PASSWORD` | its password |
  | `exo_macsign_asc_key_p8_base64` | `EXO_MACSIGN_ASC_KEY_P8_BASE64` | App Store Connect API key, base64 `AuthKey_<id>.p8` |
  | `exo_macsign_asc_key_id` | `EXO_MACSIGN_ASC_KEY_ID` | its key id |
  | `exo_macsign_asc_issuer` | `EXO_MACSIGN_ASC_ISSUER` | its issuer id |
  | `exo_macsign_team_id` | `EXO_MACSIGN_TEAM_ID` | `62D5L6T44Y` |

  To add them to a new repo, ask Felipe. He runs this from his machine, which has the config
  directory and the bot's Woodpecker token:
  `tools/rr-secrets.sh <owner>/<repo>` in an exo-macsign checkout. It creates or updates all six.
  The values cannot be read back from Woodpecker.

### Sign a release

Build unsigned, then sign the finished bundle with exo-macsign in **one step** (steps share files,
not environment). Put the secrets on that step only. Signing and publishing workflows run on `tag`
or `manual`, never on `pull_request`.

```yaml
  - name: sign
    image: bash
    environment:
      EXO_MACSIGN_P12_BASE64: { from_secret: exo_macsign_p12_base64 }
      EXO_MACSIGN_P12_PASSWORD: { from_secret: exo_macsign_p12_password }
      EXO_MACSIGN_ASC_KEY_P8_BASE64: { from_secret: exo_macsign_asc_key_p8_base64 }
      EXO_MACSIGN_ASC_KEY_ID: { from_secret: exo_macsign_asc_key_id }
      EXO_MACSIGN_ASC_ISSUER: { from_secret: exo_macsign_asc_issuer }
      EXO_MACSIGN_TEAM_ID: { from_secret: exo_macsign_team_id }
    commands:
      - exo-macsign doctor
      - >-
        exo-macsign release dist/Foo.app --entitlements build/entitlements.plist
        --zip "dist/Foo-$$CI_COMMIT_TAG.zip" --dmg "dist/Foo-$$CI_COMMIT_TAG.dmg"
        --timeout 36000 $${DRY_RUN:+--dry-run}
      - codesign --verify --deep --strict --verbose=2 dist/Foo.app
```

`release` signs inside-out with hardened runtime and a secure timestamp, verifies, notarizes, staples
and writes the zip and dmg. Use `sign`, `notarize --staple` and `verify --notarized` on their own
when a build tool needs them separately (P3 Code calls exo-macsign from electron-builder's
`afterSign`). A repo may vendor its own copy (P3 Code has `exowatt/exo-macsign`). It finds the
agent's `rcodesign` through `EXO_MACSIGN_RCODESIGN`.

Do not use a keychain. The agent is a LaunchDaemon with no login session, so tools that look an
identity up through the user's keychain search list find nothing. `.p12` exports must use 3DES:
rcodesign 0.29 reads OpenSSL 3's default AES `.p12` as `incorrect password` (`exo-macsign doctor`
catches this).

**Dry run.** A manual pipeline with the variable `DRY_RUN=1` signs with the real Developer ID and
verifies (`codesign --verify --deep --strict`), but does not notarize (`--dry-run`: nothing goes to
Apple) and does not publish. Guard every publish step (GitHub Release, tap, update feed) with
`when: evaluate: 'DRY_RUN != "1"'`. Dry-run outputs are not notarized, so never ship them.

### Timeouts

Notarization can take **hours** for our team right now. The pipeline timeout is a Woodpecker
**repo** setting in minutes (server default 45). Non-admins can set at most 120, so a Woodpecker
admin sets it higher for every repo that notarizes, together with exo-macsign's `--timeout`
(seconds, default 3600):

```bash
WP=https://ci.dev.exowatt.com/api; AUTH="Authorization: Bearer $(cat ~/.config/exowatt/ci/woodpecker-api-token)"
id=$(curl -fsS -H "$AUTH" "$WP/repos/lookup/<owner>/<repo>" | jq .id)
curl -fsS -X PATCH -H "$AUTH" -H 'Content-Type: application/json' -d '{"timeout": 720}' "$WP/repos/$id" | jq .timeout
```

The Mac runs one workflow at a time (`MAX_WORKFLOWS`). A notarizing release holds that slot until
Apple answers, so other `tier: macos` workflows queue behind it.

### Older signing secrets (GitHub Actions)

Before the Developer ID, releases were signed with self-made internal certificates (not notarized).
Those GitHub Actions secrets cannot be read back. Each one has to be re-supplied by whoever holds it:

| Repo | GitHub secret | What | Re-supply from |
|---|---|---|---|
| Exowatt-Labs/forca | `MACOS_SIGNING_CERT_P12`, `MACOS_SIGNING_CERT_PASSWORD` | internal code-signing identity | Felipe |
| Exowatt-Labs/forca, Exowatt-Labs/phi | `FORCA_FEED_UPLOAD_TOKEN` | forca-updates feed upload | Felipe (or mint a new one) |
| Exowatt-ExoDyne/omega-star | `OMEGA_SIGNING_P12_BASE64`, `OMEGA_SIGNING_P12_PASSWORD` | Omega Star signing cert | the password manager (`client/packaging/macos/README.md`) |
| Exowatt-ExoDyne/omega-star | `TAURI_SIGNING_PRIVATE_KEY`, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | updater signature key | Felipe / the password manager |
| Exowatt-ExoDyne/omega-star | `NPM_PUBLISH_TOKEN` | Verdaccio publish | devbox `~/.config/exowatt/verdaccio-ci-publish-omegastar/` |
| copper-browser/Copper | `COPPER_SIGNING_P12_BASE64`, `COPPER_SIGNING_P12_PASSWORD` | Copper signing cert | Felipe |

Moving an app from its internal certificate to the Developer ID changes its designated requirement,
so users grant macOS permissions and keychain access again once. Check the app's updater pin first
(`exo-macsign dr 62D5L6T44Y <bundle-id>`).

## Operations

### Bring up a macOS agent

The host must be **company-owned**, dedicated to CI, and Apple silicon. Never a personal machine.

Done for `rr-macos-1` (2026-12-02) except the last item. Either kind:

- [x] **Office Mac**: on the office network or Tailscale (`rr-macos-1`: Mac mini EXOMAC-E-FA, office LAN).
- [ ] **AWS EC2 Mac** (not used): a dedicated host (`mac2.metal` or `mac-m4.metal`). The minimum allocation is
      24 h, billed whether it runs or not. Use the macOS 26 or 27 AMI and grow the root volume
      (EBS) so it has room for Xcode and builds. Join it to Tailscale for the gRPC path.

Then, on the host:

- [x] An admin account with **passwordless sudo** for `install.sh` (SSH as that admin).
- [x] **Xcode** in `/Applications/Xcode.app`, license accepted and first launch done
      (`sudo xcodebuild -license accept && sudo xcodebuild -runFirstLaunch`; `xcodes` or the App Store; on EC2 install it after boot).
- [x] **Homebrew** in `/opt/homebrew` with `gh`, `git`, `git-lfs` and `jq`, installed by the admin.
- [x] A **private path to `192.0.2.17:9000`** (CT 152 gRPC). The connection has no TLS, so the
      path must never cross the public internet: office LAN, or Tailscale with the subnet route
      to `192.0.2.17`.
- [x] Free disk for the workflows it runs (preflight wants ≥ 50 GiB; size `MAX_WORKFLOWS` to it).
- [x] Run `install.sh` (below). It also installs Rosetta (`ROSETTA=0` skips it; Forca's x64 boot
      check needs it), `rcodesign` and `exo-macsign`. Then run `install.sh preflight` until it
      reports `ready`.
- [x] Woodpecker → Admin → Agents shows the agent online.
- [x] Set a long repo timeout on each release repo ([Timeouts](#timeouts); p3code, forca and
      Copper are at 720 min), then restore those repos' release triggers: P3 Code's push rule is
      back since 2026-12-02 (p3code#376; first release from `rr-macos-1`: `v0.1.10-exowatt.2249`,
      pipeline 369/433). Forca (`RELEASE=1` or a tag) and Copper (a tag, or `RELEASE=1`) never had a
      push rule; their dry runs are green on `rr-macos-1` (forca 292/56, Copper 370/14 and, notarized, 370/15).

### Install

The agent is installed by [`infra/macos-agent/install.sh`](https://github.com/exowatt-oss/cicd/blob/main/infra/macos-agent/install.sh)
(idempotent: re-run it to change capacity or upgrade Woodpecker, rcodesign or exo-macsign; it refuses
to restart a busy agent unless `FORCE=1`). Copy the whole directory: it installs the vendored
`exo-macsign` (sha256-pinned) and the `hdiutil` wrapper next to it. `AGENT_NAME` is required;
`RR_SERVER` overrides the server address:

```bash
scp -r infra/macos-agent <admin>@<mac-host>:/tmp/rr-macos-agent
ssh <admin>@<mac-host> 'AGENT_NAME=<agent-name> RR_SECRET=- bash /tmp/rr-macos-agent/install.sh' < ~/.config/exowatt/ci/woodpecker-agent-secret  # first time
ssh <admin>@<mac-host> 'AGENT_NAME=<agent-name> MAX_WORKFLOWS=2 bash /tmp/rr-macos-agent/install.sh'                                              # later
ssh <admin>@<mac-host> 'bash /tmp/rr-macos-agent/install.sh preflight'   # read-only check, no sudo
```

`preflight` prints one line each for Xcode (version, license), rcodesign, exo-macsign, the `hdiutil`
wrapper (installed and first on the agent's `PATH`), Rosetta, free disk, the Homebrew tools and the
gRPC path, and exits 1 if any is missing. `install.sh` runs it at the end too. To bump exo-macsign, copy the new file over `infra/macos-agent/exo-macsign` unchanged and
update `EXO_MACSIGN_COMMIT`/`EXO_MACSIGN_SHA256` in `install.sh`.

| | |
|---|---|
| Host | office Mac mini EXOMAC-E-FA (M5 Pro, 18 cores, 64 GB, 2 TB), `192.0.2.30` on the office LAN (Wi-Fi; DHCP reservation on the Miami Palo for its Wi-Fi hardware MAC since 2026-12-08), macOS 27; admin `ciagent` (`ssh ciagent@192.0.2.30`); agent `rr-macos-1`, Woodpecker id 70. Path to CT 152: the office LAN, no Tailscale |
| Power | FileVault is on (MDM-enforced). After a power cut the Mac waits at the unlock screen: an admin unlocks it over SSH (`ssh ciagent@192.0.2.30`, the ciagent password), then the boot continues and the agent starts. Planned reboots: `sudo fdesetup authrestart` |
| Server | `192.0.2.17:9000` (CT 152 gRPC); agent name from `AGENT_NAME`; label `!tier=macos` (required label: only workflows with `tier: macos`) plus Woodpecker's own `platform=darwin/arm64` |
| Service | LaunchDaemon `com.exowatt.roadrunner-agent` (`/Library/LaunchDaemons/`), `UserName roadrunner`, `KeepAlive`, `RunAtLoad`: up at boot without a login, restarted if it dies |
| Files | binaries root-owned in `/opt/roadrunner` (agent 3.20.1, plugin-git 2.10.1, Node, pnpm/yarn shims, rcodesign 0.29.0, exo-macsign, the `hdiutil` wrapper, `rr-agent` start wrapper); state in `/Users/roadrunner` (0700: `agent-secret` 0600, `agent.conf`, `work/`, `logs/agent.log`, `.cargo`, `.cache/corepack`) |
| Logs | `sudo tail -f /Users/roadrunner/logs/agent.log` (newsyslog: 10 MB × 5) |
| Status | `sudo launchctl print system/com.exowatt.roadrunner-agent \| grep -E 'state\|pid'`; Woodpecker → Admin → Agents |
| Restart | `sudo launchctl kickstart -k system/com.exowatt.roadrunner-agent` (kills a running workflow; the start wrapper clears leftover workspaces) |
| Pause | Woodpecker agent `no_schedule` (UI or `PATCH /api/agents/<id>`), or `sudo launchctl bootout system/com.exowatt.roadrunner-agent` |
| Remove | bootout, delete the plist and `/etc/newsyslog.d/com.exowatt.roadrunner-agent.conf`, `/opt/roadrunner`, `/Users/roadrunner`, `sudo dscl . -delete /Users/roadrunner` and `/Groups/roadrunner`, then the agent in Woodpecker |
| Disk | workspaces go when a workflow ends; caches: `sudo du -sh /Users/roadrunner` |
| Health | the cicd watcher's "Roadrunner is up" probe ignores required-label agents (`backend/src/app/watcher/lanes.py`), so the Mac never masks a Linux outage |
