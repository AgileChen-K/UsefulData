"""Read-only sample checks. Return identifiers, never matching personal information."""
import re

PATTERNS = {
    "email": re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,253}\.[A-Za-z]{2,63}"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "identity": re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
}


def profile(conn, dataset):
    from collections import Counter
    labels = {stage: Counter() for stage in ("input","output","joint")}
    lengths = {side: Counter() for side in ("prompt","response")}
    hits = {key: {"count":0, "ids":[]} for key in PATTERNS}
    last = total = generated = sourced = 0
    while True:
        batch = conn.execute("""SELECT id,prompt,response,input_label,output_label,joint_label,
            input_label_stale,output_label_stale,joint_label_stale,source,source_clean_record_id,gen_kind
            FROM samples WHERE dataset_id=? AND removed=0 AND id>? ORDER BY id LIMIT 500""",
                             (dataset,last)).fetchall()
        if not batch:
            break
        for row in batch:
            total += 1
            generated += bool(row["gen_kind"])
            sourced += bool(row["source"] or row["source_clean_record_id"])
            for stage, counts in labels.items():
                label = "待复核" if row[stage+"_label_stale"] else row[stage+"_label"] or "未标注"
                counts[label] += 1
            for side, counts in lengths.items():
                n = len(row[side].strip())
                bucket = "0" if not n else "1–100" if n<=100 else "101–500" if n<=500 else "501–2000" if n<=2000 else "2001+"
                counts[bucket] += 1
            for key, pattern in PATTERNS.items():
                if pattern.search(row["prompt"]) or pattern.search(row["response"]):
                    hits[key]["count"] += 1
                    if len(hits[key]["ids"]) < 20:
                        hits[key]["ids"].append(row["id"])
        last = batch[-1]["id"]
    return dict(total=total, generated=generated, sourced=sourced, labels=labels, lengths=lengths, hits=hits)


def prepare_export(conn, train, test):
    if not train or not test or train == test or conn.execute(
        "SELECT count(*) FROM datasets WHERE id=ANY(?) AND deleted_at=''", ([train,test],)
    ).fetchone()[0] != 2:
        raise ValueError("请选择两个不同的有效数据集")
    # Freeze the export before emitting the HTTP headers, including the original columns.
    conn.execute(r"""CREATE TEMP TABLE deduplicated ON COMMIT DROP AS
        WITH texts AS (
          SELECT id,dataset_id,btrim(regexp_replace(prompt,'\s+',' ','g')) q,
                 btrim(regexp_replace(response,'\s+',' ','g')) a
          FROM samples WHERE dataset_id IN (?,?) AND removed=0
        ), keep AS (
          SELECT x.id FROM texts x WHERE x.dataset_id=? AND (x.q<>'' OR x.a<>'')
            AND NOT EXISTS (SELECT 1 FROM texts y WHERE y.dataset_id=? AND x.q=y.q AND x.a=y.a)
        ) SELECT s.* FROM samples s JOIN keep USING(id)""", (train,test,train,test))
    conn.execute("CREATE INDEX ON deduplicated(id)")
