#!/usr/bin/env bash
# Regression checks for installer/update safety contracts.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT"

fail() { echo "FAIL: $1" >&2; exit 1; }
pass() { echo "PASS: $1"; }

bash -n server-manager.sh || fail "server-manager.sh syntax"
grep -Fq 'Git не найден' server-manager.sh || fail "bootstrap Git fallback missing"
grep -Fq 'apt-get install -y -q git' server-manager.sh || fail "bootstrap Git installation missing"
pass "Bootstrap installs Git on minimal Debian/Ubuntu when absent"
bash -n lib/panel/management.sh || fail "management.sh syntax"
bash -n lib/panel/install.sh || fail "install.sh syntax"
pass "Bash syntax"

# The updater must use the bootstrap repository/ref, not the former upstream.
grep -Fq 'REPO_OWNER:-brusvv' lib/panel/management.sh || fail "updater owner fallback"
grep -Fq 'REPO_NAME:-server-manager-1' lib/panel/management.sh || fail "updater repository fallback"
grep -Fq 'REPO_BRANCH:-beta-1' lib/panel/management.sh || fail "updater branch fallback"
if grep -Eq 'stump3/server-manager|origin/main|reset --hard' lib/panel/management.sh; then
    fail "legacy updater source or destructive reset remains"
fi
grep -Fq 'git merge --ff-only --quiet FETCH_HEAD' lib/panel/management.sh || fail "fast-forward-only update"
grep -Fq 'git status --porcelain' lib/panel/management.sh || fail "dirty worktree guard"
grep -Fq 'branch --show-current' lib/panel/management.sh || fail "branch guard"
grep -Fq 'remote get-url origin' lib/panel/management.sh || fail "origin guard"
pass "Updater is pinned to bootstrap repo/ref and refuses destructive/non-FF updates"

# Firewall and Docker prerequisites must be verified before enabling UFW.
grep -Eq 'cron ufw' lib/panel/install.sh || fail "ufw missing from prerequisites"
grep -Fq 'dpkg -s "$p"' lib/panel/install.sh || fail "exact installed-package detection missing"
grep -Fq 'docker compose version' lib/panel/install.sh || fail "Compose V2 verification missing"
grep -Fq 'sshd -T' lib/panel/install.sh || fail "effective SSH port detection missing"
grep -Fq '${SSH_CONNECTION##* }' lib/panel/install.sh || fail "SSH_CONNECTION fallback missing"
grep -Fq 'ufw allow "$ssh_port/tcp"' lib/panel/install.sh || fail "actual SSH port not allowed"
grep -Fq 'ufw --force enable' lib/panel/install.sh || fail "UFW enable missing"
pass "UFW, effective SSH port and Docker Compose V2 prerequisites are guarded"

# Secret-bearing generated files must be private from their creation.
grep -Fq 'chmod 600 /opt/remnawave/.env' lib/panel/install.sh || fail ".env permissions"
grep -Fq 'chmod 600 /opt/remnawave/docker-compose.yml' lib/panel/install.sh || fail "compose permissions"
pass "Generated secret files are mode 0600"

echo "All installer/update safety checks passed."
