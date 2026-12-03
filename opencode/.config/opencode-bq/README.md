# opencode-bq-export

Mirrors the local OpenCode SQLite database into BigQuery on an hourly OpenCode
automation.

| Setting | Value |
|---|---|
| GCP project | `urdaibayc-437101` |
| Dataset | `opencode` (`US`) |
| Service account | `opencode-bq-export@urdaibayc-437101.iam.gserviceaccount.com` |
| Automation | `opencode-db -> BigQuery` (`aut_239b58ca4001pQ23jrFP3pqarx`) |
| Alert session | `ses_dc66358caffedMn55Jf2qwmART` |

Source lives in the dotfiles repo under `opencode/.config/opencode-bq/`. The
runtime path `~/.config/opencode-bq/` symlinks the tracked files and holds the
local-only secrets (`sa.json`, `gcloud/`).

## How it works

1. `sqlite3.Connection.backup()` snapshots the live WAL database. The live file
   is never copied or modified.
2. Every table becomes one gzipped newline-delimited JSON file plus an explicit
   BigQuery schema.
3. `bq load --replace` loads each table (atomic full refresh). Tables whose
   content hash is unchanged are skipped. Empty tables are created or truncated,
   because BigQuery rejects empty load files.
4. A row is appended to `_export_runs` with status, counts, and the run window.
5. `sql/views.sql` refreshes the reporting views after a fully successful run.

Loads run four at a time. A steady-state run reloads only the 3-6 tables that
changed and takes roughly 40 seconds.

## Layout

| Path | Purpose |
|---|---|
| `config.json` | project, dataset, exclusions, alert settings |
| `export.py` | snapshot → NDJSON.gz → `bq load --replace` |
| `run.sh` | automation wrapper; sets isolated credentials and logs |
| `setup.sh` | one-time GCP bootstrap (idempotent) |
| `sql/views.sql` | `conversations`, `conversations_safe`, `session_usage`, `export_runs_recent` |
| `.gitignore` | keeps `sa.json`, `gcloud/`, and local state out of git |

## Setup (one-time)

```sh
gcloud auth login
~/.config/opencode-bq/setup.sh
```

`setup.sh` enables the BigQuery API, creates the service account, grants project
`jobUser` plus dataset-scoped `WRITER`, creates `opencode` (US), writes
`sa.json` (mode 600), activates an isolated gcloud config in `gcloud/`, runs the
first export, applies views, and resumes the automation.

Re-running is safe. If your org blocks service-account key creation, the script
stops with a clear message; switch to ADC + `google-cloud-bigquery` instead.

## Manual run

```sh
~/.config/opencode-bq/run.sh --verbose
~/.config/opencode-bq/run.sh --force --verbose        # reload every table
~/.config/opencode-bq/run.sh --dry-run --out /tmp/opencode-bq-preview --keep
~/.config/opencode-bq/run.sh --tables session_v2,session_message,session_part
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

Useful views:

```sql
SELECT * FROM `urdaibayc-437101.opencode.conversations` LIMIT 10;
SELECT * FROM `urdaibayc-437101.opencode.conversations_safe` LIMIT 10;
SELECT * FROM `urdaibayc-437101.opencode.session_usage` ORDER BY cost DESC;
```

`tables_loaded` counts tables actually reloaded on that run; unchanged tables are
not counted. `tables_failed` is usually zero.

## Alerting

A failed run exits non-zero, shows a desktop notification, and posts a message
into the alert session with `resume: false` and `delivery: queue`. Queued
messages are delivered the next time the session runs, so an alert can arrive
after the fact; the message includes the original `Run window: ...` so it is
unambiguous.

Set `alert.resume` to `true` in `config.json` if you prefer the failure to wake
the session immediately (at the cost of a model turn).

## Change detection and state

Per-table content hashes and the list of empty tables live in
`~/.local/state/opencode-bq/table_state.json`. Use `--force` to bypass both and
reload everything.

## Security

- **Never commit** `sa.json`, `gcloud/`, or `automation.id`. They are gitignored;
  keep them in the runtime directory only.
- Excluded tables: `credential`, `account`, `account_state`, `control_account`,
  `kv`. They hold secrets or machine-local preferences.
- `instruction_blob` is included and stored as BigQuery `JSON`.
- Chat text (`session_message.data`, `session_part.data`) can contain tokens,
  `.env` values, and private code. Use `conversations_safe` for anything shared.
- The database is only read via a snapshot. The exporter never writes to it.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `PARTIAL` alert with an old `Run window` | Stale queued alert from a previous run. Check `_export_runs` for current status. |
| `No active account selected` | `setup.sh` was not run, or `sa.json`/`gcloud/` is missing. Re-run setup. |
| `bq: Unknown command line flag` | Script and installed `bq` drifted; update the script. |
| Table schema mismatch | Run with `--force`; if BigQuery still rejects a changed schema, drop and recreate that table. |
| Automation never fires | Automations only run while the OpenCode background service is up. Runs are full snapshots, so a missed run does not lose data. |

## Verified state

The dataset, 26 tables, and four views are live. `_export_runs` contains
successful runs after the initial 2026-12-03 bootstrap; the hourly automation is
active.
