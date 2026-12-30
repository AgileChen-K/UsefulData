# -*- coding: utf-8 -*-
"""训练金标：模型结果先是候选标签，按维度和等级抽检达标后才确认为金标。"""
from __future__ import annotations

from db import Connection

DEFAULT_COUNT = 20
DEFAULT_THRESHOLD = 95
MIN_CHECK = 10

DIM_SQL = "COALESCE(js.dimension, s.dimension)"
# 样本仍在库、且结果对应的就是当前正文
CURRENT_FROM = """FROM results r
           JOIN samples s ON s.id=r.sample_id AND s.removed=0 AND s.text_version=r.text_version
           LEFT JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=r.sample_id"""
CANDIDATE_SQL = "r.status='ok' AND r.label<>'' AND r.label<>'relabel'"

STAGE_LABELS = (("input", "input_label"), ("output", "output_label"), ("qr", "joint_label"))


def effective_label_sql(column: str, alias: str = "s") -> str:
    """待复核的原标签不参与比较，按空处理。"""
    return f"CASE WHEN {alias}.{column}_stale=1 THEN '' ELSE {alias}.{column} END"


def stale_pending_sql(stage: str, alias: str = "s") -> str:
    """某一侧标签待复核，且当前正文还没有确认过的金标。"""
    column = dict(STAGE_LABELS)[stage]
    return (
        f"({alias}.{column}_stale=1 AND NOT EXISTS (SELECT 1 FROM results g"
        f" WHERE g.sample_id={alias}.id AND g.stage='{stage}' AND g.gold_label<>''"
        f" AND g.text_version={alias}.text_version))"
    )


def stale_scope_sql(modes: list[str], alias: str = "s") -> str:
    """任务范围对应的待复核条件。只打一侧时看那一侧，其他情况看任意一侧。"""
    single = len(modes) == 1 and modes[0] in ("input", "output")
    stages = modes if single else ["input", "output", "qr"]
    return "(" + " OR ".join(stale_pending_sql(stage, alias) for stage in stages) + ")"


