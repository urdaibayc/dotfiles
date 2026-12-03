---
name: opencode-bq-export
description: Export the local OpenCode SQLite database to BigQuery. Use when asked to sync or export OpenCode sessions, messages, or database tables to BigQuery, to check the last export run, or to run a manual/backfill export.
---

# OpenCode -> BigQuery export

Mirrors `~/.local/share/opencode/opencode.db` into
`urdaibayc-437101.opencode` (US). The OpenCode automation
`opencode-db -> BigQuery` (`aut_239b58ca4001pQ23jrFP3pqarx`) runs
`~/.config/opencode-bq/run.sh` hourly.

Each run snapshots the live WAL database with `sqlite3.Connection.backup()`,
writes one gzipped NDJSON file + schema per table, and does an atomic
`bq load --replace`. Unchanged tables are skipped by content hash. A row is
appended to `_export_runs`; views are refreshed on a clean run.

## Commands

```sh
# Normal run (what the automation executes)
~/.config/opencode-bq/run.sh --verbose

# Reload every table even if unchanged
~/.config/opencode-bq/run.sh --force --verbose

# Generate files locally without touching BigQuery
~/.config/opencode-bq/run.sh --dry-run --out /tmp/opencode-bq-preview --keep

# Only some tables
~/.config/opencode-bq/run.sh --tables session_v2,session_message,session_part

# Send a test alert to the configured session
~/.config/opencode-bq/run.sh --test-alert
```

Logs: `~/.local/state/opencode-bq/export.log`

## Verify

```sh
bq --project_id=urdaibayc-437101 query --use_legacy_sql=false \
  'SELECT run_id, status, tables_loaded, tables_failed, rows_total, started_at, finished_at
   FROM `urdaibayc-437101.opencode._export_runs`
   ORDER BY finished_at DESC LIMIT 5'
```

Views: `conversations`, `conversations_safe`, `session_usage`,
`export_runs_recent`.

## Safety

- Never commit `sa.json`, `gcloud/`, or `automation.id`; they are local-only and
  gitignored. Source files live in the dotfiles repo and are symlinked into
  `~/.config/opencode-bq/`.
- Never export `credential`, `account`, `account_state`, `control_account`, or
  `kv`; they contain secrets or local preferences.
- Chat payloads can contain tokens, `.env` values, and private code. Use
  `conversations_safe` for anything shared.
- The live database is only read through a snapshot.

## Troubleshooting

- A `PARTIAL` alert with an old `Run window` is a delayed queued alert; check
  `_export_runs` for the current status.
- `No active account selected` means `setup.sh` has not run or the isolated
  `gcloud/` config is missing.
- Automations run only while the OpenCode background service is up. Every run is
  a full snapshot, so a missed run delays freshness but loses no data.
- If a table's schema changed, use `--force`; drop/recreate the table if
  BigQuery still rejects it.
