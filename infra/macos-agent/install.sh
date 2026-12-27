#!/bin/bash
# Roadrunner macOS agent: a Woodpecker agent (local backend, no Docker) on a dedicated,
# company-owned Apple silicon Mac (Exowatt office Mac or AWS EC2 Mac). Never a personal machine.
# Docs: docs/macos.md ("macOS builds and releases on Roadrunner").
#
# Run ON the Mac from an admin account with passwordless sudo; idempotent. AGENT_NAME is required;
# RR_SERVER overrides the Woodpecker gRPC address. Copy the whole directory: exo-macsign and hdiutil next
# to this script are installed too. The agent secret comes on stdin (needed the first time; never written
# anywhere but the agent user's home):
#   scp -r infra/macos-agent <admin>@<mac-host>:/tmp/rr-macos-agent
#   ssh <admin>@<mac-host> 'AGENT_NAME=<agent-name> RR_SECRET=- bash /tmp/rr-macos-agent/install.sh' < ~/.config/exowatt/ci/woodpecker-agent-secret
# (later runs: `ssh <admin>@<mac-host> 'AGENT_NAME=<agent-name> bash /tmp/rr-macos-agent/install.sh'`; MAX_WORKFLOWS=2, FORCE=1 when busy)
# Read-only host check (no sudo, no AGENT_NAME; exit 1 if something is missing):
#   ssh <admin>@<mac-host> 'bash /tmp/rr-macos-agent/install.sh preflight'
#
# Signing: rcodesign (pinned apple-codesign) and exo-macsign (Exowatt-Labs/exo-macsign, vendored
# here byte-for-byte, sha256 pinned below) go to /opt/roadrunner/bin, on every step's PATH. They
# sign with the Developer ID .p12 from the exo_macsign_* repo secrets; no keychain is ever used.
# Rosetta is installed (ROSETTA=0 skips it) for x64 boot checks (Forca).
# Disk images: ./hdiutil goes to /opt/roadrunner/bin, ahead of /usr/bin/hdiutil on every step's PATH. The
# host's endpoint security (Cortex XDR) holds files on freshly mounted images, so it retries busy
# detaches and builds `create -srcfolder` images itself (docs/macos.md, the `hdiutil` row).
# Timeouts: notarization can take hours. The pipeline timeout is the Woodpecker REPO setting
# (minutes; default 45, non-admins capped at 120): release repos need a long one, set by a
# Woodpecker admin, e.g. PATCH /api/repos/<id> {"timeout": 720} (docs/macos.md). A notarizing
# workflow holds this Mac's slot (MAX_WORKFLOWS) for as long as Apple takes.
#
# Steps run as the dedicated standard user `roadrunner` (own primary group, not staff, not admin,
# no sudo, no password, hidden, not in sshd AllowUsers, no gh/aws/ssh credentials), so a pipeline
# can read neither the admins' homes nor their keychains. The agent, plugin-git, Node 24, the
# pnpm/yarn shims, rcodesign, exo-macsign and hdiutil are root-owned in /opt/roadrunner (read-only to pipelines); Rust and the
# corepack cache live in the agent user's home. Other accounts and the host's Homebrew are never
# modified: Node is the official tarball (`brew install node@24` upgrades shared formulae).
set -euo pipefail