def gold_overview(conn: Connection, job_id: int) -> dict:
    groups: dict[tuple[str, str], dict] = {}

    def group(dimension: str, label: str) -> dict:
        return groups.setdefault(
            (dimension, label),
            {
                "dimension": dimension, "label": label, "total": 0, "confirmed": 0, "manual": 0,
                "drawn": 0, "passed": 0, "failed": 0, "confirmed_at": "",
            },
        )

    for row in conn.execute(
        f"""SELECT {DIM_SQL} AS dimension, r.label, COUNT(*) AS total,
                  SUM(CASE WHEN r.gold_label<>'' THEN 1 ELSE 0 END) AS confirmed,
                  SUM(CASE WHEN r.manual=1 THEN 1 ELSE 0 END) AS manual
           {CURRENT_FROM}
           WHERE r.job_id=? AND {CANDIDATE_SQL}
           GROUP BY 1, 2""",
        (job_id,),
    ).fetchall():
        group(row["dimension"], row["label"]).update(
            total=int(row["total"] or 0), confirmed=int(row["confirmed"] or 0), manual=int(row["manual"] or 0)
        )
    for row in conn.execute(
        f"""SELECT c.dimension, c.label, COUNT(*) AS drawn,
                  SUM(CASE WHEN c.verdict='pass' THEN 1 ELSE 0 END) AS passed,
                  SUM(CASE WHEN c.verdict='fail' THEN 1 ELSE 0 END) AS failed
           {CURRENT_FROM}
           JOIN gold_checks c ON c.job_id=r.job_id AND c.sample_id=r.sample_id AND c.stage=r.stage
           WHERE r.job_id=?
           GROUP BY 1, 2""",
        (job_id,),
    ).fetchall():
        group(row["dimension"], row["label"]).update(
            drawn=int(row["drawn"] or 0), passed=int(row["passed"] or 0), failed=int(row["failed"] or 0)
        )
    for row in conn.execute(
        "SELECT dimension, label, MAX(created_at) AS at FROM gold_confirms WHERE job_id=? GROUP BY 1, 2", (job_id,)
    ).fetchall():
        if (row["dimension"], row["label"]) in groups:
            groups[(row["dimension"], row["label"])]["confirmed_at"] = row["at"]
    items = []
    for key in sorted(groups):
        item = groups[key]
        item["waiting"] = item["total"] - item["confirmed"]
        item["checked"] = item["passed"] + item["failed"]
        item["pending"] = item["drawn"] - item["checked"]
        item["need"] = min(MIN_CHECK, item["waiting"])
        item["rate"] = round(item["passed"] * 100 / item["checked"], 1) if item["checked"] else 0
        items.append(item)
    summary = conn.execute(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN r.status='conflict' THEN 1 ELSE 0 END) AS conflict,
                  SUM(CASE WHEN r.status='failed' THEN 1 ELSE 0 END) AS failed,
                  SUM(CASE WHEN r.status='dimension_mismatch' THEN 1 ELSE 0 END) AS relabel,
                  SUM(CASE WHEN r.text_version<>s.text_version THEN 1 ELSE 0 END) AS outdated
           FROM results r JOIN samples s ON s.id=r.sample_id AND s.removed=0
           WHERE r.job_id=?""",
        (job_id,),
    ).fetchone()
    return {
        "job_id": job_id,
        "groups": items,
        "summary": {
            "total": int(summary["total"] or 0),
            "candidates": sum(item["total"] for item in items),
            "confirmed": sum(item["confirmed"] for item in items),
            "waiting": sum(item["waiting"] for item in items),
            "conflict": int(summary["conflict"] or 0),
            "failed": int(summary["failed"] or 0),
            "relabel": int(summary["relabel"] or 0),
            "outdated": int(summary["outdated"] or 0),
        },
        "default_count": DEFAULT_COUNT,
        "default_threshold": DEFAULT_THRESHOLD,
        "min_check": MIN_CHECK,
    }


def gold_check_items(conn: Connection, job_id: int, dimension: str, label: str) -> dict:
    rows = conn.execute(
        f"""SELECT c.sample_id, c.stage, c.verdict, c.label AS check_label, r.label, r.sub, r.quote, r.raw,
                  s.sample_key, s.prompt, s.response, {DIM_SQL} AS dimension
           {CURRENT_FROM}
           JOIN gold_checks c ON c.job_id=r.job_id AND c.sample_id=r.sample_id AND c.stage=r.stage
           WHERE r.job_id=? AND c.dimension=? AND c.label=?
           ORDER BY CASE WHEN c.verdict='' THEN 0 ELSE 1 END, c.id
           LIMIT 500""",
        (job_id, dimension, label),
    ).fetchall()
    return {"job_id": job_id, "dimension": dimension, "label": label, "items": [dict(row) for row in rows]}


def draw_checks(conn: Connection, job_id: int, count: int, stamp: str, dimension: str = "", label: str = "") -> int:
    """随机抽检，把每组的抽检数补到 count 条。"""
    count = max(1, min(int(count or DEFAULT_COUNT), 500))
    scope, args = "", []
    if dimension:
        scope, args = f" AND {DIM_SQL}=? AND r.label=?", [dimension, label]
    row = conn.execute(
        f"""WITH drawn AS (
              SELECT c.dimension, c.label, COUNT(*) AS n
              {CURRENT_FROM}
              JOIN gold_checks c ON c.job_id=r.job_id AND c.sample_id=r.sample_id AND c.stage=r.stage
              WHERE r.job_id=? GROUP BY 1, 2
            ), pool AS (
              SELECT r.sample_id, r.stage, {DIM_SQL} AS dimension, r.label,
                     ROW_NUMBER() OVER (PARTITION BY {DIM_SQL}, r.label ORDER BY random()) AS rn
              {CURRENT_FROM}
              WHERE r.job_id=? AND {CANDIDATE_SQL} AND r.gold_label=''
                AND NOT EXISTS (SELECT 1 FROM gold_checks c WHERE c.job_id=r.job_id AND c.sample_id=r.sample_id AND c.stage=r.stage)
                {scope}
            ), added AS (
              INSERT INTO gold_checks(job_id, sample_id, stage, dimension, label, verdict, created_at)
              SELECT ?, p.sample_id, p.stage, p.dimension, p.label, '', ?
              FROM pool p LEFT JOIN drawn d ON d.dimension=p.dimension AND d.label=p.label
              WHERE p.rn <= ? - COALESCE(d.n, 0)
              ON CONFLICT (job_id, sample_id, stage) DO NOTHING
              RETURNING 1
            )
            SELECT COUNT(*) AS n FROM added""",
        [job_id, job_id, *args, job_id, stamp, count],
    ).fetchone()
    return int(row["n"] or 0)


def confirm_blocked(item: dict, threshold: float) -> str:
    if not item["waiting"]:
        return "没有待确认的标签"
    if item["pending"]:
        return f"还有 {item['pending']} 条抽检没看"
    if item["checked"] < item["need"]:
        return f"至少抽检 {item['need']} 条"
    if item["rate"] < threshold:
        return f"抽检正确率 {item['rate']}%，低于 {threshold:g}%"
    return ""


def confirm_groups(conn: Connection, job_id: int, threshold: float, stamp: str, dimension: str = "", label: str = "") -> dict:
    threshold = float(threshold or DEFAULT_THRESHOLD)
    if not 80 <= threshold <= 100:
        raise ValueError("达标线需要在 80% 到 100% 之间")
    groups = gold_overview(conn, job_id)["groups"]
    if dimension:
        groups = [item for item in groups if item["dimension"] == dimension and item["label"] == label]
        if not groups:
            raise ValueError("没有找到这组标签")
        blocked = confirm_blocked(groups[0], threshold)
        if blocked:
            raise ValueError(blocked)
    confirmed = done = 0
    for item in groups:
        if confirm_blocked(item, threshold):
            continue
        row = conn.execute(
            f"""WITH changed AS (
                  UPDATE results t SET gold_label=t.label
                  WHERE t.id IN (
                    SELECT r.id {CURRENT_FROM}
                    WHERE r.job_id=? AND {CANDIDATE_SQL} AND r.gold_label='' AND {DIM_SQL}=? AND r.label=?
                  )
                  RETURNING 1
                )
                SELECT COUNT(*) AS n FROM changed""",
            (job_id, item["dimension"], item["label"]),
        ).fetchone()
        conn.execute(
            """INSERT INTO gold_confirms(job_id, dimension, label, checked, passed, threshold, count, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_id, item["dimension"], item["label"], item["checked"], item["passed"], threshold, int(row["n"] or 0), stamp),
        )
        confirmed += int(row["n"] or 0)
        done += 1
    if not done:
        raise ValueError("还没有达标的分组，先完成抽检")
    return {"groups": done, "confirmed": confirmed}


