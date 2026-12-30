"""Transactional ordered migrations. Applied scripts must not be edited."""
import hashlib
from pathlib import Path

from . import baseline


def migrate_schema(conn):
    root = Path(__file__).parent
    steps = [root / "baseline.py", *sorted(root.glob("[0-9]*.sql"))]
    try:
        conn.execute("SELECT pg_advisory_xact_lock(187563231)")
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            version integer PRIMARY KEY, script text NOT NULL, checksum text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now())""")
        history = {row["version"]: row for row in conn.execute("SELECT * FROM schema_migrations").fetchall()}
        if set(history) != set(range(1, len(history)+1)) or len(history) > len(steps):
            raise RuntimeError("数据库版本不连续或比当前程序新")
        for version, path in enumerate(steps, 1):
            if version > 1 and not path.name.startswith(f"{version:03d}_"):
                raise RuntimeError(f"迁移编号不连续: {path.name}")
            content = path.read_text(encoding="utf8")
            digest = hashlib.sha256(content.encode()).hexdigest()
            if version in history:
                row = history[version]
                if (row["script"], row["checksum"]) != (path.name, digest):
                    raise RuntimeError(f"已应用的迁移发生变化: {path.name}")
                continue
            if version == 1:
                baseline.apply(conn)
            else:
                conn.execute(content)
            conn.execute("INSERT INTO schema_migrations(version,script,checksum) VALUES(?,?,?)",
                         (version, path.name, digest))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
