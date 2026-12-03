#!/usr/bin/env python3
"""Snapshot the local OpenCode SQLite database and mirror it into BigQuery.

Pipeline
  1. `sqlite3.Connection.backup()` a consistent copy of the live WAL database.
  2. Emit one gzipped newline-delimited JSON file + explicit BigQuery schema per table.
  3. `bq load --replace` each table (atomic full refresh).
  4. Append a row to `<dataset>._export_runs`.
  5. On failure, log + desktop-notify + post a message into the configured session.

Standard library only: no Python packages required.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
EPOCH_MS_THRESHOLD = 10**12
EPOCH_S_THRESHOLD = 10**9
RUNS_TABLE = "_export_runs"
RUNS_SCHEMA = [
    {"name": "run_id", "type": "STRING", "mode": "NULLABLE"},
    {"name": "started_at", "type": "TIMESTAMP", "mode": "NULLABLE"},
    {"name": "finished_at", "type": "TIMESTAMP", "mode": "NULLABLE"},
    {"name": "status", "type": "STRING", "mode": "NULLABLE"},
    {"name": "tables_total", "type": "INT64", "mode": "NULLABLE"},
    {"name": "tables_loaded", "type": "INT64", "mode": "NULLABLE"},
    {"name": "tables_failed", "type": "INT64", "mode": "NULLABLE"},
    {"name": "rows_total", "type": "INT64", "mode": "NULLABLE"},
    {"name": "error", "type": "STRING", "mode": "NULLABLE"},
    {"name": "host", "type": "STRING", "mode": "NULLABLE"},
    {"name": "db_path", "type": "STRING", "mode": "NULLABLE"},
]


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(f"[{stamp}] {msg}", file=sys.stderr, flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg.setdefault("dataset", "opencode")
    cfg.setdefault("location", "US")
    cfg.setdefault("db", "~/.local/share/opencode/opencode.db")
    cfg.setdefault("exclude_tables", [])
    cfg.setdefault("include_tables", None)
    cfg.setdefault("json_columns", [])
    cfg.setdefault("timestamp_columns", [])
    cfg.setdefault("create_dataset", True)
    cfg.setdefault("apply_views", True)
    cfg.setdefault("bq_binary", "bq")
    cfg.setdefault("opencode_binary", "opencode")
    cfg.setdefault("alert", {})
    return cfg


def run(cmd: list[str], *, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, capture_output=True, text=True, input=input_text)
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"`{' '.join(cmd)}` failed ({res.returncode}): {detail}")
    return res


# --------------------------------------------------------------------------- #
# Snapshot
# --------------------------------------------------------------------------- #
def snapshot_db(db_path: Path, snap_path: Path) -> None:
    uri = f"file:{db_path}?mode=ro"
    src = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        dst = sqlite3.connect(str(snap_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def discover_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


# --------------------------------------------------------------------------- #
# Type inference
# --------------------------------------------------------------------------- #
def is_json_text(values: list) -> bool:
    seen = False
    for value in values:
        if value is None:
            continue
        if not isinstance(value, str):
            return False
        stripped = value.strip()
        if not stripped:
            continue
        # Objects, arrays, and JSON-encoded strings (e.g. instruction_blob.value).
        if stripped[0] not in '{"[':
            return False
        try:
            json.loads(stripped)
        except (ValueError, TypeError):
            return False
        seen = True
    return seen


def classify(name: str, decl_type: str, values: list, *, force_json: bool, force_ts: bool) -> str:
    declared = (decl_type or "").upper()
    if force_json or "JSON" in declared:
        return "JSON"

    if "INT" in declared:
        if force_ts or name.startswith("time_"):
            numbers = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if numbers:
                peak = max(numbers)
                if peak >= EPOCH_MS_THRESHOLD:
                    return "TIMESTAMP_MS"
                if peak >= EPOCH_S_THRESHOLD:
                    return "TIMESTAMP_S"
            else:
                # Null-only epoch column: assume milliseconds for a stable schema.
                return "TIMESTAMP_MS"
        return "INT64"

    if any(token in declared for token in ("REAL", "FLOA", "DOUB")):
        return "FLOAT64"

    if "BLOB" in declared:
        return "BYTES"

    if not declared:
        non_null = [v for v in values if v is not None]
        if non_null and all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
            return "INT64"
        if non_null and all(isinstance(v, (bytes, bytearray)) for v in non_null):
            return "BYTES"

    if is_json_text(values):
        return "JSON"
    return "STRING"


def schema_type(kind: str) -> str:
    return "TIMESTAMP" if kind in ("TIMESTAMP_MS", "TIMESTAMP_S") else kind


def convert(value, kind: str):
    if value is None:
        return None
    if kind == "TIMESTAMP_MS":
        if isinstance(value, (int, float)) and value > 0:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        return None
    if kind == "TIMESTAMP_S":
        if isinstance(value, (int, float)) and value > 0:
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        return None
    if kind == "BYTES":
        if isinstance(value, (bytes, bytearray)):
            return base64.b64encode(value).decode("ascii")
        return value if isinstance(value, str) else str(value)
    if kind == "JSON":
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (ValueError, TypeError):
                return value
        return value
    if kind == "INT64":
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value
    if kind == "FLOAT64":
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value if isinstance(value, str) else str(value)


def dump_table(
    conn: sqlite3.Connection,
    table: str,
    outdir: Path,
    snapshot_ts: str,
    cfg: dict,
) -> tuple[Path, Path, int]:
    info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    if not info:
        raise RuntimeError("no columns reported")
    names = [row[1] for row in info]
    declared = {row[1]: row[2] for row in info}

    rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
    columns = {name: [row[i] for row in rows] for i, name in enumerate(names)}

    json_forced = set(cfg.get("json_columns", []))
    ts_forced = set(cfg.get("timestamp_columns", []))
    kinds = {
        name: classify(
            name,
            declared[name],
            columns[name],
            force_json=name in json_forced or f"{table}.{name}" in json_forced,
            force_ts=name in ts_forced or f"{table}.{name}" in ts_forced,
        )
        for name in names
    }

    schema = [
        {"name": name, "type": schema_type(kinds[name]), "mode": "NULLABLE"} for name in names
    ]
    schema.append({"name": "_snapshot_ts", "type": "TIMESTAMP", "mode": "NULLABLE"})

    data_path = outdir / f"{table}.ndjson.gz"
    with gzip.open(data_path, "wt", encoding="utf-8") as handle:
        for row in rows:
            record = {name: convert(row[i], kinds[name]) for i, name in enumerate(names)}
            record["_snapshot_ts"] = snapshot_ts
            handle.write(json.dumps(record, ensure_ascii=False, default=str))
            handle.write("\n")

    schema_path = outdir / f"{table}.schema.json"
    schema_path.write_text(json.dumps(schema, indent=1), encoding="utf-8")
    digest = hashlib.sha256(repr(rows).encode("utf-8", "replace")).hexdigest()
    return data_path, schema_path, len(rows), digest


# --------------------------------------------------------------------------- #
# BigQuery
# --------------------------------------------------------------------------- #
def bq_base(cfg: dict) -> list[str]:
    return [
        cfg["bq_binary"],
        "--project_id",
        cfg["project"],
        "--location",
        cfg["location"],
    ]


def dataset_ref(cfg: dict) -> str:
    return f"{cfg['project']}:{cfg['dataset']}"


def table_ref(cfg: dict, table: str) -> str:
    return f"{cfg['project']}:{cfg['dataset']}.{table}"


def ensure_dataset(cfg: dict) -> None:
    ref = dataset_ref(cfg)
    if run(bq_base(cfg) + ["show", "--dataset", ref], check=False).returncode == 0:
        return
    run(
        bq_base(cfg)
        + ["mk", "--dataset", "--description", "Mirror of the local OpenCode SQLite database", ref]
    )


def ensure_runs_table(cfg: dict) -> None:
    ref = table_ref(cfg, RUNS_TABLE)
    if run(bq_base(cfg) + ["show", ref], check=False).returncode == 0:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".schema.json", delete=False) as handle:
        json.dump(RUNS_SCHEMA, handle)
        schema_path = handle.name
    try:
        run(bq_base(cfg) + ["mk", "--table", "--schema", schema_path, ref])
    finally:
        os.unlink(schema_path)


def load_table(cfg: dict, table: str, data_path: Path, schema_path: Path) -> None:
    run(
        bq_base(cfg)
        + [
            "load",
            "--source_format=NEWLINE_DELIMITED_JSON",
            "--schema",
            str(schema_path),
            "--replace",
            table_ref(cfg, table),
            str(data_path),
        ]
    )


def sync_empty_table(cfg: dict, table: str, schema_path: Path) -> None:
    """bq load rejects empty files, so create or clear the table instead."""
    ref = table_ref(cfg, table)
    if run(bq_base(cfg) + ["show", ref], check=False).returncode == 0:
        run(
            bq_base(cfg) + ["query", "--use_legacy_sql=false", "--format=none"],
            input_text=f"TRUNCATE TABLE `{cfg['project']}.{cfg['dataset']}.{table}`",
        )
    else:
        run(bq_base(cfg) + ["mk", "--table", "--schema", str(schema_path), ref])


def record_run(cfg: dict, row: dict) -> None:
    ensure_runs_table(cfg)
    with tempfile.TemporaryDirectory(prefix="opencode-bq-run-") as tmp:
        data_path = Path(tmp) / f"{RUNS_TABLE}.ndjson"
        schema_path = Path(tmp) / f"{RUNS_TABLE}.schema.json"
        data_path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
        schema_path.write_text(json.dumps(RUNS_SCHEMA), encoding="utf-8")
        run(
            bq_base(cfg)
            + [
                "load",
                "--source_format=NEWLINE_DELIMITED_JSON",
                "--schema",
                str(schema_path),
                table_ref(cfg, RUNS_TABLE),
                str(data_path),
            ]
        )


def apply_views(cfg: dict) -> None:
    sql_path = HERE / "sql" / "views.sql"
    if not sql_path.exists():
        return
    sql = sql_path.read_text(encoding="utf-8")
    sql = sql.replace("${PROJECT}", cfg["project"]).replace("${DATASET}", cfg["dataset"])
    run(bq_base(cfg) + ["query", "--use_legacy_sql=false", "--format=none"], input_text=sql)


def load_state(path: Path) -> tuple[dict, set]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data.get("table_hashes", {}), set(data.get("empty", []))


def save_state(path: Path, hashes: dict, empty: set) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"table_hashes": hashes, "empty": sorted(empty)}, indent=1), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- #
# Alerting
# --------------------------------------------------------------------------- #
def alert(cfg: dict, text: str) -> None:
    settings = cfg.get("alert") or {}
    if settings.get("desktop", True) and shutil.which("notify-send"):
        subprocess.run(
            ["notify-send", "OpenCode -> BigQuery export failed", text[:400]],
            check=False,
        )

    session = settings.get("session")
    binary = shutil.which(cfg.get("opencode_binary", "opencode")) or shutil.which("opencode")
    if not session or not binary:
        return
    payload = {
        "text": text,
        "resume": bool(settings.get("resume", False)),
        "delivery": settings.get("delivery", "queue"),
        "metadata": {"source": "opencode-bq-export"},
    }
    try:
        result = subprocess.run(
            [binary, "api", "post", f"/api/session/{session}/prompt", "--data", json.dumps(payload)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[:300]
            log(f"session alert failed: {detail}")
    except Exception as exc:  # alerting must never mask the real failure
        log(f"could not post session alert: {exc}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description="Mirror the OpenCode SQLite DB into BigQuery.")
    parser.add_argument("--config", default=str(HERE / "config.json"))
    parser.add_argument("--db", help="Override the SQLite database path")
    parser.add_argument("--tables", help="Comma-separated subset of tables")
    parser.add_argument("--out", help="Directory for generated NDJSON/schema files")
    parser.add_argument("--dry-run", action="store_true", help="Generate files but do not touch BigQuery")
    parser.add_argument("--keep", action="store_true", help="Keep generated files")
    parser.add_argument("--test-alert", action="store_true", help="Send a test alert and exit")
    parser.add_argument("--force", action="store_true", help="Reload tables even if unchanged")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    cfg = load_config(Path(args.config))
    if args.test_alert:
        alert(cfg, "Test alert from opencode-bq-export. No action required.")
        log("test alert sent (or attempted)")
        return 0

    db_path = expand(args.db or cfg["db"])
    if not db_path.exists():
        message = f"OpenCode database not found at {db_path}"
        alert(cfg, f"OpenCode -> BigQuery export FAILED\n{message}")
        log(message)
        return 1

    run_id = "run_" + uuid.uuid4().hex
    started_at = now_iso()
    snapshot_ts = started_at

    if args.out:
        outdir = expand(args.out)
        outdir.mkdir(parents=True, exist_ok=True)
    else:
        outdir = Path(tempfile.mkdtemp(prefix="opencode-bq-"))

    table_filter = {t.strip() for t in args.tables.split(",") if t.strip()} if args.tables else None
    state_path = expand(cfg.get("state_file", "~/.local/state/opencode-bq/table_state.json"))
    hashes, empty_set = load_state(state_path)
    errors: list[str] = []
    loaded = 0
    skipped = 0
    rows_total = 0

    try:
        snap_path = outdir / "snapshot.db"
        log(f"snapshotting {db_path}")
        snapshot_db(db_path, snap_path)

        conn = sqlite3.connect(str(snap_path))
        try:
            available = discover_tables(conn)
            excluded = set(cfg.get("exclude_tables", []))
            if cfg.get("include_tables"):
                selected = [t for t in available if t in set(cfg["include_tables"])]
            else:
                selected = [t for t in available if t not in excluded]
            if table_filter:
                selected = [t for t in selected if t in table_filter]
            log(f"tables: {', '.join(selected)}")

            prepared = []
            for table in selected:
                try:
                    data_path, schema_path, count, digest = dump_table(
                        conn, table, outdir, snapshot_ts, cfg
                    )
                    rows_total += count
                    prepared.append((table, data_path, schema_path, count, digest))
                    if args.verbose:
                        log(f"  {table}: {count} rows -> {data_path.name}")
                except Exception as exc:  # keep going; report at the end
                    errors.append(f"dump {table}: {exc}")
                    log(f"  {table}: dump FAILED - {exc}")
        finally:
            conn.close()

        if args.dry_run:
            log(f"dry run complete: {len(prepared)} tables, {rows_total} rows in {outdir}")
            return 0

        if cfg.get("create_dataset", True):
            ensure_dataset(cfg)

        workers = max(1, int(cfg.get("load_workers", 4)))

        def sync(item):
            table, data_path, schema_path, count, digest = item
            if count == 0:
                if table in empty_set and not args.force:
                    return table, "skipped", None
                sync_empty_table(cfg, table, schema_path)
                return table, "emptied", None
            if not args.force and hashes.get(table) == digest:
                return table, "skipped", None
            load_table(cfg, table, data_path, schema_path)
            return table, "loaded", digest

        if prepared:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(sync, item): item[0] for item in prepared}
                for future in as_completed(futures):
                    table = futures[future]
                    try:
                        table, outcome, digest = future.result()
                        if outcome == "skipped":
                            skipped += 1
                            if args.verbose:
                                log(f"  {table}: unchanged")
                        else:
                            loaded += 1
                            if outcome == "emptied":
                                empty_set.add(table)
                                hashes.pop(table, None)
                            else:
                                hashes[table] = digest
                                empty_set.discard(table)
                            if args.verbose:
                                log(f"  {table}: {outcome}")
                    except Exception as exc:
                        errors.append(f"load {table}: {exc}")
                        log(f"  {table}: load FAILED - {exc}")
            save_state(state_path, hashes, empty_set)

        status = "ok" if not errors else ("partial" if loaded else "failed")
        finished_at = now_iso()
        run_row = {
            "run_id": run_id,
            "started_at": started_at,
            "finished_at": finished_at,
            "status": status,
            "tables_total": len(selected),
            "tables_loaded": loaded,
            "tables_failed": len(errors),
            "rows_total": rows_total,
            "error": "\n".join(errors)[:10000] or None,
            "host": os.uname().nodename,
            "db_path": str(db_path),
        }
        try:
            record_run(cfg, run_row)
        except Exception as exc:
            log(f"could not record run: {exc}")

        if cfg.get("apply_views", True) and not errors:
            try:
                apply_views(cfg)
            except Exception as exc:
                log(f"could not apply views: {exc}")

        if errors:
            summary = [
                f"OpenCode -> BigQuery export {status.upper()} ({run_id})",
                f"Run window: {started_at} -> {finished_at}",
                f"{loaded}/{len(selected)} tables synced, {skipped} unchanged, {rows_total} rows",
                "",
                *errors[:10],
                "",
                f"Log: ~/.local/state/opencode-bq/export.log",
            ]
            alert(cfg, "\n".join(summary))
            return 1

        log(f"success: {loaded} synced, {skipped} unchanged, {rows_total} rows ({run_id})")
        return 0
    except Exception as exc:
        log(f"fatal: {exc}")
        alert(cfg, f"OpenCode -> BigQuery export FAILED\n{exc}")
        return 1
    finally:
        if not args.keep and not args.out:
            shutil.rmtree(outdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