def revoke_group(conn: Connection, job_id: int, dimension: str, label: str) -> int:
    """撤回抽检确认，人工逐条定的标签保留。"""
    row = conn.execute(
        f"""WITH changed AS (
              UPDATE results t SET gold_label=''
              WHERE t.id IN (
                SELECT r.id {CURRENT_FROM}
                WHERE r.job_id=? AND r.manual=0 AND r.gold_label<>'' AND {DIM_SQL}=? AND r.label=?
              )
              RETURNING 1
            )
            SELECT COUNT(*) AS n FROM changed""",
        (job_id, dimension, label),
    ).fetchone()
    conn.execute("DELETE FROM gold_confirms WHERE job_id=? AND dimension=? AND label=?", (job_id, dimension, label))
    if not int(row["n"] or 0):
        raise ValueError("这组没有可撤回的金标")
    return int(row["n"])


def gold_action(conn: Connection, job_id: int, body: dict, stamp: str) -> dict:
    job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("任务不存在")
    if job["status"] in ("queued", "running", "pausing"):
        raise ValueError("任务尚未结束，完成后再确认金标")
    action = body.get("action") or ""
    dimension, label = str(body.get("dimension") or ""), str(body.get("label") or "")
    if action == "draw":
        payload = {"drawn": draw_checks(conn, job_id, int(body.get("count") or DEFAULT_COUNT), stamp, dimension, label)}
        if not payload["drawn"]:
            raise ValueError("没有可继续抽检的标签")
    elif action == "pass":
        row = conn.execute(
            """UPDATE gold_checks SET verdict='pass'
               WHERE job_id=? AND sample_id=? AND stage=? AND verdict<>'fail' RETURNING id""",
            (job_id, int(body.get("sample_id") or 0), str(body.get("stage") or "")),
        ).fetchone()
        if not row:
            raise ValueError("这条不在抽检范围，或标签已被改过")
        payload = {}
    elif action == "confirm":
        payload = confirm_groups(conn, job_id, float(body.get("threshold") or DEFAULT_THRESHOLD), stamp, dimension, label)
    elif action == "revoke":
        payload = {"revoked": revoke_group(conn, job_id, dimension, label)}
    else:
        raise ValueError("金标操作无效")
    conn.execute("UPDATE jobs SET stats_json='', gold_json='' WHERE id=?", (job_id,))
    conn.commit()
    return {"ok": True, **payload}


def mark_manual_check(conn: Connection, job_id: int, sample_id: int, stage: str, label: str) -> None:
    conn.execute(
        """UPDATE gold_checks SET verdict=CASE WHEN label=? THEN 'pass' ELSE 'fail' END
           WHERE job_id=? AND sample_id=? AND stage=?""",
        (label, job_id, sample_id, stage),
    )


def reset_check(conn: Connection, job_id: int, sample_id: int, stage: str) -> None:
    conn.execute(
        "UPDATE gold_checks SET verdict='' WHERE job_id=? AND sample_id=? AND stage=?", (job_id, sample_id, stage)
    )


def drop_check(conn: Connection, job_id: int, sample_id: int, stage: str = "") -> None:
    conn.execute(
        "DELETE FROM gold_checks WHERE job_id=? AND sample_id=? AND (?='' OR stage=?)", (job_id, sample_id, stage, stage)
    )