WP_VERSION=3.20.1   # = the server (CT 152) and the Linux agents since 2026-11-23
WP_SHA256=cf8b0cc0623af6a307a5d1c3140512a0542ae16c50f69fe7e0d6c186ac6c6e95         # woodpecker-agent_darwin_arm64.tar.gz (release checksums.txt)
PLUGIN_GIT_VERSION=2.10.1
PLUGIN_GIT_SHA256=04cd1a2f9b53a4f6706a881a3d42bfdc5c16562962887e46b9922834e38524b7  # darwin-arm64_plugin-git
NODE_VERSION=24.22.2
NODE_SHA256=aa9549349e47dffaa42dcf95d6e06ade8c4bdafc980979883b88767670df385a        # node-v24.22.2-darwin-arm64.tar.gz
RUSTUP_VERSION=1.29.3
RUSTUP_SHA256=63752a1919a3a4793173ec70f8f212621a7ce38ba6a246095984482f4de20f9f      # aarch64-apple-darwin/rustup-init
RUST_TARGETS=${RUST_TARGETS:-x86_64-apple-darwin}   # + the host's aarch64-apple-darwin
RCODESIGN_VERSION=0.29.0   # = exo-macsign's own pin (install-rcodesign)
RCODESIGN_SHA256=d98372d5524226ccf9dc0eda03d4e4f5826182dabb2fc3f2bd303ed9113a748d   # apple-codesign-0.29.0-macos-universal.tar.gz
EXO_MACSIGN_COMMIT=a663466   # Exowatt-Labs/exo-macsign (private): ./exo-macsign is that commit's file, unchanged
EXO_MACSIGN_SHA256=b3201e59df6ff261e9c81aab639426b049f0ee80236edb3359c30923848e5ddd
MIN_FREE_GB=${MIN_FREE_GB:-50}   # preflight: Electron/Xcode release builds (arm64 + x64) are large

SERVER=${RR_SERVER:-192.0.2.17:9000}   # CT 152 gRPC; plaintext, so only over a private network path
MAX_WORKFLOWS=${MAX_WORKFLOWS:-1}   # one build at a time unless the disk has room for more
AGENT_NAME=${AGENT_NAME:-}
LABEL=com.exowatt.roadrunner-agent
U=roadrunner
UID_GID=451                         # < 500: hidden from the login window
H=/Users/$U
OPT=/opt/roadrunner
SECRET=$H/agent-secret
PLIST=/Library/LaunchDaemons/$LABEL.plist
SRC_DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" && pwd)
XCODE_DEV=/Applications/Xcode.app/Contents/Developer
# Steps get SDKROOT = this Xcode's macOS SDK: without it xcrun takes the newest SDK on the host, which
# is the Command Line Tools' when they are newer than Xcode (Homebrew installs the latest CLT), and
# Xcode's xcodebuild cannot read that one (`xcrun --show-sdk-version` fails).
XCODE_SDK=$XCODE_DEV/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk
STEP_PATH=$OPT/bin:$OPT/tools/node24/bin:$H/.cargo/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin

sha256() { shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1; }

# ---- preflight: report what a signing release needs (read-only, no sudo) ---------------------
preflight() {
  local bad=0 v s free miss=""
  row() { printf '  %-12s %-4s %s\n' "$1" "$2" "$3"; [ "$2" = OK ] || bad=$((bad + 1)); }
  echo "preflight $(hostname -s): macOS $(sw_vers -productVersion) $(uname -m)"
  if v=$(DEVELOPER_DIR=$XCODE_DEV /usr/bin/xcodebuild -version 2>/dev/null | paste -sd' ' -); then
    if ! DEVELOPER_DIR=$XCODE_DEV /usr/bin/xcodebuild -license check >/dev/null 2>&1; then
      row xcode FAIL "$v, license not accepted: sudo xcodebuild -license accept"
    elif s=$(DEVELOPER_DIR=$XCODE_DEV SDKROOT=$XCODE_SDK /usr/bin/xcrun --show-sdk-version 2>/dev/null); then
      row xcode OK "$v, macOS SDK $s"
    else row xcode FAIL "$v, no macOS SDK at $XCODE_SDK"; fi
  else row xcode FAIL "no $XCODE_DEV (install Xcode from the App Store or xcodes)"; fi
  if v=$("$OPT/bin/rcodesign" --version 2>/dev/null); then row rcodesign OK "$v ($OPT/bin/rcodesign)"
  else row rcodesign FAIL "missing: run install.sh"; fi
  if [ "$(sha256 "$OPT/bin/exo-macsign")" = "$EXO_MACSIGN_SHA256" ]; then
    row exo-macsign OK "$("$OPT/bin/exo-macsign" --version 2>/dev/null | head -1) @ $EXO_MACSIGN_COMMIT"
  else row exo-macsign FAIL "missing or not @ $EXO_MACSIGN_COMMIT: run install.sh"; fi
  s=$(plutil -extract EnvironmentVariables.PATH raw -o - "$PLIST" 2>/dev/null) || s=$STEP_PATH
  v=$(PATH=$s; command -v hdiutil)
  if [ "$v" != "$OPT/bin/hdiutil" ]; then row hdiutil FAIL "the agent's PATH finds ${v:-no hdiutil}, not $OPT/bin/hdiutil: run install.sh"
  elif [ -f "$SRC_DIR/hdiutil" ] && ! cmp -s "$SRC_DIR/hdiutil" "$OPT/bin/hdiutil"; then row hdiutil FAIL "$OPT/bin/hdiutil is not $SRC_DIR/hdiutil: run install.sh"
  else row hdiutil OK "$OPT/bin/hdiutil first on the agent's PATH (busy detach retried)"; fi
  if arch -x86_64 /usr/bin/true 2>/dev/null; then row rosetta OK "arch -x86_64 works"
  else row rosetta FAIL "missing: sudo softwareupdate --install-rosetta --agree-to-license"; fi
  free=$(df -g /Users | awk 'NR==2{print $4}')
  if [ "${free:-0}" -ge "$MIN_FREE_GB" ]; then row disk OK "${free} GiB free on /Users"
  else row disk FAIL "${free:-?} GiB free on /Users (< $MIN_FREE_GB)"; fi
  for v in gh git git-lfs jq; do [ -x "/opt/homebrew/bin/$v" ] || miss="$miss $v"; done
  if [ -z "$miss" ]; then row homebrew OK "gh git git-lfs jq"
  else row homebrew FAIL "missing in /opt/homebrew/bin:$miss (admin: brew install$miss)"; fi
  if nc -z -G 5 "${SERVER%:*}" "${SERVER##*:}" 2>/dev/null; then row server OK "$SERVER reachable"
  else row server FAIL "$SERVER not reachable (needs a private path: office LAN or Tailscale)"; fi
  if [ "$bad" = 0 ]; then echo "preflight: ready"; else echo "preflight: $bad problem(s)"; return 1; fi
}

