#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"

fail() { printf 'FAIL: %s\n' "$1" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$1"; }

for file in \
    "$ROOT/server-manager.sh" \
    "$ROOT/lib/migrate.sh" \
    "$ROOT/lib/users_backup.sh" \
    "$ROOT/lib/remnawave-users.sh"; do
    bash -n "$file" || fail "bash syntax: ${file#$ROOT/}"
done
pass "bash syntax for bootstrap and user-transfer modules"

# Source in the same dependency order used by server-manager.sh.
# Function bodies are defined but no network or database operation is run.
source "$ROOT/lib/users_backup.sh"
source "$ROOT/lib/remnawave-users.sh"
source "$ROOT/lib/migrate.sh"

for fn in \
    users_backup_restore_menu \
    remnawave_users_migrate \
    remnawave_users_related_audit \
    remnawave_users_menu \
    migrate_menu; do
    declare -F "$fn" >/dev/null || fail "function not loaded: $fn"
done
pass "all three workflows and their menu entry points are loadable"

grep -Fq '_load_module users_backup' "$ROOT/server-manager.sh" || fail "users_backup loader missing"
grep -Fq '_load_module remnawave-users' "$ROOT/server-manager.sh" || fail "remnawave-users loader missing"
grep -Fq '_load_module cli/router' "$ROOT/server-manager.sh" || fail "CLI router loader missing"

line_backup="$(grep -nF '_load_module users_backup' "$ROOT/server-manager.sh" | cut -d: -f1)"
line_migration="$(grep -nF '_load_module remnawave-users' "$ROOT/server-manager.sh" | cut -d: -f1)"
line_cli="$(grep -nF '_load_module cli/router' "$ROOT/server-manager.sh" | cut -d: -f1)"
[[ "$line_backup" -lt "$line_migration" && "$line_migration" -lt "$line_cli" ]] || fail "module load order is incorrect"
pass "user modules load before CLI dispatch"

grep -Fq 'remnawave_users_menu || true' "$ROOT/lib/migrate.sh" || fail "migration menu does not open user submenu"
grep -Fq 'users_backup_restore_menu || true' "$ROOT/lib/remnawave-users.sh" || fail "backup workflow is not reachable from user submenu"
grep -Fq 'REPO_BRANCH="beta-1"' "$ROOT/server-manager.sh" || fail "bootstrap is not pinned to beta-1"
pass "menu wiring and beta-1 bootstrap reference"

printf '\nAll Remnawave user-transfer smoke checks passed.\n'
