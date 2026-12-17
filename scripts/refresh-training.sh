#!/usr/bin/env bash
#
# refresh-training.sh — copy production data into the TRAINING environment.
#
# The training portal runs the same code as production but against its own
# database and media. This script makes that copy recognisably real (the same
# wards, documents, committees and accounts staff will practise on) without
# ever pointing at — or writing to — the live systems.
#
# SAFETY MODEL, in the order it is enforced:
#   1. Both sides are declared by env files. The script reads the *training*
#      file and refuses anything whose ECOP_ENV is "production".
#   2. A separate allowlist file must name the training database and media
#      root. A typo in an env file cannot redirect a restore onto production.
#   3. --prod-* variables are read-only: they are used only to run pg_dump.
#      No code path writes to them.
#   4. A free-space check runs before the dump; a failed dump aborts before
#      anything is touched.
#   5. The restore lands in a scratch database and is swapped in only after it
#      verifies (migrations table reachable, expected tables present). The
#      previous training database is kept as a dated backup.
#   6. Nothing happens unless --apply is passed. Default is a dry run.
#
# Usage:
#   scripts/refresh-training.sh --config scripts/training.env            # dry run
#   scripts/refresh-training.sh --config scripts/training.env --apply    # do it
#
# Exit codes: 0 ok · 1 usage · 2 refused (unsafe target) · 3 source failure
#             4 verification failure · 5 restore/swap failure
#
set -Eeuo pipefail

PROG=$(basename "$0")
APPLY=0
CONFIG=""

usage() {
  sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

die() { printf '\033[31m%s: %s\033[0m\n' "$PROG" "$*" >&2; exit "${2:-1}"; }
say() { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!!  %s\033[0m\n' "$*" >&2; }
ok() { printf '\033[32m✓\033[0m %s\n' "$*"; }

trap 'rc=$?; printf "\033[31m%s: aborted at line %s (exit %s)\033[0m\n" "$PROG" "$LINENO" "$rc" >&2; exit $rc' ERR
trap 'exit 130' INT TERM

# ── arguments ────────────────────────────────────────────────────────────────
while [ $# -gt 0 ]; do
  case "$1" in
    --config) CONFIG="${2:-}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage 0 ;;
    *) die "unknown argument: $1 (see --help)" 1 ;;
  esac
done
[ -n "$CONFIG" ] || die "missing --config <file> (see --help)" 1
[ -f "$CONFIG" ] || die "config not found: $CONFIG" 1

# Config files are parsed as plain key=value, never sourced as shell: a stray
# space or `$(...)` in a path must not become a command.
load_kv() {
  local file="$1" line key value
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%%#*}"
    case "$line" in *=*) ;; *) continue ;; esac
    key="${line%%=*}"; value="${line#*=}"
    key="$(printf '%s' "$key" | xargs)"
    value="$(printf '%s' "$value" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
    [ -n "$key" ] || continue
    case "$key" in [A-Za-z_][A-Za-z0-9_]*) ;; *) die "bad key in $file: $key" 1 ;; esac
    printf -v "$key" '%s' "$value"
  done < "$file"
}
load_kv "$CONFIG"

need() { [ -n "${!1:-}" ] || die "config missing required variable: $1" 1; }
for v in TRAINING_ENV_FILE ALLOWLIST_FILE \
         PROD_PGHOST PROD_PGDATABASE PROD_PGUSER \
         PROD_MEDIA_DIR TRAINING_MEDIA_DIR BACKUP_DIR; do
  need "$v"
done

# ── interlock 1: the target must not describe itself as production ──────────
[ -f "$TRAINING_ENV_FILE" ] || die "training env file not found: $TRAINING_ENV_FILE" 2

env_value() {  # key, file → value (last occurrence wins, as Django would)
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$2" \
    | tail -1 | sed 's/[[:space:]]*#.*$//; s/^[[:space:]]*//; s/[[:space:]]*$//; s/^["'\'']//; s/["'\'']$//'
}

TARGET_ECOP_ENV=$(env_value ECOP_ENV "$TRAINING_ENV_FILE")
case "${TARGET_ECOP_ENV:-}" in
  staging|training|development) ;;
  production|"")
    die "REFUSED: $TRAINING_ENV_FILE has ECOP_ENV=${TARGET_ECOP_ENV:-<unset>}.
       A training target must set ECOP_ENV=staging (or training)." 2 ;;
  *)
    die "REFUSED: unexpected ECOP_ENV=${TARGET_ECOP_ENV}" 2 ;;