[ "$(uname -sm)" = "Darwin arm64" ] || { echo "macOS arm64 only" >&2; exit 1; }
if [ "${1:-}" = preflight ]; then preflight; exit; fi
[ -n "$AGENT_NAME" ] || { echo "set AGENT_NAME (the Woodpecker agent name for this Mac)" >&2; exit 1; }
sudo -n true || { echo "needs passwordless sudo" >&2; exit 1; }
cd /tmp

# ---- the agent user ------------------------------------------------------------------------
if ! dscl . -read "/Groups/$U" >/dev/null 2>&1; then
  sudo dscl . -create "/Groups/$U"
  sudo dscl . -create "/Groups/$U" PrimaryGroupID "$UID_GID"
  sudo dscl . -create "/Groups/$U" RealName "Roadrunner CI"
  sudo dscl . -create "/Groups/$U" Password '*'
fi
if ! id "$U" >/dev/null 2>&1; then
  sudo dscl . -create "/Users/$U"
  sudo dscl . -create "/Users/$U" UniqueID "$UID_GID"
  sudo dscl . -create "/Users/$U" PrimaryGroupID "$UID_GID"
  sudo dscl . -create "/Users/$U" RealName "Roadrunner CI"
  sudo dscl . -create "/Users/$U" NFSHomeDirectory "$H"
  sudo dscl . -create "/Users/$U" UserShell /usr/bin/false
  sudo dscl . -create "/Users/$U" Password '*'
  sudo dscl . -create "/Users/$U" IsHidden 1
fi
id -Gn "$U" | tr ' ' '\n' | grep -qx -E 'admin|staff|wheel' && { echo "$U must not be in admin/staff/wheel" >&2; exit 1; }
sudo install -d -o "$U" -g "$U" -m 0700 "$H"
sudo -u "$U" mkdir -p "$H/work" "$H/logs" "$H/.cache/corepack"

if [ "${RR_SECRET:-}" = - ]; then   # secret on stdin -> the agent user's home, 0600
  sudo sh -c 'umask 077; cat > "$1.new"; [ -s "$1.new" ] || { rm -f "$1.new"; exit 0; }; chown "$2:$2" "$1.new"; mv "$1.new" "$1"' _ "$SECRET" "$U"
