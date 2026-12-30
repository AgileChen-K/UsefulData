# -*- coding: utf-8 -*-
"""PostgreSQL access layer for the labeling platform."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import subprocess
from datetime import datetime
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor, execute_batch, execute_values
from psycopg2.pool import ThreadedConnectionPool

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
CONFIG_PATH = DATA / "db.json"
SQLITE_PATH = DATA / "platform.sqlite"
BACKUP_DIR = DATA / "backups"
PG_DUMP = Path(r"C:\Program Files\PostgreSQL\16\bin\pg_dump.exe")

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 5432,
    "dbname": "label_platform",
    "user": "label_app",
    "password": "",
    "admin_user": "postgres",
    "admin_password": "",
}

POOL: ThreadedConnectionPool | None = None


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class Cursor:
    def __init__(self, cursor):
        self._cursor = cursor
        self.lastrowid = None

    def execute(self, sql: str, args=None):
        self._cursor.execute(convert_sql(sql), args or ())
        if self._cursor.description and sql.lstrip().upper().startswith("INSERT") and "RETURNING" in sql.upper():
            row = self._cursor.fetchone()
            if row:
                self.lastrowid = row[0] if not isinstance(row, dict) else row.get("id")
                self._returned = row
            else:
                self._returned = None
        else:
            self._returned = None
        return self

    def executemany(self, sql: str, seq_of_args):
        execute_batch(self._cursor, convert_sql(sql), seq_of_args, page_size=500)
        return self

    def fetchone(self):
        if getattr(self, "_returned", None) is not None:
            row = self._returned
            self._returned = None
            return wrap_row(row)
        return wrap_row(self._cursor.fetchone())

    def fetchall(self):
        return [wrap_row(row) for row in self._cursor.fetchall()]

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def description(self):
        return self._cursor.description


class Connection:
    def __init__(self, raw, pooled: bool = True):
        self._raw = raw
        self._pooled = pooled

    def execute(self, sql: str, args=None):
        cursor = Cursor(self._raw.cursor(cursor_factory=RealDictCursor))
        return cursor.execute(sql, args)

    def executemany(self, sql: str, seq_of_args):
        cursor = Cursor(self._raw.cursor())
        return cursor.executemany(sql, seq_of_args)

    def stream(self, sql, args):
        """Read in bounded batches within the caller's transaction."""
        with self._raw.cursor(name="stream_"+secrets.token_hex(8), cursor_factory=RealDictCursor) as cursor:
            cursor.itersize = 1000
            cursor.execute(convert_sql(sql),args)
            yield from cursor

    def insert_many(self, sql, rows):
        """Batch simple INSERTs while preserving literals in the VALUES template."""
        prefix, template = sql.split("VALUES ", 1)
        template, conflict, clause = template.partition("ON CONFLICT")
        suffix = " " + conflict + clause if conflict else ""
        with self._raw.cursor() as cursor:
            execute_values(cursor, prefix+"VALUES %s"+suffix, rows,
                           template=convert_sql(template), page_size=500)

    def executescript(self, script: str):
        cursor = self._raw.cursor()
        for statement in split_sql(script):
            cursor.execute(statement)
        cursor.close()

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        try:
            if self._raw and not self._raw.closed:
                self._raw.rollback()
        except Exception:
            pass
        if self._pooled and POOL is not None:
            try:
                POOL.putconn(self._raw)
            finally:
                _slots.release()
        else:
            self._raw.close()


