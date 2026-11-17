#!/usr/bin/env bash
# Import analyses + their sessions exported from DBeaver (one CSV) into the
# Postgres container on this server.
#
# Usage:
#   ./import_analysis.sh analysis.csv            # import and commit
#   DRY_RUN=1 ./import_analysis.sh analysis.csv  # run everything, then roll back
#
# Override the defaults if they differ on this server:
#   CONTAINER=postgres_db DB_USER=CHATBOT DB_NAME=database ./import_analysis.sh analysis.csv
#
# Expected CSV columns (with header):
#   id, user_id, name, response, response2, numeric_score, created_at, sessions

set -euo pipefail

CSV="${1:?Usage: $0 path/to/analysis.csv}"
CONTAINER="${CONTAINER:-postgres_db}"
DB_USER="${DB_USER:-CHATBOT}"
DB_NAME="${DB_NAME:-database}"
DRY_RUN="${DRY_RUN:-0}"

REMOTE_CSV="/tmp/analysis_import_$$.csv"
BACKUP="backup_before_import_$(date +%Y%m%d_%H%M%S).sql"

psql_exec() {
    docker exec -i "$CONTAINER" psql -U "$DB_USER" -d "$DB_NAME" "$@"
}

cleanup() {
    docker exec "$CONTAINER" rm -f "$REMOTE_CSV" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "==> Checking input"
[[ -s "$CSV" ]] || { echo "File not found or empty: $CSV" >&2; exit 1; }
docker ps --format '{{.Names}}' | grep -qx "$CONTAINER" \
    || { echo "Container not running: $CONTAINER" >&2; exit 1; }
echo "    file: $CSV"
echo "    target: $CONTAINER / $DB_NAME as $DB_USER"

echo "==> Backing up tables to $BACKUP"
docker exec "$CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" \
    -t aiflow_analysis -t aiflow_usersession -t aiflow_usersession_analyses > "$BACKUP"

echo "==> Copying CSV into the container"
docker cp "$CSV" "$CONTAINER:$REMOTE_CSV"

if [[ "$DRY_RUN" == "1" ]]; then
    echo "==> Importing (DRY RUN: will roll back)"
    dry_run=true
else
    echo "==> Importing"
    dry_run=false
fi

psql_exec -v ON_ERROR_STOP=1 -v csv_path="$REMOTE_CSV" -v dry_run="$dry_run" <<'SQL'
BEGIN;

CREATE TEMP TABLE tmp_analysis (
    id            bigint,
    user_id       integer,
    name          varchar,
    response      jsonb,
    response2     varchar,
    numeric_score double precision,
    created_at    timestamptz,
    sessions      jsonb
);
COPY tmp_analysis FROM :'csv_path' WITH CSV HEADER;

-- 1) Sessions: all columns as they are in the source
INSERT INTO aiflow_usersession
SELECT DISTINCT ON (s.id) s.*
FROM tmp_analysis t
CROSS JOIN LATERAL jsonb_populate_recordset(NULL::aiflow_usersession, t.sessions) AS s
WHERE EXISTS (SELECT 1 FROM auth_user u WHERE u.id = s.user_id)
ORDER BY s.id
ON CONFLICT DO NOTHING;

-- 2) Analyses
INSERT INTO aiflow_analysis (id, user_id, name, response, response2, numeric_score, created_at)
SELECT id, user_id, name, response, response2, numeric_score, created_at
FROM tmp_analysis t
WHERE t.user_id IS NULL OR EXISTS (SELECT 1 FROM auth_user u WHERE u.id = t.user_id)
ON CONFLICT (id) DO NOTHING;

-- 3) Analysis <-> session links
INSERT INTO aiflow_usersession_analyses (usersession_id, analysis_id)
SELECT (x->>'id')::bigint, t.id
FROM tmp_analysis t
CROSS JOIN LATERAL jsonb_array_elements(t.sessions) AS x
WHERE EXISTS (SELECT 1 FROM aiflow_usersession us WHERE us.id = (x->>'id')::bigint)
  AND EXISTS (SELECT 1 FROM aiflow_analysis a WHERE a.id = t.id)
ON CONFLICT DO NOTHING;

SELECT setval(pg_get_serial_sequence('aiflow_usersession', 'id'),
              (SELECT COALESCE(MAX(id), 1) FROM aiflow_usersession));
SELECT setval(pg_get_serial_sequence('aiflow_analysis', 'id'),
              (SELECT COALESCE(MAX(id), 1) FROM aiflow_analysis));

-- Summary: rows in the file vs rows now present in the target
SELECT
    (SELECT count(*) FROM tmp_analysis)                                    AS analyses_in_file,
    (SELECT count(*) FROM aiflow_analysis a
       WHERE a.id IN (SELECT id FROM tmp_analysis))                        AS analyses_present,
    (SELECT count(DISTINCT x->>'id') FROM tmp_analysis t
       CROSS JOIN LATERAL jsonb_array_elements(t.sessions) AS x)           AS sessions_in_file,
    (SELECT count(*) FROM aiflow_usersession us
       WHERE us.id IN (SELECT (x->>'id')::bigint FROM tmp_analysis t
                       CROSS JOIN LATERAL jsonb_array_elements(t.sessions) AS x))
                                                                           AS sessions_present;

\if :dry_run
ROLLBACK;
\else
COMMIT;
\endif
SQL

if [[ "$DRY_RUN" == "1" ]]; then
    echo "==> Dry run finished; nothing was saved."
else
    echo "==> Done. Backup: $BACKUP"
fi