fi
sudo test -s "$SECRET" || { echo "missing $SECRET: pipe the agent secret on stdin" >&2; exit 1; }

# ---- root-owned binaries -------------------------------------------------------------------
sudo install -d -o root -g wheel -m 0755 "$OPT" "$OPT/bin" "$OPT/tools" "$OPT/dl"
fetch() { # url sha256 dest
  [ -f "$3" ] && [ "$(shasum -a 256 "$3" | cut -d' ' -f1)" = "$2" ] && return 0
  sudo curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 -o "$3.part" "$1"
  [ "$(shasum -a 256 "$3.part" | cut -d' ' -f1)" = "$2" ] || { echo "sha256 mismatch: $1" >&2; sudo rm -f "$3.part"; exit 1; }
  sudo mv "$3.part" "$3"
}
put() { sudo install -o root -g wheel -m 0755 "$1" "$2.new" && sudo mv "$2.new" "$2"; } # never overwrite a running binary in place

# hdiutil: retries busy detaches, builds `create -srcfolder` images itself (Cortex XDR; see the top)
[ -f "$SRC_DIR/hdiutil" ] || { echo "hdiutil: $SRC_DIR/hdiutil missing (copy all of infra/macos-agent)" >&2; exit 1; }
cmp -s "$SRC_DIR/hdiutil" "$OPT/bin/hdiutil" || put "$SRC_DIR/hdiutil" "$OPT/bin/hdiutil"

fetch "https://github.com/woodpecker-ci/woodpecker/releases/download/v$WP_VERSION/woodpecker-agent_darwin_arm64.tar.gz" \
  "$WP_SHA256" "$OPT/dl/woodpecker-agent-$WP_VERSION.tar.gz"
if [ "$("$OPT/bin/woodpecker-agent" --version 2>/dev/null | awk '{print $3}')" != "$WP_VERSION" ]; then
  t=$(mktemp -d); tar -xzf "$OPT/dl/woodpecker-agent-$WP_VERSION.tar.gz" -C "$t" woodpecker-agent
  put "$t/woodpecker-agent" "$OPT/bin/woodpecker-agent"; rm -rf "$t"
fi
fetch "https://github.com/woodpecker-ci/plugin-git/releases/download/$PLUGIN_GIT_VERSION/darwin-arm64_plugin-git" \
  "$PLUGIN_GIT_SHA256" "$OPT/dl/plugin-git-$PLUGIN_GIT_VERSION"
put "$OPT/dl/plugin-git-$PLUGIN_GIT_VERSION" "$OPT/bin/plugin-git"

NODE_DIR=$OPT/tools/node-v$NODE_VERSION-darwin-arm64
if [ ! -x "$NODE_DIR/bin/node" ]; then
  fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-darwin-arm64.tar.gz" "$NODE_SHA256" "$OPT/dl/node-$NODE_VERSION.tar.gz"
  sudo tar -xzf "$OPT/dl/node-$NODE_VERSION.tar.gz" -C "$OPT/tools" && sudo chown -R root:wheel "$NODE_DIR"
fi
sudo ln -sfn "$NODE_DIR" "$OPT/tools/node24"
# pnpm/yarn via corepack: each repo gets the version its package.json `packageManager` pins
# (corepack is `#!/usr/bin/env node` and sudo's secure_path has no node: put ours first)
sudo env PATH="$OPT/tools/node24/bin:/usr/bin:/bin" "$OPT/tools/node24/bin/corepack" enable --install-directory "$OPT/bin" pnpm yarn

# ---- signing: rcodesign + exo-macsign (Developer ID from a .p12 file; never a keychain) ------
RCS_DIR=$OPT/tools/apple-codesign-$RCODESIGN_VERSION-macos-universal
if [ "$("$RCS_DIR/rcodesign" --version 2>/dev/null)" != "apple-codesign $RCODESIGN_VERSION" ]; then
  fetch "https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign%2F$RCODESIGN_VERSION/apple-codesign-$RCODESIGN_VERSION-macos-universal.tar.gz" \
    "$RCODESIGN_SHA256" "$OPT/dl/apple-codesign-$RCODESIGN_VERSION.tar.gz"
  sudo rm -rf "$RCS_DIR"
  sudo tar -xzf "$OPT/dl/apple-codesign-$RCODESIGN_VERSION.tar.gz" -C "$OPT/tools" && sudo chown -R root:wheel "$RCS_DIR"
  sudo chmod -R u+rwX,go+rX,go-w "$RCS_DIR"   # the tarball ships rcodesign 0770 and the dir 0775