def wrap_row(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return Row(row)
    if isinstance(row, Row):
        return row
    return row


def convert_sql(sql: str) -> str:
    return sql.replace("?", "%s")


def split_sql(script: str) -> list[str]:
    parts = []
    current = []
    for line in script.splitlines():
        current.append(line)
        if line.strip().endswith(";"):
            statement = "\n".join(current).strip()
            if statement:
                parts.append(statement)
            current = []
    tail = "\n".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def load_config() -> dict:
    DATA.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        config = dict(DEFAULT_CONFIG)
        config.update(data)
        if not config.get("admin_user"):
            config["admin_user"] = "postgres"
        if not config.get("admin_password") and config.get("user") == "postgres":
            config["admin_password"] = config.get("password") or ""
        return config
    config = dict(DEFAULT_CONFIG)
    config["password"] = secrets.token_urlsafe(18)
    config["admin_password"] = os.environ.get("PGPASSWORD") or "LabelPlatformLocal"
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config


def save_config(config: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")


def admin_connect(dbname: str = "postgres"):
    config = load_config()
    return psycopg2.connect(
        host=config["host"],
        port=int(config["port"]),
        dbname=dbname,
        user=config.get("admin_user") or "postgres",
        password=config.get("admin_password") or config.get("password") or "",
    )


def ensure_database() -> None:
    config = load_config()
    raw = admin_connect("postgres")
    raw.autocommit = True
    cursor = raw.cursor()
    cursor.execute("SELECT 1 FROM pg_database WHERE datname=%s", (config["dbname"],))
    if cursor.fetchone() is None:
        cursor.execute(f'CREATE DATABASE "{config["dbname"]}"')
    cursor.close()
    raw.close()
    bootstrap_app_role()


def bootstrap_app_role() -> None:
    config = load_config()
    if not config.get("password"):
        config["password"] = secrets.token_urlsafe(18)
    app_user = config.get("user") or "label_app"
    if app_user == "postgres":
        app_user = "label_app"
        config["user"] = app_user
    raw = admin_connect(config["dbname"])
    raw.autocommit = True
    cursor = raw.cursor()
    cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (app_user,))
    if cursor.fetchone() is None:
        cursor.execute(f'CREATE ROLE "{app_user}" LOGIN PASSWORD %s', (config["password"],))
    else:
        cursor.execute(f'ALTER ROLE "{app_user}" LOGIN PASSWORD %s', (config["password"],))
    cursor.execute(f'GRANT CONNECT ON DATABASE "{config["dbname"]}" TO "{app_user}"')
    cursor.execute(f'GRANT USAGE, CREATE ON SCHEMA public TO "{app_user}"')
    cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    if not app_user.replace("_", "").isalnum():
        raise RuntimeError("数据库用户名无效")
    cursor.execute(
        f"""
        DO $$
        DECLARE r record;
        BEGIN
          FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public'
          LOOP
            EXECUTE format('ALTER TABLE public.%I OWNER TO %I', r.tablename, '{app_user}');
          END LOOP;
          FOR r IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema='public'
          LOOP
            EXECUTE format('ALTER SEQUENCE public.%I OWNER TO %I', r.sequence_name, '{app_user}');
          END LOOP;
        END $$;
        """
    )
    cursor.close()
    raw.close()
    save_config(config)


def grant_app_privileges() -> None:
    config = load_config()
    app_user = config["user"]
    raw = admin_connect(config["dbname"])
    raw.autocommit = True
    cursor = raw.cursor()
    cursor.execute(f'GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO "{app_user}"')
    cursor.execute(f'GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO "{app_user}"')
    cursor.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO "{app_user}"'
    )
    cursor.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO "{app_user}"'
    )
    cursor.close()
    raw.close()


_pool_lock = threading.Lock()
POOL_SIZE = 24
_slots = threading.BoundedSemaphore(POOL_SIZE)


def init_pool(minimum: int = 4) -> None:
    with _pool_lock:
        _init_pool(minimum)


def _init_pool(minimum) -> None:
    global POOL
    if POOL is not None:
        return
    config = load_config()
    # psycopg2 closes returned connections above minconn. Retain burst capacity
    # so simultaneous page loads do not serialize on new TCP connections.
    POOL = ThreadedConnectionPool(
        minimum,
        POOL_SIZE,
        host=config["host"],
        port=int(config["port"]),
        dbname=config["dbname"],
        user=config["user"],
        password=config["password"],
    )


def connect() -> Connection:
    init_pool()
    if not _slots.acquire(timeout=10):
        raise TimeoutError("等待数据库连接超时")
    try:
        raw = POOL.getconn()
    except Exception:
        _slots.release()
        raise
    raw.autocommit = False
    return Connection(raw, pooled=True)


def insert_id(conn: Connection, sql: str, args=()) -> int:
    statement = sql.rstrip().rstrip(";")
    if "RETURNING" not in statement.upper():
        statement += " RETURNING id"
    row = conn.execute(statement, args).fetchone()
    return int(row["id"] if isinstance(row, dict) else row[0])


def migrate_sqlite_if_needed(conn: Connection) -> None:
    if not SQLITE_PATH.exists():
        return
    count = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    if count:
        return
    source = sqlite3.connect(SQLITE_PATH)
    source.row_factory = sqlite3.Row
    tables = [
        "models",
        "label_sets",
        "prompts",
        "datasets",
        "samples",
        "jobs",
        "results",
        "model_results",
    ]
    for table in tables:
        exists = source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            continue
        rows = source.execute(f"SELECT * FROM {table}").fetchall()
        if not rows:
            continue
        pg_cols = [
            item["column_name"]
            for item in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name=? ORDER BY ordinal_position",
                (table,),
            ).fetchall()
        ]
        columns = [column for column in rows[0].keys() if column in pg_cols]
        placeholders = ", ".join(["?"] * len(columns))
        column_sql = ", ".join(columns)
        conn.executemany(
            f"INSERT INTO {table}({column_sql}) VALUES ({placeholders})",
            [tuple(row[column] for column in columns) for row in rows],
        )
        max_id = max(int(row["id"]) for row in rows)
        conn.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)", (table, max_id))
    conn.commit()
    source.close()


def backup_database() -> dict:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = BACKUP_DIR / f"label_platform-{stamp}.dump"
    config = load_config()
    dump = PG_DUMP if PG_DUMP.exists() else Path("pg_dump")
    env = os.environ.copy()
    env["PGPASSWORD"] = config.get("admin_password") or config.get("password") or ""
    command = [
        str(dump),
        "-h",
        str(config["host"]),
        "-p",
        str(config["port"]),
        "-U",
        str(config.get("admin_user") or config["user"]),
        "-d",
        str(config["dbname"]),
        "-F",
        "c",
        "-f",
        str(target),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "备份失败").strip()[:500])
    return {"ok": True, "path": str(target), "size": target.stat().st_size}
