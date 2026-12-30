"""Immutable labeling inputs and comparisons of versioned results."""
import json


def model_config(model):
    # Job parameters (temperature, thinking, max_tokens) live on jobs.
    config = {key: model[key] for key in ("id", "name", "base_url", "model_id") if key in model}
    if "extra_json" in model:
        try:
            extra = json.loads(model["extra_json"], object_hook=public_params)
        except (TypeError, ValueError):
            extra = {}
        config["extra_json"] = json.dumps(extra, ensure_ascii=False)
    return config


def public_params(obj):
    sensitive = {"apikey", "authorization", "accesstoken", "password", "secret", "token"}
    return {k: v for k, v in obj.items() if k.lower().replace("_", "").replace("-", "") not in sensitive}


def migrate_snapshots(conn):
    # Capture legacy rules before the old default-set consolidation runs.
    conn.execute("""UPDATE jobs j SET rules_snapshot_json=l.rules_json
                    FROM label_sets l WHERE j.label_set_id=l.id AND j.rules_snapshot_json=''""")
    conn.execute("""UPDATE jobs SET rules_snapshot_json=(
                       SELECT rules_json FROM label_sets ORDER BY active DESC,id LIMIT 1
                    ) WHERE rules_snapshot_json=''""")
    for row in conn.execute(
        "SELECT id, model_snapshot_json FROM jobs WHERE position('api_key' in model_snapshot_json)>0"
    ).fetchall():
        try:
            models = [model_config(m) for m in json.loads(row["model_snapshot_json"])]
        except (TypeError, ValueError, KeyError):
            models = []
        conn.execute("UPDATE jobs SET model_snapshot_json=? WHERE id=?", (json.dumps(models), row["id"]))


def compare_jobs(conn, left_id, right_id):
    if not left_id or not right_id:
        raise ValueError("请选择两个任务")
    # All counts and the bounded detail page come from one database snapshot.
    sql = """
        WITH pairs AS (
          SELECT COALESCE(a.sample_id,b.sample_id) sample_id, COALESCE(a.stage,b.stage) stage,
                 a.label left_label, b.label right_label, a.status left_status, b.status right_status,
                 (a.manual=1 OR b.manual=1) AS manual,
                 CASE WHEN a.id IS NULL THEN 'right_only'
                      WHEN b.id IS NULL THEN 'left_only'
                      WHEN a.text_version<>b.text_version THEN 'version_changed'
                      WHEN ja.dimension IS DISTINCT FROM jb.dimension THEN 'dimension_changed'
                      WHEN a.status='failed' AND b.status='failed' THEN 'both_failed'
                      WHEN a.status='failed' OR b.status='failed' THEN 'one_failed'
                      WHEN a.status<>'ok' OR b.status<>'ok' OR a.label='' OR b.label='' THEN 'invalid'
                      WHEN a.label=b.label THEN 'same' ELSE 'changed' END AS reason
          FROM (SELECT * FROM results WHERE job_id=?) a
          FULL JOIN (SELECT * FROM results WHERE job_id=?) b USING(sample_id,stage)
          LEFT JOIN job_samples ja ON ja.job_id=a.job_id AND ja.sample_id=a.sample_id
          LEFT JOIN job_samples jb ON jb.job_id=b.job_id AND jb.sample_id=b.sample_id
        )
        SELECT reason, count(*) n, count(*) FILTER (WHERE manual) manual_count,
          CASE WHEN reason='changed' THEN (
            SELECT json_agg(d) FROM (
              SELECT * FROM pairs WHERE reason='changed' ORDER BY sample_id,stage LIMIT 500
            ) d
          ) END diffs
        FROM pairs GROUP BY reason"""
    counts = dict.fromkeys(("same", "changed", "version_changed", "dimension_changed", "one_failed", "both_failed",
                            "invalid", "left_only", "right_only", "manual"), 0)
    diffs = []
    for row in conn.execute(sql, (left_id, right_id)).fetchall():
        counts[row["reason"]] = row["n"]
        if row["reason"] in ("same", "changed"):
            counts["manual"] += row["manual_count"]
        if row["diffs"]:
            diffs = row["diffs"]
    total = counts["same"] + counts["changed"]
    configs = conn.execute("""SELECT prompt_snapshot_json, rules_snapshot_json, model_ids_json,
                                    temperature, max_tokens, enable_thinking, judge_mode
                             FROM jobs WHERE id IN (?,?)""", (left_id, right_id)).fetchall()
    changes = []
    if len(configs) == 2:
        for key in configs[0]:
            a, b = (row[key] for row in configs)
            if key.endswith("_json") and a and b:
                a, b = json.loads(a), json.loads(b)
            if a != b:
                changes.append(key)
    return dict(counts, config_changes=changes, left_id=left_id, right_id=right_id, compared=total, diffs=diffs,
                same_rate=round(counts["same"] * 100 / total, 1) if total else 0)