fi
sudo ln -sfn "$RCS_DIR/rcodesign" "$OPT/bin/rcodesign"

EXO_MACSIGN_DIR=$OPT/tools/exo-macsign-$EXO_MACSIGN_COMMIT
if [ "$(sha256 "$EXO_MACSIGN_DIR/exo-macsign")" != "$EXO_MACSIGN_SHA256" ]; then
  src=${EXO_MACSIGN_SRC:-$SRC_DIR/exo-macsign}
  [ "$(sha256 "$src")" = "$EXO_MACSIGN_SHA256" ] ||
    { echo "exo-macsign: $src missing or not sha256 $EXO_MACSIGN_SHA256 (copy all of infra/macos-agent)" >&2; exit 1; }
  sudo install -d -o root -g wheel -m 0755 "$EXO_MACSIGN_DIR"
  put "$src" "$EXO_MACSIGN_DIR/exo-macsign"
fi
sudo ln -sfn "$EXO_MACSIGN_DIR/exo-macsign" "$OPT/bin/exo-macsign"

# Rosetta 2: x86_64 boot checks of universal/x64 builds (Forca). System-wide, once.
if [ "${ROSETTA:-1}" = 1 ] && ! arch -x86_64 /usr/bin/true 2>/dev/null; then
  sudo softwareupdate --install-rosetta --agree-to-license
fi

sudo tee "$OPT/bin/rr-agent" >/dev/null <<'EOF'
#!/bin/bash
# launchd entry point (com.exowatt.roadrunner-agent): an agent (re)start has no running workflow,
# so leftover workspaces go; then run the agent.
find "$WOODPECKER_BACKEND_LOCAL_TEMP_DIR" -mindepth 1 -maxdepth 1 -name 'woodpecker-local-*' -exec rm -rf {} + 2>/dev/null
echo "$(date -u +%FT%TZ) rr-agent start as $(id -un) ($(df -h "$WOODPECKER_BACKEND_LOCAL_TEMP_DIR" | awk 'NR==2{print $4}') free)"
exec /opt/roadrunner/bin/woodpecker-agent
EOF
sudo chmod 0755 "$OPT/bin/rr-agent"

# ---- Rust (the agent user's own rustup: pipelines may add targets / pinned toolchains) -------
if ! sudo -u "$U" test -x "$H/.cargo/bin/cargo"; then
  fetch "https://static.rust-lang.org/rustup/archive/$RUSTUP_VERSION/aarch64-apple-darwin/rustup-init" "$RUSTUP_SHA256" "$OPT/dl/rustup-init-$RUSTUP_VERSION"
  sudo chmod 0755 "$OPT/dl/rustup-init-$RUSTUP_VERSION"
  sudo -u "$U" env HOME="$H" RUSTUP_HOME="$H/.rustup" CARGO_HOME="$H/.cargo" \
    "$OPT/dl/rustup-init-$RUSTUP_VERSION" -y --no-modify-path --profile minimal --default-toolchain stable
