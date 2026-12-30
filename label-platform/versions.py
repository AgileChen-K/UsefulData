"""Published sample snapshots. Consecutive versions share unchanged revisions."""
import json

from db import insert_id


def save_version(conn, dataset_id, note):
    dataset = conn.execute("""SELECT name FROM datasets WHERE id=? AND deleted_at=''
                              AND import_status='ready' FOR UPDATE""", (dataset_id,)).fetchone()
    if not dataset:
        raise ValueError("数据集不存在或导入未完成")
    previous = conn.execute("""SELECT id,version FROM dataset_versions WHERE dataset_id=?
                              ORDER BY version DESC LIMIT 1""", (dataset_id,)).fetchone()
    number = previous["version"] + 1 if previous else 1
    version_id = insert_id(conn, "INSERT INTO dataset_versions(dataset_id,version,note) VALUES (?,?,?)",
                           (dataset_id, number, note.strip()[:200] or "手动快照"))
    count = conn.execute("""
        WITH current_rows AS MATERIALIZED (
          SELECT s.id sample_id,to_jsonb(s) payload, r.id previous_id,r.payload previous_payload
          FROM samples s LEFT JOIN dataset_version_items i ON i.version_id=? AND i.sample_id=s.id
          LEFT JOIN sample_revisions r ON r.id=i.revision_id
          WHERE s.dataset_id=? AND s.removed=0
        ), added AS (
          INSERT INTO sample_revisions(sample_id,payload)
          SELECT sample_id,payload FROM current_rows WHERE payload IS DISTINCT FROM previous_payload
          RETURNING id,sample_id
        ), linked AS (
          INSERT INTO dataset_version_items(version_id,sample_id,revision_id)
          SELECT ?,c.sample_id,coalesce(a.id,c.previous_id) FROM current_rows c LEFT JOIN added a USING(sample_id)
          RETURNING 1
        ) SELECT count(*) FROM linked""", (previous["id"] if previous else None, dataset_id, version_id)).fetchone()[0]
    conn.execute("UPDATE dataset_versions SET sample_count=? WHERE id=?", (count, version_id))
    return dict(id=version_id, version=number, sample_count=count)


def history(conn, dataset_id):
    return conn.execute("""SELECT id,version,note,sample_count,created_at::text created_at
                           FROM dataset_versions WHERE dataset_id=? ORDER BY version DESC""", (dataset_id,)).fetchall()


def compare(conn, left, right):
    versions = conn.execute("SELECT dataset_id FROM dataset_versions WHERE id IN (?,?)", (left, right)).fetchall()
    if len(versions) != 2 or versions[0][0] != versions[1][0]:
        raise ValueError("请选择同一数据集的两个不同版本")
    return conn.execute("""SELECT count(*) FILTER(WHERE a.sample_id IS NULL) added,
                           count(*) FILTER(WHERE b.sample_id IS NULL) removed,
                           count(*) FILTER(WHERE a.revision_id<>b.revision_id) changed,
                           count(*) FILTER(WHERE a.revision_id=b.revision_id) unchanged
                           FROM (SELECT * FROM dataset_version_items WHERE version_id=?) a
                           FULL JOIN (SELECT * FROM dataset_version_items WHERE version_id=?) b USING(sample_id)""",
                        (left, right)).fetchone()


def export_rows(conn, version_id):
    last = 0
    while True:
        rows = conn.execute("""SELECT i.sample_id,r.payload FROM dataset_version_items i
                               JOIN sample_revisions r ON r.id=i.revision_id
                               WHERE i.version_id=? AND i.sample_id>? ORDER BY i.sample_id LIMIT 500""",
                            (version_id, last)).fetchall()
        if not rows:
            return
        for row in rows:
            yield (json.dumps(row["payload"],ensure_ascii=False)+"\n").encode()
        last = rows[-1]["sample_id"]
