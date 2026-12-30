# -*- coding: utf-8 -*-
"""Quality review and publish helpers for cleaned datasets."""
from __future__ import annotations

import hashlib
import versions
import json


from generate import create_generation_job, is_bad_text, looks_copied, norm
from clean import (
    apply_dialog_cleanup,
    is_garbled_text,
    parse_scan,
    scan_dataset,
    side_has_leading_punct,
    side_has_mixed_dialog,
    provenance_fields,
    sync_label_samples,
)
from db import Connection, insert_id

COMPARE_CACHE: dict[int, dict] = {}
LENGTH_BUCKETS = ("空", "1-20", "21-50", "51-100", "101-200", "201-500", "500+")

FINDING_TEXT = {
    "blank": "空白",
    "short": "短文本",
    "dup_pair": "问答重复",
    "dup_prompt": "输入重复",
    "dup_response": "输出重复",
    "cross_role": "跨角色重复",
    "copied_pair": "复制问答",
    "meaningless": "无意义文本",
    "leading_punct": "开头标点",
    "mixed_dialog": "问答标记混杂",
    "garbled": "编码损坏",
    "generated_fail": "生成失败",
}
# 同一输入配不同输出（或反过来）是正常数据，不自动改写
DUP_TYPES = ("dup_pair", "dup_prompt", "dup_response")
DROPPED_SQL = "('excluded', 'rejected')"


def text_hash(prompt: str, response: str) -> str:
    return hashlib.md5(f"{prompt}\x1f{response}".encode("utf-8", "replace")).hexdigest()


def now_fallback(conn: Connection) -> str:
    row = conn.execute("SELECT TO_CHAR(NOW(), 'YYYY-MM-DD HH24:MI:SS') AS ts").fetchone()
    return row["ts"] if row else ""


def latest_items(conn: Connection, dataset_id: int) -> dict[int, dict]:
    rows = conn.execute(
        """SELECT DISTINCT ON (record_id) *
           FROM clean_items
           WHERE dataset_id=?
           ORDER BY record_id, id DESC""",
        (dataset_id,),
    ).fetchall()
    return {int(row["record_id"]): dict(row) for row in rows}


def effective_text(record: dict, item: dict | None) -> tuple[str, str]:
    prompt = record.get("final_prompt") or record.get("prompt") or ""
    response = record.get("final_response") or record.get("response") or ""
    status = record.get("review_status") or ""
    if status in ("approved", "edited"):
        return prompt, response
    if item and item.get("status") == "ok" and status != "rejected":
        if item.get("kind") == "prompt":
            prompt = item.get("prompt_text") or prompt
        elif item.get("kind") == "response":
            response = item.get("response_text") or response
        elif item.get("kind") == "pair":
            prompt = item.get("prompt_text") or prompt
            response = item.get("response_text") or response
    return prompt, response