fi
for t in $RUST_TARGETS; do sudo -u "$U" env HOME="$H" RUSTUP_HOME="$H/.rustup" CARGO_HOME="$H/.cargo" "$H/.cargo/bin/rustup" target add "$t" >/dev/null; done
sudo rm -f "$OPT"/dl/*.part

# ---- LaunchDaemon --------------------------------------------------------------------------
env_kv() { printf '    <key>%s</key><string>%s</string>\n' "$1" "$2"; }
tmp=$(mktemp)
{
cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <!-- Roadrunner macOS agent (cicd infra/macos-agent/install.sh). Woodpecker $WP_VERSION, local backend:
       steps run on this Mac as the standard user $U with this environment (HOME is a fresh
       per-workflow dir). Takes only workflows labelled tier: macos (required label). No secrets here. -->
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$OPT/bin/rr-agent</string></array>
  <key>UserName</key><string>$U</string>
  <key>GroupName</key><string>$U</string>
  <key>InitGroups</key><true/>
  <key>WorkingDirectory</key><string>$H</string>
  <key>EnvironmentVariables</key><dict>
EOF
env_kv WOODPECKER_SERVER "$SERVER"
env_kv WOODPECKER_GRPC_SECURE false
env_kv WOODPECKER_AGENT_SECRET_FILE "$SECRET"
env_kv WOODPECKER_BACKEND local
env_kv WOODPECKER_BACKEND_LOCAL_TEMP_DIR "$H/work"
env_kv WOODPECKER_MAX_WORKFLOWS "$MAX_WORKFLOWS"
env_kv WOODPECKER_HOSTNAME "$AGENT_NAME"
env_kv WOODPECKER_AGENT_LABELS '!tier=macos'
env_kv WOODPECKER_AGENT_CONFIG_FILE "$H/agent.conf"
env_kv WOODPECKER_HEALTHCHECK_ADDR 127.0.0.1:9031
env_kv WOODPECKER_CONNECT_RETRY_COUNT 1000000
env_kv WOODPECKER_CONNECT_RETRY_DELAY 5s
env_kv WOODPECKER_LOG_LEVEL info
env_kv PATH "$STEP_PATH"
env_kv HOME "$H"
env_kv USER "$U"
env_kv LOGNAME "$U"
env_kv SHELL /bin/bash
env_kv LANG en_US.UTF-8
env_kv DEVELOPER_DIR "$XCODE_DEV"
env_kv SDKROOT "$XCODE_SDK"
env_kv EXO_MACSIGN_RCODESIGN "$OPT/bin/rcodesign"
env_kv RUSTUP_HOME "$H/.rustup"
env_kv CARGO_HOME "$H/.cargo"
env_kv COREPACK_HOME "$H/.cache/corepack"
env_kv COREPACK_ENABLE_DOWNLOAD_PROMPT 0
env_kv HOMEBREW_NO_AUTO_UPDATE 1
env_kv DO_NOT_TRACK 1
cat <<EOF
  </dict>
  <key>Umask</key><integer>18</integer>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ExitTimeOut</key><integer>180</integer>
  <key>ProcessType</key><string>Standard</string>
  <key>SoftResourceLimits</key><dict><key>NumberOfFiles</key><integer>65536</integer><key>NumberOfProcesses</key><integer>4000</integer></dict>
  <key>StandardOutPath</key><string>$H/logs/agent.log</string>
  <key>StandardErrorPath</key><string>$H/logs/agent.log</string>
</dict></plist>
EOF
} > "$tmp"
plutil -lint "$tmp" >/dev/null

# Log rotation (newsyslog, hourly check): 10 MB x 5, compressed.
echo "$H/logs/agent.log $U:$U 644 5 10240 * JN" | sudo tee /etc/newsyslog.d/$LABEL.conf >/dev/null

if ! sudo cmp -s "$tmp" "$PLIST"; then
  # A restart kills a running workflow: only replace a busy agent with FORCE=1.
  if sudo launchctl print "system/$LABEL" >/dev/null 2>&1; then
    if [ "${FORCE:-0}" != 1 ] && pgrep -f "$H/work/woodpecker-local-" >/dev/null; then
      echo "agent busy: new plist not loaded (re-run when idle, or FORCE=1)" >&2; rm -f "$tmp"; exit 3
    fi
    sudo launchctl bootout "system/$LABEL" || true
  fi
  sudo install -o root -g wheel -m 0644 "$tmp" "$PLIST"
  sudo launchctl bootstrap system "$PLIST"
elif ! sudo launchctl print "system/$LABEL" >/dev/null 2>&1; then
  sudo launchctl bootstrap system "$PLIST"
fi
rm -f "$tmp"
sleep 5
sudo launchctl print "system/$LABEL" | grep -E '^\s+(state|pid) =' | head -2
ps -o user=,pid=,command= -p "$(pgrep -f "$OPT/bin/woodpecker-agent" | head -1)"
sudo tail -n 3 "$H/logs/agent.log"
preflight || echo "fix the problems above before the first signing release" >&2
