"""Durable data tasks. A PostgreSQL row lock owns a task until its work commits."""
import json
import logging
import threading
from pathlib import Path
import time

from db import connect


def enqueue(conn, kind, name, dataset_id=None, **params):
    if dataset_id:
        row = conn.execute("SELECT name FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
                           (dataset_id,)).fetchone()
        if not row:
            raise ValueError("清洗数据集不存在")
        name = row["name"]
    row = conn.execute("""INSERT INTO data_tasks(kind,name,dataset_id,params)
                         VALUES(?,?,?,?::jsonb) ON CONFLICT DO NOTHING RETURNING id""",
                        (kind, name, dataset_id, json.dumps(params))).fetchone()
    if not row:
        raise ValueError("该数据集已有任务排队或执行中")
    task_id = row["id"]
    conn.commit()
    return task_id


def status(conn, task_id, clean):
    row = conn.execute("""SELECT t.id,t.dataset_id,t.status,t.error,t.result,p.progress,
                          coalesce(p.attempt,0) attempt FROM data_tasks t
                          LEFT JOIN task_progress p ON p.task_id=t.id
                          WHERE t.id=? AND (t.kind<>'import')=?""", (task_id, clean)).fetchone()
    if not row:
        return None
    progress = row.pop("progress") or {}
    if row["status"] == "queued" and row["attempt"]:
        row["status"] = "running"
    return {**progress, **row}


class Progress(dict):
    """Publish counters independently of uncommitted dataset rows."""
    def __init__(self, task):
        super().__init__(phase=task["kind"], total=task["params"].get("total", 0), processed=0,
                         inserted=0, rejected=0, skipped=0)
        self.task_id = task["id"]
        self.flush(first=True)

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if time.monotonic() >= self.deadline:
            self.flush()

    def flush(self, first=False):
        conn = connect()
        try:
            conn.execute("""INSERT INTO task_progress(task_id,progress) VALUES(?,?::jsonb)
                          ON CONFLICT(task_id) DO UPDATE SET progress=excluded.progress,
                          updated_at=clock_timestamp(),attempt=task_progress.attempt+?""",
                         (self.task_id,json.dumps(self),int(first)))
            conn.commit()
            self.deadline = time.monotonic() + 0.5
        finally:
            conn.close()


class TaskTransaction:
    """Legacy batch functions can request commits. Only the dispatcher commits."""
    def __init__(self, conn):
        self.execute = conn.execute
        self.executemany = conn.executemany
        self.insert_many = conn.insert_many

    def commit(self):
        pass


def execute_task(conn, task, progress):
    import clean
    import review
    import server

    kind, dataset, params = task["kind"], task["dataset_id"], task["params"]
    stamp = server.now()
    if kind in ("clean_import", "import"):
        path = Path(params["path"])
        if (path.stat().st_size, path.stat().st_mtime_ns) != (params["size"],params["mtime"]):
            raise ValueError("导入文件已改变，请重新提交")
        progress["phase"] = "import"
        args = (conn, task["name"], server.iter_path(path))
        kwargs = dict(note=str(path), limit=params["limit"], dimension=params["dimension"], progress=progress)
        if kind == "clean_import":
            result = clean.import_clean_rows(*args, server.DIM_MAP, server.DIM_ALIAS, stamp,
                                             check_headers=server.check_sample_headers, **kwargs)
        else:
            result = server.import_samples(*args, **kwargs)
        if not result["inserted"]:
            raise ValueError("没有可导入的记录，请检查表头和维度。" + str(result.get("reason_text", {})))
        return result
    if not conn.execute("SELECT id FROM datasets WHERE id=? AND deleted_at='' FOR UPDATE", (dataset,)).fetchone():
        raise ValueError("数据集已删除")
    if kind == "scan":
        scan = clean.scan_dataset(conn, dataset, params["rejected"], stamp, progress=progress)
        return dict(ok=True, dataset_id=dataset, scan=scan)
    if kind == "pass":
        return review.pass_audit(conn, dataset, progress)
    if kind == "publish":
        return review.publish_dataset(conn, dataset, stamp, progress)
    raise ValueError("任务类型无效")