def check_datasets(conn, train, test):
    """Report repeated inputs/pairs and inconsistent labels without returning text."""
    ids = [train, test] if test else [train]
    if not train or train == test or conn.execute(
        "SELECT count(*) FROM datasets WHERE id=ANY(?) AND deleted_at=''", (ids,)
    ).fetchone()[0] != len(ids):
        raise ValueError("请选择有效且不同的数据集")
    rows = conn.execute(r"""
        WITH texts AS (
          SELECT s.*, btrim(regexp_replace(prompt, '\s+', ' ', 'g')) AS q,
                      btrim(regexp_replace(response, '\s+', ' ', 'g')) AS a
          FROM samples s WHERE dataset_id=ANY(?) AND removed=0
        ), parts AS (
          SELECT id, dataset_id, dimension, text_version, p.*
          FROM texts CROSS JOIN LATERAL (VALUES
            ('input', q, '', CASE WHEN input_label_stale=0 THEN input_label END),
            ('output', '', a, CASE WHEN output_label_stale=0 THEN output_label END),
            ('qr', q, a, CASE WHEN joint_label_stale=0 THEN joint_label END)
          ) p(stage,x,y,original)
          WHERE (stage='output' OR q<>'') AND (stage='input' OR a<>'')
        ), labels AS (
          SELECT id,stage,original AS label FROM parts WHERE original<>''
          UNION ALL
          SELECT p.id,p.stage,r.gold_label FROM parts p JOIN results r
            ON r.sample_id=p.id AND r.stage=p.stage AND r.text_version=p.text_version
            JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=p.id
          WHERE r.gold_label<>'' AND js.dimension=p.dimension
        ), issues AS (
          SELECT 'overlap' kind, stage, '' dimension,
                 min(id) FILTER (WHERE dataset_id=?) first_id,
                 min(id) FILTER (WHERE dataset_id=?) second_id, NULL::text[] labels
          FROM parts WHERE stage IN ('input','qr')
          GROUP BY stage,x,y HAVING count(DISTINCT dataset_id)>1
          UNION ALL
          SELECT 'conflict',stage,dimension,
                 (array_agg(id ORDER BY label,id))[1], (array_agg(id ORDER BY label DESC,id))[1],
                 array_agg(DISTINCT label ORDER BY label)
          FROM parts JOIN labels USING(id,stage)
          GROUP BY stage,dimension,x,y HAVING count(DISTINCT label)>1
        )
        SELECT * FROM (
          SELECT *, count(*) OVER (PARTITION BY kind,stage) AS total,
                 row_number() OVER (PARTITION BY kind,stage ORDER BY first_id,second_id) AS seq
          FROM issues
        ) ranked WHERE seq<=50 ORDER BY kind,stage,seq
    """, (ids, train, test)).fetchall()
    totals = {"overlap": {}, "conflict": {}}
    for row in rows:
        totals[row["kind"]][row["stage"]] = row["total"]
    return {"totals": totals, "examples": rows}