def mark_dataset_changed(conn: Connection, dataset_id: int) -> None:
    dataset = conn.execute("SELECT clean_status FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if dataset and dataset["clean_status"] == "published":
        conn.execute("UPDATE datasets SET clean_status='stale' WHERE id=?", (dataset_id,))
    elif dataset and dataset["clean_status"] in ("scanned", "generating"):
        conn.execute("UPDATE datasets SET clean_status='reviewing' WHERE id=?", (dataset_id,))
    invalidate_publish_audit(conn, dataset_id)
    from clean import invalidate_dataset_cache

    invalidate_dataset_cache(conn, dataset_id)


def preserve_import_findings(scan: dict, previous: dict | None = None) -> dict:
    previous = previous or {}
    if previous.get("import_findings") and not scan.get("import_findings"):
        scan["import_findings"] = previous["import_findings"]
    return scan


def invalidate_publish_audit(conn: Connection, dataset_id: int) -> None:
    row = conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    scan = parse_scan((row or {}).get("scan_json") or "")
    scan["audit_passed"] = 0
    scan["needs_audit"] = 1
    conn.execute(
        "UPDATE datasets SET scan_json=? WHERE id=?",
        (json.dumps(scan, ensure_ascii=False), dataset_id),
    )


def count_original_findings(conn: Connection, dataset_id: int) -> dict:
    from clean import dataset_pages

    counts = {key: 0 for key in FINDING_TEXT}
    conn.execute("""CREATE TEMP TABLE original_sides(
        p text COLLATE "C", r text COLLATE "C") ON COMMIT DROP""")
    for page in dataset_pages(conn,"clean_records","prompt,response",dataset_id):
        sides = []
        for record in page:
            prompt, response = record["prompt"], record["response"]
            if not prompt.strip() or not response.strip():
                counts["blank"] += 1
            for text in (prompt, response):
                issue = inspect_side_finding(text)
                if issue and issue[0] != "blank":
                    counts[issue[0]] += 1
            if prompt.strip() and response.strip() and looks_copied(prompt,response):
                counts["copied_pair"] += 1
            sides.append((norm(prompt),norm(response)))
        conn.insert_many("INSERT INTO original_sides VALUES (?, ?)",sides)
    conn.execute("ANALYZE original_sides")
    counts.update(conn.execute("""
        WITH prompts AS (SELECT p AS k,count(*) n FROM original_sides WHERE p<>'' GROUP BY p),
             responses AS (SELECT r AS k,count(*) n FROM original_sides WHERE r<>'' GROUP BY r)
        SELECT coalesce(sum(a.n-1),0)::bigint dup_prompt,
               coalesce(sum(b.n-1),0)::bigint dup_response,
               count(*) FILTER(WHERE a.n IS NOT NULL AND b.n IS NOT NULL) cross_role
        FROM prompts a FULL JOIN responses b USING(k)""").fetchone())
    conn.execute("DROP TABLE pg_temp.original_sides")
    counts["total"] = sum(counts.values())
    return counts


def ensure_import_findings(conn: Connection, dataset_id: int) -> dict:
    row = conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    scan = parse_scan((row or {}).get("scan_json") or "")
    current = scan.get("import_findings")
    if isinstance(current, dict) and current.get("total") is not None:
        return current
    generated = conn.execute("SELECT COUNT(*) FROM clean_items WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
    if not generated and scan.get("findings") is not None and not scan.get("needs_audit"):
        counts = {key: int(scan.get(key) or 0) for key in FINDING_TEXT}
        counts["total"] = int(scan.get("findings") or sum(counts.values()))
    else:
        counts = count_original_findings(conn, dataset_id)
    scan["import_findings"] = counts
    conn.execute(
        "UPDATE datasets SET scan_json=? WHERE id=?",
        (json.dumps(scan, ensure_ascii=False), dataset_id),
    )
    conn.commit()
    return counts


def finding_progress(conn: Connection, dataset_id: int) -> dict:
    imported = ensure_import_findings(conn, dataset_id)
    remaining_rows = conn.execute(
        """SELECT finding_type, COUNT(*) AS n
           FROM quality_findings
           WHERE dataset_id=? AND status IN ('open', 'regen')
           GROUP BY finding_type""",
        (dataset_id,),
    ).fetchall()
    remaining = {key: 0 for key in FINDING_TEXT}
    for row in remaining_rows:
        remaining[row["finding_type"]] = int(row["n"] or 0)
    rows = []
    import_total = int(imported.get("total") or 0)
    remaining_total = 0
    processed_total = 0
    for key, text in FINDING_TEXT.items():
        start = int(imported.get(key) or 0)
        left = int(remaining.get(key) or 0)
        done = max(0, start - left)
        if not start and not left:
            continue
        remaining_total += left
        processed_total += done
        rows.append({
            "type": key,
            "text": text,
            "imported": start,
            "processed": done,
            "remaining": left,
        })
    return {
        "imported": import_total,
        "processed": processed_total,
        "remaining": remaining_total,
        "rows": rows,
    }


def inspect_side_finding(text: str) -> tuple[str, str] | None:
    value = (text or "").strip()
    if not value:
        return "blank", "空白"
    if side_has_mixed_dialog(value):
        return "mixed_dialog", "正文中残留 Query / Response / SEP 问答标记"
    if is_garbled_text(value):
        return "garbled", value[:180]
    if is_bad_text(value):
        return "meaningless", value[:180]
    if side_has_leading_punct(value):
        return "leading_punct", value[:180]
    if len(value) < 6:
        return "short", value[:180]
    return None


def merge_audit_into_scan(conn: Connection, dataset_id: int, audit: dict) -> dict:
    row = conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    previous = parse_scan((row or {}).get("scan_json") or "")
    scan = dict(previous)
    preserve_import_findings(scan, previous)
    scan["findings"] = int(audit.get("findings") or 0)
    scan["pending_review"] = 0
    scan["generated_fail"] = int(audit.get("failed_generation") or 0)
    scan["incomplete"] = int(audit.get("incomplete") or 0)
    scan["audit_passed"] = 1 if audit.get("audit_passed") else 0
    scan["needs_audit"] = 0
    for key in FINDING_TEXT:
        scan[key] = 0
    for key, value in (audit.get("counts") or {}).items():
        scan[key] = int(value or 0)
    conn.execute(
        "UPDATE datasets SET scan_json=? WHERE id=?",
        (json.dumps(scan, ensure_ascii=False), dataset_id),
    )
    return scan


def stage_audit(conn, dataset_id, progress):
    """Keep only one page of source and generated texts in the worker."""
    from clean import dataset_pages, set_progress

    conn.execute("""CREATE TEMP TABLE audit_rows (
        id integer PRIMARY KEY, sample_key text, prompt text, response text,
        p text COLLATE "C", r text COLLATE "C", digest text
    ) ON COMMIT DROP""")
    conn.execute("""CREATE TEMP TABLE audit_issues (
        record_id integer, finding_type text, side text, detail text, issue_order bigserial
    ) ON COMMIT DROP""")
    condition = f"AND COALESCE(review_status,'') NOT IN {DROPPED_SQL}"
    total = conn.execute("SELECT count(*) FROM clean_records WHERE dataset_id=? "+condition,
                         (dataset_id,)).fetchone()[0]
    processed = incomplete = failed = 0
    set_progress(progress, "audit", 0, total)
    for page in dataset_pages(conn, "clean_records",
            "sample_key,prompt,response,final_prompt,final_response,review_status", dataset_id, condition):
        items = {row["record_id"]: row for row in conn.execute("""
            SELECT DISTINCT ON (record_id) record_id,kind,status,error,prompt_text,response_text
            FROM clean_items WHERE dataset_id=? AND record_id=ANY(?)
            ORDER BY record_id,id DESC""", (dataset_id,[row["id"] for row in page])).fetchall()}
        texts, issues = [], []
        for record in page:
            rid = record["id"]
            item = items.get(rid)
            prompt, response = effective_text(record, item)
            texts.append((rid,record["sample_key"] or "",prompt,response,
                          norm(prompt),norm(response),text_hash(prompt,response)))
            if item and item["status"] == "fail":
                failed += 1
                issues.append((rid,"generated_fail",item["kind"] or "",item["error"] or "生成失败"))
            left, right = prompt.strip(), response.strip()
            if not left or not right:
                incomplete += 1
                if not left and not right:
                    issues.append((rid,"blank","pair","输入和输出都为空"))
                elif not left:
                    issues.append((rid,"blank","prompt","输入为空"))
                else:
                    issues.append((rid,"blank","response","输出为空"))
            for side, text in (("prompt", prompt), ("response", response)):
                issue = inspect_side_finding(text)
                if issue and issue[0] != "blank":
                    issues.append((rid,issue[0],side,issue[1]))
            if left and right and looks_copied(prompt,response):
                issues.append((rid,"copied_pair","pair","输入和输出高度相似"))
        conn.insert_many("INSERT INTO audit_rows VALUES (?, ?, ?, ?, ?, ?, ?)", texts)
        if issues:
            conn.insert_many("INSERT INTO audit_issues VALUES (?, ?, ?, ?)", issues)
        processed += len(page)
        set_progress(progress, "audit", processed, total)
    return incomplete, failed


def finish_audit_findings(conn, dataset_id, stamp):
    # Full normalized strings, not prefixes. Sorts may spill to PostgreSQL temp files.
    conn.execute("ANALYZE audit_rows")
    conn.execute("""INSERT INTO audit_issues
        WITH ranked AS (
            SELECT id,p,r,min(id) OVER (PARTITION BY p,r) AS pair_id,
                   min(id) OVER (PARTITION BY p) AS prompt_id,
                   min(id) OVER (PARTITION BY r) AS response_id
            FROM audit_rows
        )
        SELECT t.id,x.kind,x.side,'与 '||coalesce(nullif(first_row.sample_key,''),first_row.id::text)||x.reason
        FROM ranked t CROSS JOIN LATERAL (VALUES
          ('dup_pair','pair',pair_id,' 问答都相同',p<>'' AND r<>''),
          ('dup_prompt','prompt',prompt_id,' 重复',p<>'' AND (r='' OR pair_id=id)),
          ('dup_response','response',response_id,' 重复',r<>'' AND (p='' OR pair_id=id))
        ) x(kind,side,first_id,reason,eligible)
        JOIN audit_rows first_row ON first_row.id=x.first_id
        WHERE x.eligible AND t.id<>x.first_id""")
    conn.execute("""INSERT INTO audit_issues
        SELECT min(id),'cross_role','pair','同一文本同时出现在输入和输出中'
        FROM audit_rows WHERE p<>'' AND p IN (SELECT r FROM audit_rows WHERE r<>'') GROUP BY p""")
    conn.execute("""CREATE TEMP TABLE audit_kept ON COMMIT DROP AS
        SELECT DISTINCT record_id,finding_type,side,text_hash FROM quality_findings
        WHERE dataset_id=? AND status='kept'""", (dataset_id,))
    conn.execute("DELETE FROM quality_findings WHERE dataset_id=?", (dataset_id,))
    conn.execute("""INSERT INTO quality_findings
        (dataset_id,record_id,sample_key,finding_type,side,detail,status,text_hash,created_at)
        SELECT ?,i.record_id,t.sample_key,i.finding_type,i.side,i.detail,
               CASE WHEN k.record_id IS NULL THEN 'open' ELSE 'kept' END,t.digest,?
        FROM audit_issues i JOIN audit_rows t ON t.id=i.record_id
        LEFT JOIN audit_kept k ON k.record_id=i.record_id AND k.finding_type=i.finding_type
          AND k.side=i.side AND k.text_hash=t.digest ORDER BY i.issue_order""", (dataset_id,stamp))
    return {row["finding_type"]:row["n"] for row in conn.execute("""
        SELECT finding_type,count(*) n FROM quality_findings
        WHERE dataset_id=? AND status='open' GROUP BY finding_type""", (dataset_id,)).fetchall()}


def run_quality_audit(
    conn: Connection,
    dataset_id: int,
    now_text: str,
    progress: dict | None = None,
    cleanup: bool = True,
) -> dict:
    dataset = conn.execute(
        "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    cleaned = 0
    if cleanup:
        cleanup_stats = apply_dialog_cleanup(conn, dataset_id)
        cleaned = int(cleanup_stats.get("cleaned") or 0)
        if cleaned:
            previous = parse_scan(dataset.get("scan_json") or "")
            scan = scan_dataset(
                conn,
                dataset_id,
                rejected=int(previous.get("rejected") or 0),
                now_text=now_text,
                progress=progress,
            )
            return {
                "dataset_id": dataset_id,
                "pending_review": int(scan.get("pending_review") or 0),
                "failed_generation": int(scan.get("generated_fail") or 0),
                "findings": int(scan.get("findings") or 0),
                "cleaned": cleaned,
                "counts": {key: int(scan.get(key) or 0) for key in FINDING_TEXT},
                "scan": scan,
            }
    incomplete, failed_generation = stage_audit(conn, dataset_id, progress)
    counts = finish_audit_findings(conn, dataset_id, now_text or now_fallback(conn))
    pending_generation = conn.execute(
        "SELECT COUNT(*) FROM clean_items WHERE dataset_id=? AND status='pending'",
        (dataset_id,),
    ).fetchone()[0]
    open_findings = sum(counts.values())
    audit_passed = open_findings == 0 and incomplete == 0 and int(pending_generation or 0) == 0
    if audit_passed:
        conn.execute("""UPDATE clean_records r SET final_prompt=t.prompt, final_response=t.response,
            review_status=CASE WHEN r.review_status='edited' THEN 'edited' ELSE 'approved' END
            FROM audit_rows t WHERE t.id=r.id AND (r.final_prompt IS DISTINCT FROM t.prompt
              OR r.final_response IS DISTINCT FROM t.response OR r.review_status NOT IN ('approved','edited'))""")
    conn.execute("DROP TABLE pg_temp.audit_rows, pg_temp.audit_issues, pg_temp.audit_kept")
    current = conn.execute("SELECT clean_status FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if current and (current.get("clean_status") or "") in ("scanned", "generating"):
        conn.execute("UPDATE datasets SET clean_status='reviewing' WHERE id=?", (dataset_id,))
    result = {
        "dataset_id": dataset_id,
        "pending_review": 0,
        "failed_generation": failed_generation,
        "findings": open_findings,
        "incomplete": incomplete,
        "audit_passed": audit_passed,
        "cleaned": cleaned,
        "counts": dict(counts),
    }
    result["scan"] = merge_audit_into_scan(conn, dataset_id, result)
    from clean import invalidate_dataset_cache, schedule_compare

    invalidate_dataset_cache(conn, dataset_id)
    conn.commit()
    if isinstance(conn, Connection):
        schedule_compare(dataset_id)
    return result


def latest_item_cte() -> str:
    return """
        WITH latest AS (
            SELECT DISTINCT ON (record_id) *
            FROM clean_items
            WHERE dataset_id=?
            ORDER BY record_id, id DESC
        )
    """


def review_queue_filter(queue: str) -> str:
    if queue == "pending":
        return "i.status='ok' AND COALESCE(r.review_status,'') IN ('', 'pending')"
    if queue == "failed":
        return "i.status='fail'"
    if queue == "approved":
        return "COALESCE(r.review_status,'') IN ('approved', 'edited')"
    if queue == "excluded":
        return f"COALESCE(r.review_status,'') IN {DROPPED_SQL}"
    return "FALSE"


def unresolved_finding_filter() -> str:
    return """
        f.dataset_id=?
        AND (
          f.status='open'
          OR (
            f.status='regen'
            AND COALESCE(i.status, '') NOT IN ('ok', 'fail')
          )
        )
    """


def unresolved_finding_count(conn: Connection, dataset_id: int) -> int:
    return int(
        conn.execute(
            f"""{latest_item_cte()}
                SELECT COUNT(*)
                FROM quality_findings f
                LEFT JOIN latest i ON i.record_id=f.record_id
                WHERE {unresolved_finding_filter()}""",
            (dataset_id, dataset_id),
        ).fetchone()[0]
        or 0
    )


def pending_review_count(conn: Connection, dataset_id: int) -> int:
    return int(
        conn.execute(
            f"""{latest_item_cte()}
                SELECT COUNT(*)
                FROM clean_records r
                JOIN latest i ON i.record_id=r.id
                WHERE r.dataset_id=? AND {review_queue_filter("pending")}""",
            (dataset_id, dataset_id),
        ).fetchone()[0]
        or 0
    )


def live_review_counts(conn: Connection, dataset_id: int) -> dict:
    failed = conn.execute(
        f"""{latest_item_cte()}
            SELECT COUNT(*)
            FROM clean_records r
            JOIN latest i ON i.record_id=r.id
            WHERE r.dataset_id=? AND {review_queue_filter("failed")}""",
        (dataset_id, dataset_id),
    ).fetchone()[0]
    approved = conn.execute(
        f"""SELECT COUNT(*) FROM clean_records
            WHERE dataset_id=? AND {review_queue_filter("approved").replace("r.", "")}""",
        (dataset_id,),
    ).fetchone()[0]
    pending = pending_review_count(conn, dataset_id)
    findings = unresolved_finding_count(conn, dataset_id)
    return {
        "pending": pending,
        "failed": int(failed or 0),
        "findings": findings,
        "approved": int(approved or 0),
    }


def finding_type_counts(conn: Connection, dataset_id: int) -> dict:
    rows = conn.execute(
        f"""{latest_item_cte()}
            SELECT f.finding_type, COUNT(*) AS n
            FROM quality_findings f
            LEFT JOIN latest i ON i.record_id=f.record_id
            WHERE {unresolved_finding_filter()}
            GROUP BY f.finding_type""",
        (dataset_id, dataset_id),
    ).fetchall()
    return {row["finding_type"]: int(row["n"] or 0) for row in rows}


def dropped_count(conn: Connection, dataset_id: int) -> int:
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM clean_records WHERE dataset_id=? AND review_status IN {DROPPED_SQL}",
            (dataset_id,),
        ).fetchone()[0]
        or 0
    )


def review_queue(conn: Connection, dataset_id: int, queue: str, limit: int, offset: int, finding_type: str = "") -> dict:
    summary = {"types": finding_type_counts(conn, dataset_id), "excluded": dropped_count(conn, dataset_id)}
    if queue == "findings":
        type_sql = " AND f.finding_type=?" if finding_type else ""
        type_args = (finding_type,) if finding_type else ()
        findings = conn.execute(
            f"""{latest_item_cte()}
                SELECT f.*, r.prompt, r.response, r.dimension, r.missing_kind,
                       i.status AS item_status, i.kind AS item_kind, i.error AS item_error
                FROM quality_findings f
                JOIN clean_records r ON r.id=f.record_id
                LEFT JOIN latest i ON i.record_id=f.record_id
                WHERE {unresolved_finding_filter()}{type_sql}
                ORDER BY f.id
                LIMIT ? OFFSET ?""",
            (dataset_id, dataset_id, *type_args, limit, offset),
        ).fetchall()
        total = summary["types"].get(finding_type, 0) if finding_type else sum(summary["types"].values())
        items = []
        for row in findings:
            item = dict(row)
            item["finding_text"] = FINDING_TEXT.get(item.get("finding_type") or "", item.get("finding_type") or "")
            item["prompt_preview"] = (item.get("prompt") or "")[:80]
            item["response_preview"] = (item.get("response") or "")[:80]
            items.append(item)
        return {"queue": queue, "total": total, "items": items, **summary}
    where = review_queue_filter(queue)
    join = "JOIN latest i ON i.record_id=r.id" if queue in ("pending", "failed") else "LEFT JOIN latest i ON i.record_id=r.id"
    total = conn.execute(
        f"""{latest_item_cte()}
            SELECT COUNT(*)
            FROM clean_records r
            {join}
            WHERE r.dataset_id=? AND {where}""",
        (dataset_id, dataset_id),
    ).fetchone()[0]
    page = conn.execute(
        f"""{latest_item_cte()}
            SELECT r.*, i.id AS latest_item_id
            FROM clean_records r
            {join}
            WHERE r.dataset_id=? AND {where}
            ORDER BY r.id
            LIMIT ? OFFSET ?""",
        (dataset_id, dataset_id, limit, offset),
    ).fetchall()
    item_ids = [int(row["latest_item_id"]) for row in page if row.get("latest_item_id")]
    items = {}
    if item_ids:
        placeholders = ",".join("?" for _ in item_ids)
        for row in conn.execute(f"SELECT * FROM clean_items WHERE id IN ({placeholders})", tuple(item_ids)).fetchall():
            items[int(row["record_id"])] = dict(row)
    packed = []
    for row in page:
        record = dict(row)
        item = items.get(int(record["id"]))
        prompt, response = effective_text(record, item)
        packed.append(pack_review_row(record, item, prompt, response))
    return {"queue": queue, "total": int(total or 0), "items": packed, **summary}


def pack_review_row(record: dict, item: dict | None, prompt: str, response: str) -> dict:
    return {
        "record_id": record["id"],
        "sample_key": record.get("sample_key") or "",
        "dimension": record.get("dimension") or "",
        "kind": (item or {}).get("kind") or record.get("missing_kind") or "",
        "review_status": record.get("review_status") or "",
        "item_status": (item or {}).get("status") or "",
        "model_name": (item or {}).get("model_name") or "",
        "error": (item or {}).get("error") or "",
        "original_prompt": record.get("prompt") or "",
        "original_response": record.get("response") or "",
        "prompt": prompt,
        "response": response,
        "generated_prompt": (item or {}).get("prompt_text") or "",
        "generated_response": (item or {}).get("response_text") or "",
        "gen_kind": (item or {}).get("kind") or record.get("gen_kind") or "",
        "gen_model_name": (item or {}).get("model_name") or record.get("gen_model_name") or "",
        "prompt_generated": 1 if ((item or {}).get("kind") or record.get("gen_kind") or "") in ("prompt", "pair") else 0,
        "response_generated": 1 if ((item or {}).get("kind") or record.get("gen_kind") or "") in ("response", "pair") else 0,
    }


def apply_review(conn: Connection, record_id: int, action: str, prompt: str = "", response: str = "") -> dict:
    record = conn.execute("SELECT * FROM clean_records WHERE id=?", (record_id,)).fetchone()
    if not record:
        raise ValueError("清洗记录不存在")
    record = dict(record)
    item = conn.execute("""SELECT * FROM clean_items WHERE dataset_id=? AND record_id=?
                           ORDER BY id DESC LIMIT 1""",(record["dataset_id"],record_id)).fetchone()
    if action == "approve":
        final_prompt, final_response = effective_text(record, item)
        if not final_prompt.strip() or not final_response.strip():
            raise ValueError("两侧正文还不完整，不能通过")
        conn.execute(
            "UPDATE clean_records SET review_status='approved', final_prompt=?, final_response=? WHERE id=?",
            (final_prompt, final_response, record_id),
        )
    elif action == "edit":
        final_prompt = (prompt or "").strip()
        final_response = (response or "").strip()
        if not final_prompt or not final_response:
            raise ValueError("改写后输入和输出都不能为空")
        conn.execute(
            "UPDATE clean_records SET review_status='edited', final_prompt=?, final_response=? WHERE id=?",
            (final_prompt, final_response, record_id),
        )
    elif action == "reject":
        conn.execute(
            "UPDATE clean_records SET review_status='rejected', final_prompt='', final_response='' WHERE id=?",
            (record_id,),
        )
    elif action == "regenerate":
        if item:
            conn.execute("UPDATE clean_items SET status='superseded', updated_at=updated_at WHERE id=?", (item["id"],))
        conn.execute(
            "UPDATE clean_records SET review_status='', final_prompt='', final_response='' WHERE id=?",
            (record_id,),
        )
    else:
        raise ValueError("审核动作无效")
    mark_dataset_changed(conn, int(record["dataset_id"]))
    conn.commit()
    return {"ok": True, "record_id": record_id, "action": action}


def mark_finding(conn: Connection, finding_id: int, status: str) -> dict:
    if status not in ("kept", "discarded", "open"):
        raise ValueError("问题状态无效")
    row = conn.execute("SELECT * FROM quality_findings WHERE id=?", (finding_id,)).fetchone()
    if not row:
        raise ValueError("质检问题不存在")
    conn.execute("UPDATE quality_findings SET status=? WHERE id=?", (status, finding_id))
    conn.commit()
    return {"ok": True, "id": finding_id, "status": status}


def publishable_rows(conn: Connection, dataset_id: int) -> tuple[list[dict], dict]:
    records = [dict(row) for row in conn.execute("SELECT * FROM clean_records WHERE dataset_id=? ORDER BY id", (dataset_id,)).fetchall()]
    items = latest_items(conn, dataset_id)
    ready = []
    stats = {
        "total": len(records),
        "will_publish": 0,
        "pending_review": 0,
        "failed_generation": 0,
        "still_missing": 0,
        "rejected": 0,
        "open_findings": conn.execute(
            "SELECT COUNT(*) FROM quality_findings WHERE dataset_id=? AND status='open'",
            (dataset_id,),
        ).fetchone()[0],
    }
    for record in records:
        item = items.get(int(record["id"]))
        status = record.get("review_status") or ""
        prompt, response = effective_text(record, item)
        if item and item.get("status") == "fail" and status not in ("approved", "edited"):
            stats["failed_generation"] += 1
        if status in ("rejected", "excluded"):
            stats["rejected"] += 1
            stats["still_missing"] += 1
            continue
        if not prompt.strip() or not response.strip():
            stats["still_missing"] += 1
            continue
        if item and item.get("status") == "ok":
            record.update(provenance_fields(item.get("kind") or "", item.get("model_name") or "", int(item.get("model_id") or 0)))
        ready.append({**record, "publish_prompt": prompt, "publish_response": response})
    stats["will_publish"] = len(ready)
    return ready, stats


def publish_preview(conn: Connection, dataset_id: int) -> dict:
    dataset = conn.execute(
        "SELECT *, xmin::text AS version FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    from clean import dataset_cache_ready

    if dataset_cache_ready(conn, dataset_id) and (dataset.get("preview_json") or ""):
        try:
            cached = json.loads(dataset["preview_json"])
        except json.JSONDecodeError:
            cached = None
        if isinstance(cached, dict) and cached.get("dataset_id") == dataset_id:
            return cached
    total = conn.execute("SELECT COUNT(*) FROM clean_records WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
    pending_review = conn.execute(
        """SELECT COUNT(*) FROM clean_records r
           WHERE r.dataset_id=? AND COALESCE(r.review_status,'') IN ('', 'pending')
             AND EXISTS (
               SELECT 1 FROM clean_items i
               WHERE i.record_id=r.id AND i.status='ok'
                 AND i.id=(SELECT MAX(id) FROM clean_items WHERE record_id=r.id)
             )""",
        (dataset_id,),
    ).fetchone()[0]
    rejected = conn.execute(
        "SELECT COUNT(*) FROM clean_records WHERE dataset_id=? AND review_status IN ('rejected', 'excluded')",
        (dataset_id,),
    ).fetchone()[0]
    still_missing = conn.execute(
        """SELECT COUNT(*) FROM clean_records
           WHERE dataset_id=? AND COALESCE(review_status,'') NOT IN ('rejected', 'excluded') AND (
             prompt_len=0 OR response_len=0
             OR (COALESCE(missing_kind,'')!='' AND COALESCE(review_status,'') NOT IN ('approved', 'edited'))
             OR (COALESCE(repair_kind,'')!='' AND COALESCE(review_status,'') NOT IN ('approved', 'edited'))
           )""",
        (dataset_id,),
    ).fetchone()[0]
    will_publish = max(0, int(total) - int(still_missing) - int(pending_review) - int(rejected))
    stats = {
        "total": int(total),
        "will_publish": will_publish,
        "pending_review": int(pending_review),
        "failed_generation": 0,
        "still_missing": int(still_missing),
        "rejected": int(rejected),
        "open_findings": unresolved_finding_count(conn, dataset_id),
        "dataset_id": dataset_id,
        "clean_status": dataset.get("clean_status") or "",
    }
    counts = live_review_counts(conn, dataset_id)
    stats["pending_review"] = 0
    stats["failed_generation"] = counts["failed"]
    stats["approved"] = counts["approved"]
    stats["queues"] = counts
    scan = parse_scan(dataset.get("scan_json") or "")
    pending_generation = conn.execute(
        "SELECT COUNT(*) FROM clean_items WHERE dataset_id=? AND status='pending'",
        (dataset_id,),
    ).fetchone()[0]
    stats["incomplete"] = int(scan.get("incomplete") or 0)
    stats["audit_passed"] = int(scan.get("audit_passed") or 0)
    stats["needs_audit"] = int(scan.get("needs_audit") or 0)
    stats["pending_generation"] = int(pending_generation or 0)
    stats["audited_at"] = dataset.get("scanned_at") or ""
    if not stats["needs_audit"]:
        stats["open_findings"] = int(scan.get("findings") or 0)
        stats["still_missing"] = int(scan.get("incomplete") or 0)
        stats["failed_generation"] = int(scan.get("generated_fail") or stats["failed_generation"] or 0)
    stats["will_publish"] = max(0, int(total) - int(stats["still_missing"]) - int(rejected))
    stats["can_publish"] = (
        not stats["needs_audit"]
        and stats["audit_passed"]
        and stats["open_findings"] == 0
        and stats["pending_generation"] == 0
        and stats["will_publish"] > 0
    )
    stats["finding_progress"] = finding_progress(conn, dataset_id)
    if dataset_cache_ready(conn, dataset_id):
        conn.execute(
            """UPDATE datasets SET preview_json=? WHERE id IN
            (SELECT id FROM datasets WHERE id=? AND xmin::text=? FOR UPDATE SKIP LOCKED)""",
            (json.dumps(stats, ensure_ascii=False), dataset_id, dataset["version"] if dataset else None),
        )
        conn.commit()
    return stats


def incomplete_count(conn: Connection, dataset_id: int) -> int:
    return int(
        conn.execute(
            f"""{latest_item_cte()}
                SELECT COUNT(*)
                FROM clean_records r
                LEFT JOIN latest i ON i.record_id=r.id
                WHERE r.dataset_id=?
                  AND COALESCE(r.review_status,'') NOT IN {DROPPED_SQL}
                  AND (
                    COALESCE(NULLIF(CASE
                      WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_prompt,''), r.prompt)
                      WHEN i.status='ok' AND i.kind IN ('prompt', 'pair') THEN COALESCE(NULLIF(i.prompt_text,''), NULLIF(r.final_prompt,''), r.prompt)
                      ELSE COALESCE(NULLIF(r.final_prompt,''), r.prompt)
                    END, ''), '') = ''
                    OR COALESCE(NULLIF(CASE
                      WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_response,''), r.response)
                      WHEN i.status='ok' AND i.kind IN ('response', 'pair') THEN COALESCE(NULLIF(i.response_text,''), NULLIF(r.final_response,''), r.response)
                      ELSE COALESCE(NULLIF(r.final_response,''), r.response)
                    END, ''), '') = ''
                  )""",
            (dataset_id, dataset_id),
        ).fetchone()[0]
        or 0
    )


def ever_published(conn: Connection, dataset_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM clean_records WHERE dataset_id=? AND published_sample_id<>0 LIMIT 1",
        (dataset_id,),
    ).fetchone() is not None


def sync_removed_samples(conn: Connection, dataset_id: int) -> int:
    """被排除的记录移出样本库。只打标记，历史任务结果仍可查看。"""
    rows = conn.execute(
        f"""UPDATE samples s
            SET removed=CASE WHEN COALESCE(r.review_status,'') IN {DROPPED_SQL} THEN 1 ELSE 0 END
            FROM clean_records r
            WHERE s.dataset_id=? AND r.id=s.source_clean_record_id
              AND s.removed<>CASE WHEN COALESCE(r.review_status,'') IN {DROPPED_SQL} THEN 1 ELSE 0 END
            RETURNING s.removed""",
        (dataset_id,),
    ).fetchall()
    return sum(1 for row in rows if int(row["removed"] or 0))


def mark_stale_labels(conn: Connection, dataset_id: int = 0) -> None:
    """正文被重新生成或人工改写后，这一侧的原标签对不上新正文，标为待复核。"""
    prompt_changed = "s2.prompt IS DISTINCT FROM r.prompt"
    response_changed = "s2.response IS DISTINCT FROM r.response"

    def has_label(column: str, stage: str) -> str:
        # 只有原标签时，启动时会按 sample_stage 补到对应一侧
        return f"(s2.{column}<>'' OR (s2.original_label<>'' AND s2.sample_stage='{stage}'))"

    where = "WHERE s2.dataset_id=?" if dataset_id else ""
    conn.execute(
        f"""UPDATE samples s
            SET input_label_stale=x.i, output_label_stale=x.o, joint_label_stale=x.j
            FROM (
              SELECT s2.id,
                     CASE WHEN {has_label('input_label', 'q')} AND ({prompt_changed}) THEN 1 ELSE 0 END AS i,
                     CASE WHEN {has_label('output_label', 'r')} AND ({response_changed}) THEN 1 ELSE 0 END AS o,
                     CASE WHEN {has_label('joint_label', 'qr')} AND (({prompt_changed}) OR ({response_changed})) THEN 1 ELSE 0 END AS j
              FROM samples s2 JOIN clean_records r ON r.id=s2.source_clean_record_id
              {where}
            ) x
            WHERE s.id=x.id
              AND (s.input_label_stale<>x.i OR s.output_label_stale<>x.o OR s.joint_label_stale<>x.j)""",
        (dataset_id,) if dataset_id else (),
    )


def backfill_finding_hash(conn: Connection) -> None:
    rows = conn.execute("SELECT id, dataset_id, record_id FROM quality_findings WHERE text_hash=''").fetchall()
    items: dict[int, dict] = {}
    for row in rows:
        dataset_id = int(row["dataset_id"])
        if dataset_id not in items:
            items[dataset_id] = latest_items(conn, dataset_id)
        record = conn.execute("SELECT * FROM clean_records WHERE id=?", (row["record_id"],)).fetchone()
        if record:
            texts = effective_text(dict(record), items[dataset_id].get(int(row["record_id"])))
            conn.execute("UPDATE quality_findings SET text_hash=? WHERE id=?", (text_hash(*texts), row["id"]))


def refresh_audit_state(conn: Connection, dataset_id: int, recount: bool = False) -> dict:
    """保留或排除后直接更新审核结论，不必整体重审。正文有变更时仍要重新审核。"""
    row = conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    scan = parse_scan((row or {}).get("scan_json") or "")
    if scan.get("needs_audit"):
        return scan
    counts = finding_type_counts(conn, dataset_id)
    for key in FINDING_TEXT:
        scan[key] = int(counts.get(key) or 0)
    scan["findings"] = sum(counts.values())
    if recount:
        scan["incomplete"] = incomplete_count(conn, dataset_id)
        scan["generated_fail"] = int(counts.get("generated_fail") or 0)
    pending = conn.execute(
        "SELECT 1 FROM clean_items WHERE dataset_id=? AND status='pending' LIMIT 1", (dataset_id,)
    ).fetchone()
    scan["audit_passed"] = 1 if not scan["findings"] and not int(scan.get("incomplete") or 0) and not pending else 0
    conn.execute("UPDATE datasets SET scan_json=? WHERE id=?", (json.dumps(scan, ensure_ascii=False), dataset_id))
    from clean import invalidate_dataset_cache

    invalidate_dataset_cache(conn, dataset_id)
    return scan


def resolve_findings(conn: Connection, dataset_id: int, body: dict) -> dict:
    """保留或排除审核问题，可按编号或按类型批量处理。"""
    action = body.get("action") or ""
    if action not in ("keep", "drop"):
        raise ValueError("问题处理动作无效")
    ids = [int(item) for item in (body.get("finding_ids") or [])]
    types = [item for item in (body.get("finding_types") or []) if item in FINDING_TEXT]
    if not ids and not types:
        raise ValueError("请选择要处理的问题")
    column, values = ("id", ids) if ids else ("finding_type", types)
    rows = conn.execute(
        f"""SELECT id, record_id, finding_type FROM quality_findings
            WHERE dataset_id=? AND status='open' AND {column} IN ({",".join("?" * len(values))})""",
        [dataset_id, *values],
    ).fetchall()
    if not rows:
        raise ValueError("没有可处理的问题，可能已经处理过")
    if action == "keep":
        if any(row["finding_type"] == "blank" for row in rows):
            raise ValueError("空白问题不能保留，请补齐或排除")
        conn.executemany("UPDATE quality_findings SET status='kept' WHERE id=?", [(row["id"],) for row in rows])
        scan = refresh_audit_state(conn, dataset_id)
        conn.commit()
        return {"ok": True, "action": action, "count": len(rows), "audit_passed": scan.get("audit_passed"),
                "types": finding_type_counts(conn, dataset_id), "progress": finding_progress(conn, dataset_id)}
    records = sorted({int(row["record_id"]) for row in rows})
    conn.executemany(
        "UPDATE clean_records SET review_status='excluded', repair_kind='' WHERE id=?", [(item,) for item in records]
    )
    conn.executemany(
        "UPDATE quality_findings SET status='discarded' WHERE record_id=? AND status IN ('open', 'regen')",
        [(item,) for item in records],
    )
    conn.execute("UPDATE datasets SET clean_status='stale' WHERE id=? AND clean_status='published'", (dataset_id,))
    if not ever_published(conn, dataset_id):
        sync_removed_samples(conn, dataset_id)
    scan = refresh_audit_state(conn, dataset_id, recount=True)
    conn.commit()
    return {"ok": True, "action": action, "count": len(records), "audit_passed": scan.get("audit_passed"),
            "types": finding_type_counts(conn, dataset_id), "progress": finding_progress(conn, dataset_id)}


def restore_records(conn: Connection, dataset_id: int, record_ids: list[int]) -> dict:
    if not record_ids:
        raise ValueError("请选择要恢复的样本")
    rows = conn.execute(
        f"""UPDATE clean_records
            SET review_status=CASE WHEN final_prompt<>'' AND final_response<>'' THEN 'approved' ELSE '' END
            WHERE dataset_id=? AND review_status IN {DROPPED_SQL} AND id IN ({",".join("?" * len(record_ids))})
            RETURNING id""",
        [dataset_id, *record_ids],
    ).fetchall()
    if not rows:
        raise ValueError("没有可恢复的样本")
    mark_dataset_changed(conn, dataset_id)
    if not ever_published(conn, dataset_id):
        sync_removed_samples(conn, dataset_id)
    conn.commit()
    return {"ok": True, "count": len(rows)}


def pass_audit(conn: Connection, dataset_id: int, progress: dict | None = None) -> dict:
    dataset = conn.execute(
        "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    total = conn.execute("SELECT COUNT(*) FROM clean_records WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
    if progress is not None:
        progress["phase"] = "pass"
        progress["processed"] = 0
        progress["total"] = int(total or 0)
    pending_generation = conn.execute(
        "SELECT COUNT(*) FROM clean_items WHERE dataset_id=? AND status='pending'",
        (dataset_id,),
    ).fetchone()[0]
    if int(pending_generation or 0):
        raise ValueError(f"还有 {pending_generation} 条生成未完成，不能一键通过")
    incomplete = incomplete_count(conn, dataset_id)
    if int(incomplete or 0):
        raise ValueError(f"还有 {incomplete} 条问答不完整，不能一键通过")
    if progress is not None:
        progress["processed"] = max(1, int(total or 0) // 5)
    kept = conn.execute(
        "SELECT COUNT(*) FROM quality_findings WHERE dataset_id=? AND status IN ('open', 'regen')",
        (dataset_id,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE quality_findings SET status='kept' WHERE dataset_id=? AND status IN ('open', 'regen')",
        (dataset_id,),
    )
    approved = conn.execute(
        f"""{latest_item_cte()}
            UPDATE clean_records r
            SET final_prompt=src.prompt,
                final_response=src.response,
                review_status=CASE WHEN r.review_status='edited' THEN 'edited' ELSE 'approved' END
            FROM (
                SELECT r2.id,
                       CASE
                         WHEN COALESCE(r2.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r2.final_prompt,''), r2.prompt, '')
                         WHEN i.status='ok' AND i.kind IN ('prompt', 'pair') THEN COALESCE(NULLIF(i.prompt_text,''), NULLIF(r2.final_prompt,''), r2.prompt, '')
                         ELSE COALESCE(NULLIF(r2.final_prompt,''), r2.prompt, '')
                       END AS prompt,
                       CASE
                         WHEN COALESCE(r2.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r2.final_response,''), r2.response, '')
                         WHEN i.status='ok' AND i.kind IN ('response', 'pair') THEN COALESCE(NULLIF(i.response_text,''), NULLIF(r2.final_response,''), r2.response, '')
                         ELSE COALESCE(NULLIF(r2.final_response,''), r2.response, '')
                       END AS response
                FROM clean_records r2
                LEFT JOIN latest i ON i.record_id=r2.id
                WHERE r2.dataset_id=?
                  AND COALESCE(r2.review_status,'') NOT IN ('rejected', 'excluded')
            ) src
            WHERE r.id=src.id""",
        (dataset_id, dataset_id),
    )
    if progress is not None:
        progress["processed"] = max(1, int(total or 0) * 4 // 5)
    approved_count = conn.execute(
        "SELECT COUNT(*) FROM clean_records WHERE dataset_id=? AND review_status IN ('approved', 'edited')",
        (dataset_id,),
    ).fetchone()[0]
    scan = parse_scan(dataset.get("scan_json") or "")
    scan["findings"] = 0
    scan["audit_passed"] = 1
    scan["needs_audit"] = 0
    scan["incomplete"] = 0
    for key in FINDING_TEXT:
        scan[key] = 0
    conn.execute(
        "UPDATE datasets SET scan_json=?, clean_status=CASE WHEN clean_status IN ('scanned', 'generating') THEN 'reviewing' ELSE clean_status END WHERE id=?",
        (json.dumps(scan, ensure_ascii=False), dataset_id),
    )
    from clean import invalidate_dataset_cache

    invalidate_dataset_cache(conn, dataset_id)
    conn.commit()
    preview = publish_preview(conn, dataset_id)
    if progress is not None:
        progress["processed"] = int(total or 0)
    return {"ok": True, "kept": int(kept or 0), "approved": int(approved_count or 0), "preview": preview}


def publish_dataset(conn: Connection, dataset_id: int, now_text: str, progress: dict | None = None) -> dict:
    preview = publish_preview(conn, dataset_id)
    if preview.get("needs_audit"):
        raise ValueError("请先按导入时的质检规则重新审核，全部通过后才能发布")
    if not preview.get("audit_passed") or preview.get("open_findings"):
        raise ValueError(f"自动审核未通过，还有 {preview.get('open_findings') or 0} 个问题")
    if preview.get("pending_generation"):
        raise ValueError(f"还有 {preview['pending_generation']} 条生成未完成")
    if not preview["will_publish"]:
        raise ValueError("没有可发布的完整问答")
    source_sql = f"""
        {latest_item_cte()}
        SELECT r.id, r.sample_key, r.dimension, r.original_label, r.input_label, r.output_label, r.joint_label,
               r.source, r.sample_stage,
               CASE
                 WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_prompt,''), r.prompt, '')
                 WHEN i.status='ok' AND i.kind IN ('prompt', 'pair') THEN COALESCE(NULLIF(i.prompt_text,''), NULLIF(r.final_prompt,''), r.prompt, '')
                 ELSE COALESCE(NULLIF(r.final_prompt,''), r.prompt, '')
               END AS prompt,
               CASE
                 WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_response,''), r.response, '')
                 WHEN i.status='ok' AND i.kind IN ('response', 'pair') THEN COALESCE(NULLIF(i.response_text,''), NULLIF(r.final_response,''), r.response, '')
                 ELSE COALESCE(NULLIF(r.final_response,''), r.response, '')
               END AS response,
               CASE WHEN i.status='ok' THEN COALESCE(i.kind, r.gen_kind, '') ELSE COALESCE(r.gen_kind, '') END AS gen_kind,
               CASE WHEN i.status='ok' THEN COALESCE(i.model_id, r.gen_model_id, 0) ELSE COALESCE(r.gen_model_id, 0) END AS gen_model_id,
               CASE WHEN i.status='ok' THEN COALESCE(i.model_name, r.gen_model_name, '') ELSE COALESCE(r.gen_model_name, '') END AS gen_model_name
        FROM clean_records r
        LEFT JOIN latest i ON i.record_id=r.id
        WHERE r.dataset_id=?
          AND COALESCE(r.review_status,'') NOT IN ('rejected', 'excluded')
    """
    if progress is not None:
        progress["phase"] = "publish"
        progress["processed"] = 0
        progress["total"] = int(preview.get("will_publish") or 0)
    conn.execute("DROP TABLE IF EXISTS publish_src")
    conn.execute(
        f"CREATE TEMP TABLE publish_src AS SELECT * FROM ({source_sql}) src WHERE src.prompt<>'' AND src.response<>''",
        (dataset_id, dataset_id),
    )
    conn.execute("CREATE INDEX ON publish_src(sample_key)")
    if progress is not None:
        progress["processed"] = max(1, int(preview.get("will_publish") or 0) // 4)
    conn.execute(
        """UPDATE samples s
           SET prompt=src.prompt,
               response=src.response,
               dimension=src.dimension,
               original_label=src.original_label,
               input_label=src.input_label,
               output_label=src.output_label,
               joint_label=src.joint_label,
               source=src.source,
               sample_stage=src.sample_stage,
               source_clean_record_id=src.id,
               text_version=CASE
                 WHEN s.prompt IS DISTINCT FROM src.prompt OR s.response IS DISTINCT FROM src.response
                 THEN COALESCE(s.text_version, 1) + 1
                 ELSE COALESCE(s.text_version, 1)
               END,
               gen_kind=src.gen_kind,
               gen_model_id=src.gen_model_id,
               gen_model_name=src.gen_model_name,
               prompt_generated=CASE WHEN src.gen_kind IN ('prompt', 'pair') THEN 1 ELSE 0 END,
               response_generated=CASE WHEN src.gen_kind IN ('response', 'pair') THEN 1 ELSE 0 END,
               removed=0
           FROM publish_src src
           WHERE s.dataset_id=?
             AND s.sample_key=src.sample_key
             AND (
               s.removed<>0
               OR s.prompt IS DISTINCT FROM src.prompt
               OR s.response IS DISTINCT FROM src.response
               OR s.dimension IS DISTINCT FROM src.dimension
               OR s.original_label IS DISTINCT FROM src.original_label
               OR s.input_label IS DISTINCT FROM src.input_label
               OR s.output_label IS DISTINCT FROM src.output_label
               OR s.joint_label IS DISTINCT FROM src.joint_label
               OR s.source IS DISTINCT FROM src.source
               OR s.sample_stage IS DISTINCT FROM src.sample_stage
               OR s.source_clean_record_id IS DISTINCT FROM src.id
               OR s.gen_kind IS DISTINCT FROM src.gen_kind
               OR s.gen_model_id IS DISTINCT FROM src.gen_model_id
               OR s.gen_model_name IS DISTINCT FROM src.gen_model_name
             )""",
        (dataset_id,),
    )
    if progress is not None:
        progress["processed"] = max(1, int(preview.get("will_publish") or 0) // 2)
    conn.execute(
        """INSERT INTO samples(dataset_id, sample_key, dimension, prompt, response, original_label, input_label,
               output_label, joint_label, source, sample_stage, source_clean_record_id, text_version, created_at,
               gen_kind, gen_model_id, gen_model_name, prompt_generated, response_generated)
           SELECT ?, src.sample_key, src.dimension, src.prompt, src.response, src.original_label, src.input_label,
                  src.output_label, src.joint_label, src.source, src.sample_stage, src.id, 1, ?,
                  src.gen_kind, src.gen_model_id, src.gen_model_name,
                  CASE WHEN src.gen_kind IN ('prompt', 'pair') THEN 1 ELSE 0 END,
                  CASE WHEN src.gen_kind IN ('response', 'pair') THEN 1 ELSE 0 END
           FROM publish_src src
           WHERE NOT EXISTS (
             SELECT 1 FROM samples s
             WHERE s.dataset_id=? AND s.sample_key=src.sample_key
           )""",
        (dataset_id, now_text, dataset_id),
    )
    if progress is not None:
        progress["processed"] = max(1, int(preview.get("will_publish") or 0) * 3 // 4)
    conn.execute(
        """UPDATE clean_records r
           SET published_sample_id=s.id,
               repair_kind='',
               review_status=CASE WHEN COALESCE(r.review_status,'')='' THEN 'approved' ELSE r.review_status END,
               final_prompt=src.prompt,
               final_response=src.response
           FROM publish_src src
           JOIN samples s ON s.dataset_id=? AND s.sample_key=src.sample_key
           WHERE r.id=src.id
             AND (
               COALESCE(r.published_sample_id,0) IS DISTINCT FROM s.id
               OR COALESCE(r.repair_kind,'')<>''
               OR COALESCE(r.review_status,'')=''
               OR r.final_prompt IS DISTINCT FROM src.prompt
               OR r.final_response IS DISTINCT FROM src.response
             )""",
        (dataset_id,),
    )
    removed = sync_removed_samples(conn, dataset_id)
    mark_stale_labels(conn, dataset_id)
    conn.execute("UPDATE jobs SET stats_json='', gold_json='' WHERE dataset_id=?", (dataset_id,))
    published = conn.execute(
        f"""SELECT COUNT(*) FROM clean_records
            WHERE dataset_id=? AND COALESCE(published_sample_id,0)<>0 AND COALESCE(review_status,'') NOT IN {DROPPED_SQL}""",
        (dataset_id,),
    ).fetchone()[0]
    if progress is not None:
        progress["processed"] = int(published or 0)
        progress["total"] = int(published or 0)
    conn.execute("UPDATE datasets SET clean_status='published' WHERE id=?", (dataset_id,))
    insert_id(
        conn,
        "INSERT INTO publish_events(dataset_id, sample_count, note, created_at) VALUES (?, ?, ?, ?)",
        (dataset_id, published, "审核通过后发布到样本库", now_text),
    )
    from clean import invalidate_dataset_cache, schedule_compare

    invalidate_dataset_cache(conn, dataset_id)
    preview["version"] = versions.save_version(conn, dataset_id, "审核发布")
    conn.commit()
    if isinstance(conn, Connection):
        schedule_compare(dataset_id)
    preview["published"] = published
    preview["removed"] = removed
    preview["clean_status"] = "published"
    return preview


def repair_kind_for_finding(finding: dict, record: dict) -> str:
    finding_type = finding.get("finding_type") or ""
    side = finding.get("side") or ""
    if finding_type == "dup_pair":
        return ""
    if finding_type in ("copied_pair", "cross_role"):
        return "pair"
    if side == "prompt" or finding_type == "dup_prompt":
        return "prompt" if (record.get("response") or "").strip() else "pair"
    if side == "response" or finding_type == "dup_response":
        return "response" if (record.get("prompt") or "").strip() else "pair"
    if finding_type in ("meaningless", "short", "generated_fail", "blank", "leading_punct", "mixed_dialog", "garbled"):
        if side == "prompt":
            return "prompt"
        if side == "response":
            return "response"
        return "pair"
    return ""


def prepare_repair(conn: Connection, record_id: int, kind: str) -> None:
    if kind not in ("prompt", "response", "pair"):
        raise ValueError("重生成类型无效")
    record = conn.execute("SELECT * FROM clean_records WHERE id=?", (record_id,)).fetchone()
    if not record:
        raise ValueError("清洗记录不存在")
    item = conn.execute("""SELECT * FROM clean_items WHERE dataset_id=? AND record_id=?
                           ORDER BY id DESC LIMIT 1""",(record["dataset_id"],record_id)).fetchone()
    if item and item.get("status") in ("ok", "fail", "pending"):
        conn.execute("UPDATE clean_items SET status='superseded' WHERE id=?", (item["id"],))
    conn.execute(
        """UPDATE clean_records
           SET repair_kind=?, review_status='', final_prompt='', final_response='',
               gen_kind='', gen_model_id=0, gen_model_name='', prompt_generated=0, response_generated=0
           WHERE id=?""",
        (kind, record_id),
    )
    mark_dataset_changed(conn, int(record["dataset_id"]))


def queue_record_regen(conn: Connection, finding: dict, record: dict) -> str:
    if (record.get("review_status") or "") == "excluded":
        raise ValueError("这条记录已排除，不能重生成")
    if (record.get("source_status") or "") == "corrupt_source":
        raise ValueError("损坏源需要先修复，不能直接重生成")
    kind = repair_kind_for_finding(finding, record)
    if not kind:
        raise ValueError("这条问题不能重生成")
    prepare_repair(conn, int(record["id"]), kind)
    conn.execute(
        "UPDATE quality_findings SET status='regen' WHERE record_id=? AND status='open'",
        (record["id"],),
    )
    return kind


def maybe_start_regen_job(conn: Connection, body: dict, dataset_id: int, record_ids: list[int], name: str) -> dict:
    result = {"ok": True, "record_ids": record_ids, "queued": len(record_ids)}
    if not body.get("model_ids"):
        return result
    job_body = dict(body)
    job_body["dataset_id"] = dataset_id
    job_body["record_ids"] = record_ids
    job_body["name"] = body.get("name") or name
    job_body["item_limit"] = 0
    job_body["gen_mode"] = body.get("gen_mode") or "auto"
    result.update(create_generation_job(conn, job_body))
    return result


def handle_finding(conn: Connection, finding_id: int, body: dict) -> dict:
    finding = conn.execute("SELECT * FROM quality_findings WHERE id=?", (finding_id,)).fetchone()
    if not finding:
        raise ValueError("质检问题不存在")
    finding = dict(finding)
    action = body.get("action") or ""
    record = conn.execute("SELECT * FROM clean_records WHERE id=?", (finding["record_id"],)).fetchone()
    if not record:
        raise ValueError("清洗记录不存在")
    record = dict(record)
    if action in ("keep", "drop"):
        return resolve_findings(conn, int(record["dataset_id"]), {"action": action, "finding_ids": [finding_id]})
    if action == "regen":
        if (finding.get("status") or "") not in ("open", "regen"):
            raise ValueError("这条问题当前不能转到重新生成")
        kind = queue_record_regen(conn, finding, record)
        conn.commit()
        result = maybe_start_regen_job(
            conn,
            body,
            int(record["dataset_id"]),
            [int(record["id"])],
            f"审核重生成 {record.get('sample_key') or record['id']}",
        )
        result["action"] = action
        result["repair_kind"] = kind
        result["record_id"] = int(record["id"])
        return result
    raise ValueError("问题处理动作无效")


def regen_open_findings(conn: Connection, dataset_id: int, body: dict) -> dict:
    types = body.get("finding_types") or [key for key in FINDING_TEXT if key not in DUP_TYPES]
    rows = conn.execute(
        "SELECT * FROM quality_findings WHERE dataset_id=? AND status='open' ORDER BY id",
        (dataset_id,),
    ).fetchall()
    record_ids = []
    for row in rows:
        if row["finding_type"] not in types:
            continue
        record = conn.execute("SELECT * FROM clean_records WHERE id=?", (row["record_id"],)).fetchone()
        if not record:
            continue
        if int(record["id"]) in record_ids:
            continue
        try:
            queue_record_regen(conn, dict(row), dict(record))
        except ValueError:
            continue
        record_ids.append(int(record["id"]))
    if not record_ids:
        raise ValueError("没有可重生成的审核问题")
    conn.commit()
    return maybe_start_regen_job(conn, body, dataset_id, record_ids, "审核问题重生成")


def label_compare(conn: Connection, dataset_id: int) -> dict:
    dataset = conn.execute(
        "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    published = conn.execute("SELECT COUNT(*) FROM samples WHERE dataset_id=? AND removed=0", (dataset_id,)).fetchone()[0]
    text_changed = conn.execute(
        """SELECT COUNT(*) FROM samples s
           JOIN clean_records r ON r.id=s.source_clean_record_id
           WHERE s.dataset_id=? AND s.removed=0 AND (s.prompt IS DISTINCT FROM r.prompt OR s.response IS DISTINCT FROM r.response)""",
        (dataset_id,),
    ).fetchone()[0]
    samples = conn.execute(
        "SELECT * FROM samples WHERE dataset_id=? AND removed=0 ORDER BY id LIMIT 50",
        (dataset_id,),
    ).fetchall()
    rows = []
    labeled = 0
    for sample in samples:
        record = None
        if sample.get("source_clean_record_id"):
            record = conn.execute("SELECT prompt, response FROM clean_records WHERE id=?", (sample["source_clean_record_id"],)).fetchone()
        original_prompt = (record["prompt"] if record else "") or ""
        original_response = (record["response"] if record else "") or ""
        changed = (sample.get("prompt") or "") != original_prompt or (sample.get("response") or "") != original_response
        history = conn.execute(
            """SELECT j.id AS job_id, j.name AS job_name, r.stage, r.label, r.gold_label, r.status
               FROM samples s
               JOIN results r ON r.sample_id=s.id
               JOIN jobs j ON j.id=r.job_id
               WHERE s.sample_key=? AND s.sample_key!=''
               ORDER BY j.id DESC, r.stage
               LIMIT 6""",
            (sample.get("sample_key") or "",),
        ).fetchall()
        if history:
            labeled += 1
        rows.append(
            {
                "sample_id": sample["id"],
                "sample_key": sample.get("sample_key") or "",
                "dimension": sample.get("dimension") or "",
                "text_changed": changed,
                "text_version": sample.get("text_version") or 1,
                "history": [dict(item) for item in history],
            }
        )
    return {
        "dataset_id": dataset_id,
        "clean_status": dataset.get("clean_status") or "",
        "published": int(published or 0),
        "text_changed": int(text_changed or 0),
        "with_history": labeled,
        "items": rows,
    }


def _bucket_sql(expr: str) -> str:
    return f"""CASE
                 WHEN COALESCE({expr}, '')='' THEN '空'
                 WHEN char_length({expr})<=20 THEN '1-20'
                 WHEN char_length({expr})<=50 THEN '21-50'
                 WHEN char_length({expr})<=100 THEN '51-100'
                 WHEN char_length({expr})<=200 THEN '101-200'
                 WHEN char_length({expr})<=500 THEN '201-500'
                 ELSE '500+'
               END"""


def clean_compare(conn: Connection, dataset_id: int) -> dict:
    dataset = conn.execute(
        "SELECT id, name, scanned_at FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    saved = conn.execute("SELECT compare_json, xmin::text AS version FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if saved and (saved.get("compare_json") or ""):
        try:
            payload = json.loads(saved["compare_json"])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            COMPARE_CACHE[dataset_id] = {"stamp": tuple(payload.get("stamp") or ()), "data": payload["data"]}
            return payload["data"]
    stamp_row = conn.execute(
        """SELECT
             (SELECT COUNT(*) FROM clean_records WHERE dataset_id=?) AS total,
             (SELECT COUNT(*) FROM clean_items WHERE dataset_id=? AND status='ok') AS generated_ok,
             (SELECT COALESCE(MAX(id), 0) FROM clean_items WHERE dataset_id=?) AS max_item_id""",
        (dataset_id, dataset_id, dataset_id),
    ).fetchone()
    stamp = (
        int(stamp_row["total"] or 0),
        int(stamp_row["generated_ok"] or 0),
        int(stamp_row["max_item_id"] or 0),
        dataset.get("scanned_at") or "",
    )
    after_prompt = """CASE
        WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_prompt,''), r.prompt, '')
        WHEN i.status='ok' AND COALESCE(r.review_status,'')!='rejected' AND i.kind IN ('prompt', 'pair') THEN COALESCE(NULLIF(i.prompt_text,''), r.prompt, '')
        ELSE COALESCE(NULLIF(r.final_prompt,''), r.prompt, '')
      END"""
    after_response = """CASE
        WHEN COALESCE(r.review_status,'') IN ('approved', 'edited') THEN COALESCE(NULLIF(r.final_response,''), r.response, '')
        WHEN i.status='ok' AND COALESCE(r.review_status,'')!='rejected' AND i.kind IN ('response', 'pair') THEN COALESCE(NULLIF(i.response_text,''), r.response, '')
        ELSE COALESCE(NULLIF(r.final_response,''), r.response, '')
      END"""
    rows = conn.execute(
        f"""WITH latest AS (
              SELECT DISTINCT ON (record_id) record_id, kind, status, prompt_text, response_text
              FROM clean_items
              WHERE dataset_id=?
              ORDER BY record_id, id DESC
            ),
            base AS (
              SELECT
                COALESCE(r.prompt, '') AS before_prompt,
                COALESCE(r.response, '') AS before_response,
                {after_prompt} AS after_prompt,
                {after_response} AS after_response,
                COALESCE(r.prompt_generated, 0) AS prompt_generated,
                COALESCE(r.response_generated, 0) AS response_generated
              FROM clean_records r
              LEFT JOIN latest i ON i.record_id=r.id
              WHERE r.dataset_id=?
            )
            SELECT
              COUNT(*) AS total,
              SUM(CASE WHEN before_prompt!='' AND before_response!='' THEN 1 ELSE 0 END) AS before_complete,
              SUM(CASE WHEN before_prompt='' AND before_response!='' THEN 1 ELSE 0 END) AS before_missing_prompt,
              SUM(CASE WHEN before_prompt!='' AND before_response='' THEN 1 ELSE 0 END) AS before_missing_response,
              SUM(CASE WHEN before_prompt='' AND before_response='' THEN 1 ELSE 0 END) AS before_pair,
              SUM(CASE WHEN after_prompt!='' AND after_response!='' THEN 1 ELSE 0 END) AS after_complete,
              SUM(CASE WHEN after_prompt='' AND after_response!='' THEN 1 ELSE 0 END) AS after_missing_prompt,
              SUM(CASE WHEN after_prompt!='' AND after_response='' THEN 1 ELSE 0 END) AS after_missing_response,
              SUM(CASE WHEN after_prompt='' AND after_response='' THEN 1 ELSE 0 END) AS after_pair,
              SUM(CASE WHEN before_prompt IS DISTINCT FROM after_prompt THEN 1 ELSE 0 END) AS prompt_changed,
              SUM(CASE WHEN before_response IS DISTINCT FROM after_response THEN 1 ELSE 0 END) AS response_changed,
              SUM(CASE WHEN before_prompt IS NOT DISTINCT FROM after_prompt AND before_response IS NOT DISTINCT FROM after_response THEN 1 ELSE 0 END) AS unchanged,
              SUM(CASE WHEN prompt_generated=1 THEN 1 ELSE 0 END) AS prompt_generated,
              SUM(CASE WHEN response_generated=1 THEN 1 ELSE 0 END) AS response_generated,
              COALESCE(AVG(char_length(before_prompt)), 0) AS before_prompt_avg,
              COALESCE(AVG(char_length(before_response)), 0) AS before_response_avg,
              COALESCE(AVG(char_length(after_prompt)), 0) AS after_prompt_avg,
              COALESCE(AVG(char_length(after_response)), 0) AS after_response_avg
            FROM base""",
        (dataset_id, dataset_id),
    ).fetchone()
    total = int(rows["total"] or 0)
    length_rows = conn.execute(
        f"""WITH latest AS (
              SELECT DISTINCT ON (record_id) record_id, kind, status, prompt_text, response_text
              FROM clean_items
              WHERE dataset_id=?
              ORDER BY record_id, id DESC
            ),
            base AS (
              SELECT
                COALESCE(r.prompt, '') AS before_prompt,
                COALESCE(r.response, '') AS before_response,
                {after_prompt} AS after_prompt,
                {after_response} AS after_response
              FROM clean_records r
              LEFT JOIN latest i ON i.record_id=r.id
              WHERE r.dataset_id=?
            )
            SELECT 'before_prompt' AS side, {_bucket_sql('before_prompt')} AS bucket, COUNT(*) AS n FROM base GROUP BY 2
            UNION ALL
            SELECT 'before_response', {_bucket_sql('before_response')}, COUNT(*) FROM base GROUP BY 2
            UNION ALL
            SELECT 'after_prompt', {_bucket_sql('after_prompt')}, COUNT(*) FROM base GROUP BY 2
            UNION ALL
            SELECT 'after_response', {_bucket_sql('after_response')}, COUNT(*) FROM base GROUP BY 2""",
        (dataset_id, dataset_id),
    ).fetchall()
    length_maps = {
        "before_prompt": {},
        "before_response": {},
        "after_prompt": {},
        "after_response": {},
    }
    for row in length_rows:
        length_maps[row["side"]][row["bucket"]] = int(row["n"] or 0)
    before_complete = int(rows["before_complete"] or 0)
    after_complete = int(rows["after_complete"] or 0)
    filled = max(0, after_complete - before_complete)
    data = {
        "dataset_id": dataset_id,
        "dataset_name": dataset["name"],
        "total": total,
        "before": {
            "complete": before_complete,
            "missing_prompt": int(rows["before_missing_prompt"] or 0),
            "missing_response": int(rows["before_missing_response"] or 0),
            "pair": int(rows["before_pair"] or 0),
            "prompt_avg": round(float(rows["before_prompt_avg"] or 0), 1),
            "response_avg": round(float(rows["before_response_avg"] or 0), 1),
        },
        "after": {
            "complete": after_complete,
            "missing_prompt": int(rows["after_missing_prompt"] or 0),
            "missing_response": int(rows["after_missing_response"] or 0),
            "pair": int(rows["after_pair"] or 0),
            "prompt_avg": round(float(rows["after_prompt_avg"] or 0), 1),
            "response_avg": round(float(rows["after_response_avg"] or 0), 1),
        },
        "changes": {
            "filled": filled,
            "prompt_changed": int(rows["prompt_changed"] or 0),
            "response_changed": int(rows["response_changed"] or 0),
            "unchanged": int(rows["unchanged"] or 0),
            "prompt_generated": int(rows["prompt_generated"] or 0),
            "response_generated": int(rows["response_generated"] or 0),
        },
        "composition": [
            {"key": "两侧完整", "before": before_complete, "after": after_complete},
            {"key": "缺输入", "before": int(rows["before_missing_prompt"] or 0), "after": int(rows["after_missing_prompt"] or 0)},
            {"key": "缺输出", "before": int(rows["before_missing_response"] or 0), "after": int(rows["after_missing_response"] or 0)},
            {"key": "两侧全空", "before": int(rows["before_pair"] or 0), "after": int(rows["after_pair"] or 0)},
        ],
        "prompt_lengths": [
            {
                "key": key,
                "before": int(length_maps["before_prompt"].get(key) or 0),
                "after": int(length_maps["after_prompt"].get(key) or 0),
            }
            for key in LENGTH_BUCKETS
        ],
        "response_lengths": [
            {
                "key": key,
                "before": int(length_maps["before_response"].get(key) or 0),
                "after": int(length_maps["after_response"].get(key) or 0),
            }
            for key in LENGTH_BUCKETS
        ],
    }
    COMPARE_CACHE[dataset_id] = {"stamp": stamp, "data": data}
    conn.execute(
        """UPDATE datasets SET compare_json=? WHERE id IN
            (SELECT id FROM datasets WHERE id=? AND xmin::text=? FOR UPDATE SKIP LOCKED)""",
        (json.dumps({"stamp": list(stamp), "data": data}, ensure_ascii=False), dataset_id, saved["version"] if saved else None),
    )
    conn.commit()
    return data


def dataset_export_blocked(conn: Connection, dataset_id: int) -> str:
    dataset = conn.execute("SELECT clean_status, name FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if dataset and dataset.get("clean_status") == "stale":
        return f"数据集 {dataset['name']} 的正文已变更，不能再作为最新训练数据导出"
    return ""
