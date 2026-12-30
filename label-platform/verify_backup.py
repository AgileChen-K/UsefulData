"""Restore a freshly generated backup into a disposable database, never the source."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import shutil

import db


def verify_backup():
    config = db.load_config()
    target = "verify_label_" + secrets.token_hex(10)
    backup = db.backup_database()
    admin = db.admin_connect()
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{target}" TEMPLATE template0')
        try:
            env = dict(os.environ, PGPASSWORD=config["admin_password"])
            tool = Path(db.PG_DUMP).with_name("pg_restore.exe")
            restore = str(tool) if tool.exists() else "pg_restore"
            psql = str(tool.with_name("psql.exe")) if tool.exists() else "psql"
            # pg_restore 17 emits a session setting unknown to a PostgreSQL 16 server.
            # Only remove the first matching header line, never modify COPY data.
            with tempfile.TemporaryFile() as script:
                with subprocess.Popen([restore, "--no-owner", "--no-acl", "-f", "-", backup["path"]],
                                      stdout=subprocess.PIPE) as proc:
                    for line in proc.stdout:
                        if admin.server_version < 170000 and line.strip() == b"SET transaction_timeout = 0;":
                            break
                        script.write(line)
                        if line.startswith((b"CREATE ", b"COPY ")):
                            break
                    shutil.copyfileobj(proc.stdout, script)
                    if proc.wait():
                        raise RuntimeError("无法读取备份文件")
                script.seek(0)
                subprocess.run([psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", config["host"],
                                "-p", str(config["port"]), "-U",config["admin_user"], "-d", target],
                               stdin=script, stdout=subprocess.DEVNULL, env=env, check=True, timeout=1800)
            restored = db.admin_connect(target)
            try:
                with restored.cursor() as cur:
                    counts = {}
                    for table in ("datasets","samples","jobs","results","prompts","dataset_versions","model_calls"):
                        cur.execute(f"SELECT count(*) FROM {table}")
                        counts[table] = cur.fetchone()[0]
                    cur.execute("""SELECT count(*) FROM dataset_versions v WHERE sample_count<>
                                   (SELECT count(*) FROM dataset_version_items i WHERE i.version_id=v.id)""")
                    if cur.fetchone()[0]:
                        raise RuntimeError("快照样本数量校验失败")
                return dict(backup, restored_counts=counts)
            finally:
                restored.close()
        finally:
            with admin.cursor() as cur:
                cur.execute(f'DROP DATABASE "{target}"')
    finally:
        admin.close()


if __name__ == "__main__":
    print(json.dumps(verify_backup()))