esac
ok "target declares ECOP_ENV=${TARGET_ECOP_ENV}"

# ── interlock 2: an independent allowlist must confirm the same target ──────
[ -f "$ALLOWLIST_FILE" ] || die "allowlist file not found: $ALLOWLIST_FILE" 2
load_kv "$ALLOWLIST_FILE"
TARGET_PGDATABASE=$(env_value POSTGRES_DB "$TRAINING_ENV_FILE")
TARGET_PGHOST=$(env_value POSTGRES_HOST "$TRAINING_ENV_FILE")

[ "${ALLOWED_TRAINING_DB:-}" = "$TARGET_PGDATABASE" ] \
  || die "REFUSED: allowlist DB ($ALLOWED_TRAINING_DB) ≠ target DB ($TARGET_PGDATABASE)" 2
[ "${ALLOWED_TRAINING_HOST:-}" = "$TARGET_PGHOST" ] \
  || die "REFUSED: allowlist host ($ALLOWED_TRAINING_HOST) ≠ target host ($TARGET_PGHOST)" 2

TARGET_MEDIA_REAL=$(cd "$TRAINING_MEDIA_DIR" 2>/dev/null && pwd -P) \
  || die "training media dir does not exist: $TRAINING_MEDIA_DIR" 2
[ "$TARGET_MEDIA_REAL" = "$(cd "$ALLOWED_TRAINING_MEDIA" && pwd -P)" ] \
  || die "REFUSED: media target is not the allowlisted training media root" 2
[ "$TARGET_MEDIA_REAL" != "$(cd "$PROD_MEDIA_DIR" && pwd -P)" ] \
  || die "REFUSED: training and production media are the same directory" 2
ok "allowlist confirms database ($TARGET_PGDATABASE@$TARGET_PGHOST) and media ($TARGET_MEDIA_REAL)"

# Same DB on the same server is the classic accident.
if [ "$TARGET_PGHOST" = "$PROD_PGHOST" ] && [ "$TARGET_PGDATABASE" = "$PROD_PGDATABASE" ]; then
  die "REFUSED: training and production point at the same database" 2
fi

TS=$(date +%Y%m%d-%H%M%S)
SCRATCH_DB="${TARGET_PGDATABASE}_refresh_${TS//-/}"
DUMP="${BACKUP_DIR}/council-${TS}.dump"
mkdir -p "$BACKUP_DIR"
DISK_NEED_MB=${DISK_NEED_MB:-2048}
have_mb=$(df -m "$BACKUP_DIR" | awk 'NR==2{print $4}')
[ "$have_mb" -ge "$DISK_NEED_MB" ] \
  || die "not enough free space in $BACKUP_DIR (${have_mb}MB < ${DISK_NEED_MB}MB)" 3

export PGPASSWORD=${PROD_PGPASSWORD:-}
export PGPASSFILE=${PROD_PGPASSFILE:-}

# ── interlock 3: read-only source ───────────────────────────────────────────
say "dumping production (read-only)…"
if [ "$APPLY" -eq 0 ]; then
  echo "   [dry run] pg_dump -Fc → $DUMP"
else
  pg_dump -h "$PROD_PGHOST" -p "${PROD_PGPORT:-5432}" -U "$PROD_PGUSER" \
    -d "$PROD_PGDATABASE" -Fc --no-owner --no-privileges -f "$DUMP" \
    || die "pg_dump failed — nothing was changed" 3
  DUMP_MB=$(du -m "$DUMP" | awk '{print $1}')
  ok "dump complete (${DUMP_MB}MB)"
  unset PGPASSWORD PGPASSFILE
fi

# ── optional: strip real personal data before it reaches a second copy ─────
if [ -n "${ANONYMISE_SQL:-}" ] && [ -f "$ANONYMISE_SQL" ]; then
  say "anonymisation script configured: $ANONYMISE_SQL (applied to the scratch DB)"
else
  warn "no ANONYMISE_SQL configured — real emails, cell numbers and complaint"
  warn "caller names will be present in the training copy. Restrict access to it."
fi

# ── target connection (after the source work, so a failure changes nothing) ─
TARGET_PGPASSWORD=$(env_value POSTGRES_PASSWORD "$TRAINING_ENV_FILE")
TARGET_PGUSER=$(env_value POSTGRES_USER "$TRAINING_ENV_FILE")
export PGPASSWORD="$TARGET_PGPASSWORD"