def work_once():
    conn = connect()
    try:
        # NO KEY UPDATE allows the separate progress writer's foreign key check.
        task = conn.execute("""SELECT * FROM data_tasks WHERE status='queued'
                               ORDER BY id LIMIT 1 FOR NO KEY UPDATE SKIP LOCKED""").fetchone()
        if not task:
            return False
        progress = Progress(task)
        conn.execute("SAVEPOINT task_body")
        try:
            result = execute_task(TaskTransaction(conn), task, progress)
            progress["phase"] = "done"
            if task["kind"] in ("clean_import", "import"):
                for field in ("inserted", "rejected", "skipped"):
                    progress[field] = result[field]
                progress["total"] = max(progress["processed"], progress["total"])
            elif progress["total"]:
                progress["processed"] = progress["total"]
            progress.flush()
            conn.execute("""UPDATE data_tasks SET status='done',result=?::jsonb,
                            dataset_id=coalesce(dataset_id,?),finished_at=clock_timestamp() WHERE id=?""",
                         (json.dumps(result),result.get("dataset_id"),task["id"]))
        except Exception as exc:
            conn.execute("ROLLBACK TO SAVEPOINT task_body")
            conn.execute("""UPDATE data_tasks SET status='failed',error=?,finished_at=clock_timestamp()
                            WHERE id=?""", (str(exc)[:500],task["id"]))
            logging.warning("数据任务 %s 失败 (%s)", task["id"], type(exc).__name__)
        conn.commit()
        return True
    finally:
        conn.close()


def run():
    # Separate transactions claim different rows with SKIP LOCKED.
    threading.Thread(target=consume, daemon=True).start()
    consume()


def consume():
    while True:
        try:
            if not work_once():
                time.sleep(0.5)
        except Exception:
            logging.exception("数据队列暂不可用")
            time.sleep(3)


def recent(conn, include_usage=True):
    usage = """LEFT JOIN LATERAL (
          SELECT count(*) calls, sum(total_tokens)::bigint tokens FROM model_calls
          WHERE kind=t.kind AND job_id=t.id
        ) m ON t.kind IN ('label','generate')""" if include_usage else ""
    columns = ",m.calls,m.tokens" if include_usage else ""
    return conn.execute(f"""
        WITH combined AS (
          SELECT 'label' kind,id,name,status,total,done,failed,created_at, '' AS error, 0 attempt FROM jobs
          UNION ALL SELECT 'generate',id,name,status,total,done,failed,created_at,'',0 FROM clean_jobs
          UNION ALL SELECT t.kind,t.id,t.name,
            CASE WHEN t.status='queued' AND p.attempt IS NOT NULL THEN 'running' ELSE t.status END,
            coalesce((p.progress->>'total')::bigint,0),coalesce((p.progress->>'processed')::bigint,0),
            CASE WHEN t.status='failed' THEN 1 ELSE 0 END,
            to_char(t.created_at AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS'),t.error,coalesce(p.attempt,0)
          FROM data_tasks t LEFT JOIN task_progress p ON p.task_id=t.id
        )
        SELECT t.*{columns} FROM (
          SELECT * FROM combined ORDER BY status IN ('running','queued','pausing') DESC,created_at DESC,id DESC LIMIT 100
        ) t {usage}
        ORDER BY t.status IN ('running','queued','pausing') DESC,t.created_at DESC,t.id DESC
    """).fetchall()


def retry(conn, task_id):
    task = conn.execute("""UPDATE data_tasks SET status='queued',error='',finished_at=NULL
                           WHERE id=? AND status='failed' RETURNING id""", (task_id,)).fetchone()
    if not task:
        raise ValueError("仅可重试失败的数据任务")
    conn.execute("DELETE FROM task_progress WHERE task_id=?", (task_id,))
    conn.commit()
    return {"ok": True, "id": task_id}


if __name__ == "__main__":
    run()
