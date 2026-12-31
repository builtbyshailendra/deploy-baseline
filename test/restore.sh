#!/usr/bin/env bash
# Destructive. Run only in the throwaway CI cluster after a successful smoke test.
set -euo pipefail

fail() { echo "FAIL $*" >&2; exit 1; }
[ "${GITHUB_ACTIONS:-}" = true ] && [ "$(kubectl config current-context)" = kind-serviceops ] ||
  fail "expected the disposable serviceops cluster in CI"

sql() {
  kubectl -n serviceops exec -i statefulset/postgres -- \
    psql -X -qAt -U postgres -v ON_ERROR_STOP=1 serviceops
}

snapshot() {
  {
    echo "BEGIN; SET LOCAL TIME ZONE 'UTC';"
    if [ "$1" = change-title ]; then
      echo "UPDATE service_requests SET title = 'Wrong title after recovery'
            WHERE id = (SELECT min(id) FROM service_requests);"
    fi
    cat scripts/restore-snapshot.sql
    echo "ROLLBACK;"
  } | sql
}

dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
# Remember a client's original key and response outside the database.
key="recovery-${dump##*/}"
ticket=$(python3 test/retry.py http://127.0.0.1:8080 "$key")
# No concurrent writers during this drill. Check that assumption around the dump.
before=$(snapshot original)
[[ $before =~ ^[1-9][0-9]*\|[1-9][0-9]*\|[0-9a-f]{64}\|[0-9a-f]{64}\|[0-9a-f]{64}$ ]] ||
  fail "expected nonempty requests, history and intake keys"
scripts/backup.sh > "$dump"
at_dump=$(snapshot original)
[ "$at_dump" = "$before" ] || fail "data changed during backup"

# Prove that the check catches a wrong title with both counts unchanged.
IFS='|' read -r requests events rows history keys <<< "$before"
changed=$(snapshot change-title)
IFS='|' read -r n m changed_rows changed_history changed_keys <<< "$changed"
[ "$n" = "$requests" ] && [ "$m" = "$events" ] &&
  [ "$changed_rows" != "$rows" ] && [ "$changed_history" = "$history" ] && [ "$changed_keys" = "$keys" ] ||
  fail "negative control didn't isolate a changed request"
echo "Detected a changed title with $requests requests and $events events."

python3 scripts/smoke.py http://127.0.0.1:8080
added=$(snapshot original)
IFS='|' read -r n m _ <<< "$added"
[ "$n" = "$((requests + 1))" ] && [ "$m" = "$((events + 4))" ] ||
  fail "expected one more request and four more events"

CONFIRM=yes scripts/restore.sh < "$dump"
restored=$(snapshot original)
[ "$restored" = "$before" ] || fail "request, audit or retry data differs from the backup"
echo "Restored all $requests requests and $events events with matching contents."

python3 test/retry.py http://127.0.0.1:8080 "$key" "$ticket"
after_retry=$(snapshot original)
[ "$after_retry" = "$before" ] || fail "retry after restore changed stored data"
echo "Retry returned ticket #$ticket without changing any stored records."

# Exercise the restored trigger. A disabled trigger can still appear in pg_trigger.
sql <<'SQL'
BEGIN;
DO $$
BEGIN
  UPDATE audit_events SET note = 'should be rejected'
   WHERE id = (SELECT min(id) FROM audit_events);
  RAISE EXCEPTION 'audit log accepted an update' USING ERRCODE = 'check_violation';
EXCEPTION WHEN raise_exception THEN
  IF SQLERRM <> 'audit_events is append-only: UPDATE is not allowed' THEN
    RAISE;
  END IF;
END $$;
ROLLBACK;
SQL
echo "Restored history rejected an update."
python3 scripts/smoke.py http://127.0.0.1:8080