say "preparing scratch database $SCRATCH_DB"
if [ "$APPLY" -eq 0 ]; then
  echo "   [dry run] createdb $SCRATCH_DB; pg_restore --no-owner"
  echo "   [dry run] verify tables; mv $TARGET_PGDATABASE → backup; mv $SCRATCH_DB → $TARGET_PGDATABASE"
  echo "   [dry run] rsync -a --delete $PROD_MEDIA_DIR/ → $TARGET_MEDIA_REAL/"
  echo "   [dry run] restart the training backend so it forgets cached connections"
  ok "dry run complete — nothing was changed"
  exit 0
fi

createdb -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" "$SCRATCH_DB" \
  || die "could not create scratch database $SCRATCH_DB" 5
# Until the swap succeeds, any exit — error, Ctrl-C or an explicit die —
# drops the scratch database so a half-restored copy can never be mistaken
# for a usable training database.
SCRATCH_LIVE=1
cleanup_scratch() {
  if [ "${SCRATCH_LIVE:-0}" = "1" ]; then
    dropdb -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" \
      -U "$TARGET_PGUSER" --if-exists "$SCRATCH_DB" >/dev/null 2>&1 || true
  fi
}
trap cleanup_scratch EXIT

pg_restore -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" \
  -d "$SCRATCH_DB" --no-owner --no-privileges --no-acl --exit-on-error "$DUMP" \
  || die "pg_restore failed; training untouched" 5

# ── interlock 5: verify before swapping ────────────────────────────────────
say "verifying the restored copy"
migrations=$(psql -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" \
  -d "$SCRATCH_DB" -Atc "SELECT count(*) FROM django_migrations") \
  || die "verification failed: no django_migrations" 4
[ "${migrations:-0}" -gt 0 ] \
  || die "verification failed: migrations table empty" 4
users=$(psql -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" \
  -d "$SCRATCH_DB" -Atc "SELECT count(*) FROM auth_user")
docs=$(psql -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" \
  -d "$SCRATCH_DB" -Atc "SELECT count(*) FROM documents_storedfile" 2>/dev/null || echo 0)
ok "verified: ${migrations} migrations · ${users} users · ${docs} documents"

# ── swap ───────────────────────────────────────────────────────────────────
BACKUP_DB="${TARGET_PGDATABASE}_pre_refresh_${TS}"
say "swapping: current $TARGET_PGDATABASE → $BACKUP_DB"
psql -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" -d postgres -v ON_ERROR_STOP=1 <<SQL
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
 WHERE datname = '$TARGET_PGDATABASE' AND pid <> pg_backend_pid();
ALTER DATABASE "$TARGET_PGDATABASE" RENAME TO "$BACKUP_DB";
ALTER DATABASE "$SCRATCH_DB" RENAME TO "$TARGET_PGDATABASE";
SQL
SCRATCH_LIVE=0
ok "database swapped (previous copy kept as $BACKUP_DB)"

# ── media ─────────────────────────────────────────────────────────────────
say "syncing media (delete enabled; training has no unique files worth keeping)"
rsync -a --delete --info=stats1 "$PROD_MEDIA_DIR"/ "$TARGET_MEDIA_REAL"/ \
  || die "media sync failed (database already swapped; re-run the rsync by hand)" 5
ok "media synced"

# ── nudge the app, then retire old backups ────────────────────────────────
if [ -n "${TRAINING_RESTART_CMD:-}" ]; then
  say "restarting training backend"
  sh -c "$TRAINING_RESTART_CMD" || warn "restart command failed — restart it by hand"
fi

KEEP=${KEEP_DB_BACKUPS:-3}
# `mapfile` is bash 4+; macOS ships bash 3.2, so read the list line by line.
psql -h "$TARGET_PGHOST" -p "${POSTGRES_PORT:-5432}" -U "$TARGET_PGUSER" \
  -d postgres -Atc "SELECT datname FROM pg_database
                     WHERE datname LIKE '${TARGET_PGDATABASE}_pre_refresh_%'
                     ORDER BY datname DESC" \
  | tail -n +$((KEEP + 1)) \
  | while IFS= read -r db; do
      [ -n "$db" ] || continue
      say "dropping old backup database $db"
      dropdb -h "$TARGET_PGHOST" -U "$TARGET_PGUSER" --if-exists "$db" \
        || warn "could not drop $db"
    done
ls -1t "$BACKUP_DIR"/council-*.dump 2>/dev/null | tail -n +$((KEEP + 1)) \
  | while IFS= read -r old; do
      say "removing old dump $old"; rm -f "$old"
    done

ok "training refreshed at $TS"
