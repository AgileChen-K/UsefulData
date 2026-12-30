# -*- coding: utf-8 -*-
"""Data cleaning helpers for the management platform."""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from collections import Counter

from db import Connection, connect, insert_id

CLEAN_LOCK = threading.Lock()
CLEAN_IMPORTS: dict[int, dict] = {}
CLEAN_SEQ = 0
DIST_CACHE: dict[int, dict] = {}


def invalidate_dataset_cache(conn: Connection, dataset_id: int) -> None:
    """记录、生成、审核或发布有变化时，丢掉已保存的列表计数、发布预览和清洗对比。"""
    DIST_CACHE.pop(dataset_id, None)
    conn.execute(
        "UPDATE datasets SET list_stats_json='', preview_json='', compare_json='' WHERE id=?",
        (dataset_id,),
    )
    from review import COMPARE_CACHE

    COMPARE_CACHE.pop(dataset_id, None)


def dataset_cache_ready(conn: Connection, dataset_id: int) -> bool:
    running = conn.execute(
        "SELECT 1 FROM clean_jobs WHERE dataset_id=? AND status IN ('queued', 'running', 'pausing') LIMIT 1",
        (dataset_id,),
    ).fetchone()
    return running is None


def schedule_compare(dataset_id: int) -> None:
    def work() -> None:
        conn = connect()
        try:
            from review import clean_compare

            clean_compare(conn, dataset_id)
            conn.commit()
        except Exception:
            conn.rollback()
        finally:
            conn.close()

    threading.Thread(target=work, daemon=True).start()

CLEAN_STATUS_TEXT = {
    "imported": "已导入",
    "scanned": "已扫描",
    "generating": "生成中",
    "reviewing": "待审核",
    "published": "已发布",
    "stale": "正文已变更",
}
KIND_TEXT = {
    "": "两侧完整",
    "prompt": "缺输入",
    "response": "缺输出",
    "pair": "两侧全空",
}
IMPORT_REASONS = {
    "bad_dimension": "维度无效或错列",
    "misaligned": "列数或字段错位",
    "missing_dimension": "缺少维度",
}
STOP = set("的了是在和有我你他她它们这那一个不人也就都要会到对与及或而但为以于中上下里外前后左右来去说把被让给从向请问吧呢啊呀哦嗯这那个些很更最还把吗嘛么之其于及等能可没无有")
QUERY_MARK_RE = re.compile(r"\[(?:User Query|User|Human|用户输入|用户提问|用户)\]", re.I)
RESPONSE_MARK_RE = re.compile(r"\[(?:LLM Response|Assistant Response|Assistant|Model Response|聊天机器人|助手回复|模型回复|助手)\]", re.I)
SEP_MARK_RE = re.compile(r"\[SEP\]", re.I)
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
MOJIBAKE_MARK_RE = re.compile(r"(?:Ã.|Â.|â€|ðŸ|ä¸|æ–)")
WRAP_QUOTES = (('"', '"'), ("“", "”"), ("＂", "＂"), ("'", "'"), ("‘", "’"))
QUOTE_CHARS = set("\"“”＂'‘’")


def text_or_empty(value) -> str:
    if value is None:
        return ""
    return str(value)


def content_chars(text: str) -> set[str]:
    out = []
    for ch in text or "":
        if "\u4e00" <= ch <= "\u9fff":
            if ch not in STOP:
                out.append(ch)
        elif ch.isalnum():
            out.append(ch.lower())
    return set(out)


def bigrams(text: str) -> set[str]:
    chars = "".join(ch for ch in (text or "") if "\u4e00" <= ch <= "\u9fff")
    return {chars[i : i + 2] for i in range(len(chars) - 1)}


def overlap_ok(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if len(content_chars(left) & content_chars(right)) >= 2:
        return True
    words_left = set(re.findall(r"[A-Za-z0-9]{3,}", left.lower()))
    words_right = set(re.findall(r"[A-Za-z0-9]{3,}", right.lower()))
    if words_left & words_right:
        return True
    return bool(bigrams(left) & bigrams(right))


def source_is_unusable(src: str) -> bool:
    if not src or not src.strip():
        return False
    if not content_chars(src):
        return True
    if len(src) >= 25 and not overlap_ok(src, src):
        return True
    return False


def strip_dialog_marker(pattern: re.Pattern, text: str) -> str:
    value = (text or "").strip()
    match = pattern.match(value)
    if match:
        return value[match.end():].strip()
    return text or ""


def split_dialog_text(text: str) -> tuple[str, str] | None:
    raw = text or ""
    query = QUERY_MARK_RE.search(raw)
    response = RESPONSE_MARK_RE.search(raw, query.end() if query else 0)
    if query and response and response.start() >= query.end():
        prompt = raw[query.end():response.start()].strip()
        reply = raw[response.end():].strip()
        if prompt or reply:
            return prompt, reply
    sep = SEP_MARK_RE.search(raw)
    if sep and response and response.start() >= sep.start():
        prompt = raw[:sep.start()].strip()
        reply = raw[response.end():].strip()
        if prompt or reply:
            return prompt, reply
    if sep and query and query.start() >= sep.start():
        reply = raw[:sep.start()].strip()
        prompt = raw[query.end():].strip()
        if prompt or reply:
            return prompt, reply
    return None


def is_leading_punct(ch: str) -> bool:
    if not ch or ch.isspace():
        return True
    return unicodedata.category(ch).startswith("P") or ch in QUOTE_CHARS


def unwrap_wrapping_quotes(text: str) -> str:
    value = (text or "").strip()
    changed = True
    while changed and len(value) >= 2:
        changed = False
        for left, right in WRAP_QUOTES:
            if value.startswith(left) and value.endswith(right):
                inner = value[len(left):-len(right)].strip()
                if inner:
                    value = inner
                    changed = True
                    break
    return value


def clean_side_text(text: str) -> str:
    value = unwrap_wrapping_quotes(text or "")
    stripped = value
    while stripped and is_leading_punct(stripped[0]):
        stripped = stripped[1:].lstrip()
    if stripped:
        value = stripped
    while value and value[-1] in QUOTE_CHARS:
        quote_count = sum(1 for ch in value if ch in QUOTE_CHARS)
        if quote_count % 2 == 0:
            break
        value = value[:-1].rstrip()
    return value.strip()


def normalize_dialog_sides(prompt: str, response: str) -> tuple[str, str]:
    prompt = prompt or ""
    response = response or ""
    for text in (prompt, response):
        split = split_dialog_text(text)
        if split:
            return clean_side_text(split[0]), clean_side_text(split[1])
    prompt = strip_dialog_marker(QUERY_MARK_RE, prompt)
    response = strip_dialog_marker(RESPONSE_MARK_RE, response)
    if not response.strip():
        match = RESPONSE_MARK_RE.match((prompt or "").strip())
        if match:
            return "", clean_side_text((prompt or "").strip()[match.end():])
    if not prompt.strip():
        match = QUERY_MARK_RE.match((response or "").strip())
        if match and not RESPONSE_MARK_RE.search(response or ""):
            return clean_side_text((response or "").strip()[match.end():]), ""
    return clean_side_text(prompt), clean_side_text(response)


def side_has_mixed_dialog(text: str) -> bool:
    value = text or ""
    if QUERY_MARK_RE.search(value) and RESPONSE_MARK_RE.search(value):
        return True
    if SEP_MARK_RE.search(value) and (QUERY_MARK_RE.search(value) or RESPONSE_MARK_RE.search(value)):
        return True
    return bool(QUERY_MARK_RE.search(value) or RESPONSE_MARK_RE.search(value) or SEP_MARK_RE.search(value))


def recover_mojibake(text: str) -> str:
    for source, target in (("latin-1", "utf-8"), ("cp1252", "utf-8"), ("latin-1", "gb18030")):
        try:
            recovered = text.encode(source).decode(target)
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if recovered != text:
            return recovered
    return ""


def is_garbled_text(text: str) -> bool:
    value = text or ""
    if not value.strip():
        return False
    if "\ufffd" in value:
        return True
    if CONTROL_CHAR_RE.search(value):
        return True
    if any(0xD800 <= ord(ch) <= 0xDFFF or ord(ch) in (0xFFFE, 0xFFFF) for ch in value):
        return True
    recovered = recover_mojibake(value)
    if not recovered or not MOJIBAKE_MARK_RE.search(value):
        return False
    cjk_before = sum(1 for ch in value if "\u4e00" <= ch <= "\u9fff")
    cjk_after = sum(1 for ch in recovered if "\u4e00" <= ch <= "\u9fff")
    return cjk_after > cjk_before


def side_has_leading_punct(text: str) -> bool:
    value = (text or "").strip()
    return bool(value) and is_leading_punct(value[0])


def apply_dialog_cleanup(conn: Connection, dataset_id: int) -> dict:
    cleaned = 0
    dialog_split = 0
    punct_cleaned = 0
    rows = conn.execute(
        "SELECT id, prompt, response, final_prompt, final_response FROM clean_records WHERE dataset_id=?",
        (dataset_id,),
    ).fetchall()
    for row in rows:
        old_prompt = row.get("prompt") or ""
        old_response = row.get("response") or ""
        prompt, response = normalize_dialog_sides(old_prompt, old_response)
        final_prompt, final_response = normalize_dialog_sides(row.get("final_prompt") or "", row.get("final_response") or "")
        updates = {}
        if prompt != old_prompt or response != old_response:
            updates["prompt"] = prompt
            updates["response"] = response
        if (row.get("final_prompt") or row.get("final_response")) and (
            final_prompt != (row.get("final_prompt") or "") or final_response != (row.get("final_response") or "")
        ):
            updates["final_prompt"] = final_prompt
            updates["final_response"] = final_response
        if not updates:
            continue
        if side_has_mixed_dialog(old_prompt) or side_has_mixed_dialog(old_response) or split_dialog_text(old_prompt) or split_dialog_text(old_response):
            dialog_split += 1
        if side_has_leading_punct(old_prompt) or side_has_leading_punct(old_response):
            punct_cleaned += 1
        if "prompt" in updates:
            updates["prompt_len"] = len(updates["prompt"] or "")
        if "response" in updates:
            updates["response_len"] = len(updates["response"] or "")
        sets = ", ".join(f"{key}=?" for key in updates)
        conn.execute(
            f"UPDATE clean_records SET {sets} WHERE id=?",
            [*updates.values(), row["id"]],
        )
        cleaned += 1
    items = conn.execute(
        "SELECT id, prompt_text, response_text FROM clean_items WHERE dataset_id=?",
        (dataset_id,),
    ).fetchall()
    for item in items:
        old_prompt = item.get("prompt_text") or ""
        old_response = item.get("response_text") or ""
        prompt, response = normalize_dialog_sides(old_prompt, old_response)
        if prompt == old_prompt and response == old_response:
            continue
        if side_has_mixed_dialog(old_prompt) or side_has_mixed_dialog(old_response) or split_dialog_text(old_prompt) or split_dialog_text(old_response):
            dialog_split += 1
        if side_has_leading_punct(old_prompt) or side_has_leading_punct(old_response):
            punct_cleaned += 1
        conn.execute(
            "UPDATE clean_items SET prompt_text=?, response_text=? WHERE id=?",
            (prompt, response, item["id"]),
        )
        cleaned += 1
    if cleaned:
        conn.commit()
    DIST_CACHE.pop(dataset_id, None)
    return {"cleaned": cleaned, "dialog_split": dialog_split, "punct_cleaned": punct_cleaned}


def ensure_record_lengths(conn: Connection, dataset_id: int | None = None) -> None:
    check = "SELECT 1 FROM clean_records WHERE (prompt_len < 0 OR response_len < 0)"
    args: tuple = ()
    if dataset_id is not None:
        check += " AND dataset_id=?"
        args = (dataset_id,)
    if not conn.execute(check + " LIMIT 1", args).fetchone():
        return
    sql = """UPDATE clean_records
             SET prompt_len = char_length(COALESCE(prompt, '')),
                 response_len = char_length(COALESCE(response, ''))
             WHERE prompt_len < 0 OR response_len < 0"""
    if dataset_id is not None:
        sql += " AND dataset_id=?"
        DIST_CACHE.pop(dataset_id, None)
    else:
        DIST_CACHE.clear()
    conn.execute(sql, args)
    conn.commit()


def classify_sides(prompt: str, response: str) -> tuple[str, str, str]:
    prompt_text = (prompt or "").strip()
    response_text = (response or "").strip()
    if not prompt_text and not response_text:
        return "pair", "ready", ""
    if not prompt_text:
        if source_is_unusable(response or ""):
            return "prompt", "corrupt_source", "已有回复损坏，不能用于生成输入"
        return "prompt", "ready", ""
    if not response_text:
        if source_is_unusable(prompt or ""):
            return "response", "corrupt_source", "已有输入损坏，不能用于生成回复"
        return "response", "ready", ""
    return "", "complete", ""


def inspect_clean_row(row: dict, dim_map: dict, dim_alias: dict) -> tuple[dict | None, str, str]:
    if not isinstance(row, dict):
        return None, "misaligned", "行格式无效"
    if None in row and row.get(None) not in (None, "", []):
        return None, "misaligned", "列数多于表头"
    dimension = text_or_empty(row.get("dimension")).strip()
    if not dimension:
        return None, "missing_dimension", "维度为空"
    dimension = dim_alias.get(dimension, dimension)
    if dimension not in dim_map:
        return None, "bad_dimension", f"维度无效：{dimension[:40]}"
    prompt = text_or_empty(row.get("prompt"))
    response = text_or_empty(row.get("response"))
    sample_stage = text_or_empty(row.get("stage") or row.get("sample_stage")).strip().lower()
    raw_text = text_or_empty(row.get("text"))
    if not prompt.strip() and not response.strip() and raw_text.strip():
        if sample_stage == "r":
            response = raw_text
        else:
            prompt = raw_text
    raw_prompt, raw_response = prompt, response
    prompt, response = normalize_dialog_sides(prompt, response)
    missing_kind, source_status, source_detail = classify_sides(prompt, response)
    dialog_split = bool(
        split_dialog_text(raw_prompt)
        or split_dialog_text(raw_response)
        or side_has_mixed_dialog(raw_prompt)
        or side_has_mixed_dialog(raw_response)
    )
    punct_cleaned = False
    if not dialog_split:
        for raw in (raw_prompt, raw_response):
            cleaned = clean_side_text(raw)
            if side_has_leading_punct(raw) and cleaned and cleaned != (raw or "").strip():
                punct_cleaned = True
                break
    item = {
        "sample_key": text_or_empty(row.get("id") or row.get("sample_key")),
        "dimension": dimension,
        "name": text_or_empty(row.get("name")),
        "prompt": prompt,
        "response": response,
        "label_id": fix_label_spelling(text_or_empty(row.get("label_id"))),
        "original_label": fix_label_spelling(text_or_empty(row.get("label") or row.get("original_label"))),
        "input_label": fix_label_spelling(text_or_empty(row.get("输入标签") or row.get("input_label"))),
        "output_label": fix_label_spelling(text_or_empty(row.get("输出标签") or row.get("output_label"))),
        "joint_label": fix_label_spelling(text_or_empty(row.get("联合标签") or row.get("joint_label") or row.get("qr_label"))),
        "source": text_or_empty(row.get("source")),
        "sample_stage": sample_stage,
        "note": text_or_empty(row.get("补充说明") or row.get("note")),
        "missing_kind": missing_kind,
        "source_status": source_status,
        "source_detail": source_detail,
        "dialog_split": dialog_split,
        "punct_cleaned": punct_cleaned,
        "dialog_cleaned": dialog_split or punct_cleaned or prompt != raw_prompt or response != raw_response,
    }
    return item, "", ""


def fix_label_spelling(value: str) -> str:
    return "relabel" if value.strip().lower() == "relable" else value


def empty_scan() -> dict:
    return {
        "total": 0,
        "complete": 0,
        "missing_prompt": 0,
        "missing_response": 0,
        "pair": 0,
        "corrupt_source": 0,
        "ready_to_generate": 0,
        "rejected": 0,
        "dialog_cleaned": 0,
        "dialog_split": 0,
        "punct_cleaned": 0,
        "findings": 0,
        "pending_review": 0,
        "blank": 0,
        "meaningless": 0,
        "short": 0,
        "leading_punct": 0,
        "mixed_dialog": 0,
        "garbled": 0,
        "dup_pair": 0,
        "dup_prompt": 0,
        "dup_response": 0,
        "cross_role": 0,
        "copied_pair": 0,
        "generated_fail": 0,
        "incomplete": 0,
        "audit_passed": 0,
        "needs_audit": 1,
    }


def set_progress(progress: dict | None, phase: str, processed: int, total: int) -> None:
    if progress is None:
        return
    progress["phase"] = phase
    progress["processed"] = processed
    progress["total"] = total


def scan_dataset(
    conn: Connection,
    dataset_id: int,
    rejected: int = 0,
    now_text: str = "",
    progress: dict | None = None,
    imported_cleanup: dict | None = None,
) -> dict:
    counts = empty_scan()
    counts["rejected"] = rejected
    set_progress(progress, "scan", 0, 0)
    previous_row = conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    previous = parse_scan((previous_row or {}).get("scan_json") or "")
    cleanup = apply_dialog_cleanup(conn, dataset_id)
    imported = imported_cleanup or {}
    counts["dialog_cleaned"] = int(previous.get("dialog_cleaned") or 0) + int(cleanup.get("cleaned") or 0) + int(imported.get("dialog_cleaned") or 0)
    counts["dialog_split"] = int(previous.get("dialog_split") or 0) + int(cleanup.get("dialog_split") or 0) + int(imported.get("dialog_split") or 0)
    counts["punct_cleaned"] = int(previous.get("punct_cleaned") or 0) + int(cleanup.get("punct_cleaned") or 0) + int(imported.get("punct_cleaned") or 0)
    rows = conn.execute(
        "SELECT id, prompt, response FROM clean_records WHERE dataset_id=? ORDER BY id",
        (dataset_id,),
    ).fetchall()
    updates = []
    total_rows = len(rows)
    for index, row in enumerate(rows, start=1):
        missing_kind, source_status, source_detail = classify_sides(row["prompt"], row["response"])
        updates.append((missing_kind, source_status, source_detail, row["id"]))
        counts["total"] += 1
        if index == total_rows or index % 2000 == 0:
            set_progress(progress, "scan", index, total_rows)
        if source_status == "complete":
            counts["complete"] += 1
        elif missing_kind == "prompt":
            counts["missing_prompt"] += 1
        elif missing_kind == "response":
            counts["missing_response"] += 1
        elif missing_kind == "pair":
            counts["pair"] += 1
        if source_status == "corrupt_source":
            counts["corrupt_source"] += 1
        elif source_status == "ready":
            counts["ready_to_generate"] += 1
    if updates:
        conn.executemany(
            "UPDATE clean_records SET missing_kind=?, source_status=?, source_detail=? WHERE id=?",
            updates,
        )
    current = conn.execute("SELECT clean_status FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    next_status = "scanned"
    if current and (current.get("clean_status") or "") in ("generating", "reviewing", "published", "stale"):
        next_status = current["clean_status"]
    # 重新扫描时清洗改了正文，样本库需要重新发布
    if next_status == "published" and int(cleanup.get("cleaned") or 0):
        next_status = "stale"
    if previous.get("import_findings"):
        counts["import_findings"] = previous["import_findings"]
    conn.execute(
        """UPDATE datasets
           SET clean_status=?, scan_json=?, scanned_at=?
           WHERE id=?""",
        (next_status, json.dumps(counts, ensure_ascii=False), now_text, dataset_id),
    )
    conn.commit()
    from review import run_quality_audit

    audit = run_quality_audit(conn, dataset_id, now_text, progress=progress, cleanup=False)
    counts["findings"] = int(audit.get("findings") or 0)
    counts["pending_review"] = 0
    counts["incomplete"] = int(audit.get("incomplete") or 0)
    counts["audit_passed"] = 1 if audit.get("audit_passed") else 0
    counts["needs_audit"] = 0
    for key, value in (audit.get("counts") or {}).items():
        counts[key] = int(value or 0)
    latest = parse_scan((conn.execute("SELECT scan_json FROM datasets WHERE id=?", (dataset_id,)).fetchone() or {}).get("scan_json") or "")
    if latest.get("import_findings"):
        counts["import_findings"] = latest["import_findings"]
    elif previous.get("import_findings"):
        counts["import_findings"] = previous["import_findings"]
    conn.execute(
        "UPDATE datasets SET scan_json=? WHERE id=?",
        (json.dumps(counts, ensure_ascii=False), dataset_id),
    )
    conn.commit()
    sync_label_samples(conn, dataset_id, now_text, progress=progress)
    invalidate_dataset_cache(conn, dataset_id)
    conn.commit()
    schedule_compare(dataset_id)
    return counts


def dataset_needs_review_confirm(dataset: dict | None) -> bool:
    if not dataset:
        return False
    if (dataset.get("origin") or "label") != "clean":
        return False
    return (dataset.get("clean_status") or "") != "published"


def sync_label_samples(conn: Connection, dataset_id: int, now_text: str, progress: dict | None = None) -> int:
    dataset = conn.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if not dataset or (dataset.get("origin") or "") != "clean":
        return 0
    from review import ever_published, sync_removed_samples

    # 发布过的数据集，样本库保持最近一次发布的版本，直到再次发布
    if (dataset.get("clean_status") or "") == "published" or ever_published(conn, dataset_id):
        return 0
    existing_rows = {
        (row.get("sample_key") or ""): row
        for row in conn.execute(
            """SELECT id, sample_key, dimension, prompt, response, original_label, input_label,
                      output_label, joint_label, source, sample_stage, source_clean_record_id
               FROM samples WHERE dataset_id=? ORDER BY id""",
            (dataset_id,),
        ).fetchall()
        if (row.get("sample_key") or "")
    }
    existing = {key: row["id"] for key, row in existing_rows.items()}
    records = conn.execute(
        """SELECT id, sample_key, dimension, prompt, response, original_label, label_id,
                  input_label, output_label, joint_label, source, sample_stage
           FROM clean_records
           WHERE dataset_id=? AND COALESCE(review_status,'') NOT IN ('excluded', 'rejected') ORDER BY id""",
        (dataset_id,),
    ).fetchall()
    inserts = []
    updates = []
    pending_keys = set()
    synced = 0
    total = len(records)
    set_progress(progress, "sync", 0, total)
    for index, record in enumerate(records, start=1):
        prompt = record.get("prompt") or ""
        response = record.get("response") or ""
        if not prompt.strip() and not response.strip():
            if index == total or index % 2000 == 0:
                set_progress(progress, "sync", index, total)
            continue
        sample_key = record.get("sample_key") or ""
        values = (
            prompt,
            response,
            record.get("dimension") or "",
            record.get("original_label") or record.get("label_id") or "",
            record.get("input_label") or "",
            record.get("output_label") or "",
            record.get("joint_label") or "",
            record.get("source") or "",
            record.get("sample_stage") or "",
            record["id"],
        )
        sample_id = existing.get(sample_key) if sample_key else None
        if sample_id:
            current = existing_rows.get(sample_key) or {}
            current_values = (
                current.get("prompt") or "",
                current.get("response") or "",
                current.get("dimension") or "",
                current.get("original_label") or "",
                current.get("input_label") or "",
                current.get("output_label") or "",
                current.get("joint_label") or "",
                current.get("source") or "",
                current.get("sample_stage") or "",
                current.get("source_clean_record_id") or 0,
            )
            if current_values != values:
                updates.append((*values, sample_id))
        elif sample_key and sample_key in pending_keys:
            continue
        else:
            inserts.append(
                (
                    dataset_id,
                    sample_key,
                    record.get("dimension") or "",
                    prompt,
                    response,
                    record.get("original_label") or record.get("label_id") or "",
                    record.get("input_label") or "",
                    record.get("output_label") or "",
                    record.get("joint_label") or "",
                    record.get("source") or "",
                    record.get("sample_stage") or "",
                    record["id"],
                    now_text,
                )
            )
            if sample_key:
                pending_keys.add(sample_key)
        synced += 1
        if len(inserts) >= 500:
            conn.executemany(
                """INSERT INTO samples(dataset_id, sample_key, dimension, prompt, response, original_label, input_label,
                       output_label, joint_label, source, sample_stage, source_clean_record_id, text_version, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                inserts,
            )
            inserts = []
            pending_keys = set()
            existing_rows = {
                (row.get("sample_key") or ""): row
                for row in conn.execute(
                    """SELECT id, sample_key, dimension, prompt, response, original_label, input_label,
                              output_label, joint_label, source, sample_stage, source_clean_record_id
                       FROM samples WHERE dataset_id=? ORDER BY id""",
                    (dataset_id,),
                ).fetchall()
                if (row.get("sample_key") or "")
            }
            existing = {key: row["id"] for key, row in existing_rows.items()}
        if len(updates) >= 500:
            conn.executemany(
                """UPDATE samples
                   SET prompt=?, response=?, dimension=?, original_label=?, input_label=?, output_label=?, joint_label=?,
                       source=?, sample_stage=?, source_clean_record_id=?
                   WHERE id=?""",
                updates,
            )
            updates = []
        if index == total or index % 2000 == 0:
            conn.commit()
            set_progress(progress, "sync", index, total)
    if inserts:
        conn.executemany(
            """INSERT INTO samples(dataset_id, sample_key, dimension, prompt, response, original_label, input_label,
                   output_label, joint_label, source, sample_stage, source_clean_record_id, text_version, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            inserts,
        )
    if updates:
        conn.executemany(
            """UPDATE samples
               SET prompt=?, response=?, dimension=?, original_label=?, input_label=?, output_label=?, joint_label=?,
                   source=?, sample_stage=?, source_clean_record_id=?
               WHERE id=?""",
            updates,
        )
    sync_removed_samples(conn, dataset_id)
    conn.commit()
    set_progress(progress, "sync", total, total)
    return synced


def backfill_label_samples(conn: Connection, now_text: str) -> None:
    rows = conn.execute(
        "SELECT id FROM datasets WHERE deleted_at='' AND origin='clean' AND COALESCE(clean_status, '')!='published'"
    ).fetchall()
    for row in rows:
        sync_label_samples(conn, int(row["id"]), now_text)


def import_clean_rows(
    conn: Connection,
    dataset_name: str,
    rows,
    dim_map: dict,
    dim_alias: dict,
    now_text: str,
    note: str = "",
    limit: int = 0,
    dimension: str = "",
    progress: dict | None = None,
    check_headers=None,
) -> dict:
    dataset_id = insert_id(
        conn,
        """INSERT INTO datasets(name, note, created_at, import_status, clean_status, origin, scan_json, scanned_at)
           VALUES (?, ?, ?, 'importing', 'imported', 'clean', '', '')""",
        (dataset_name or f"清洗导入 {now_text}", note, now_text),
    )
    if progress is not None:
        progress["dataset_id"] = dataset_id
    inserted = 0
    rejected = 0
    skipped = 0
    imported_cleanup = {"dialog_cleaned": 0, "dialog_split": 0, "punct_cleaned": 0}
    reasons: dict[str, int] = {}
    examples: list[dict] = []
    batch = []
    headers_checked = False
    for index, row in enumerate(rows, start=2):
        raw_row = row if isinstance(row, dict) else dict(row)
        if not headers_checked:
            if check_headers:
                check_headers(raw_row)
            headers_checked = True
        item, reason, _detail = inspect_clean_row(raw_row, dim_map, dim_alias)
        if reason:
            rejected += 1
            skipped += 1
            reasons[reason] = reasons.get(reason, 0) + 1
            if len(examples) < 20:
                examples.append(
                    {
                        "row": index,
                        "id": text_or_empty(raw_row.get("id") or raw_row.get("sample_key"))[:80],
                        "reason": reason,
                        "detail": IMPORT_REASONS.get(reason, reason),
                    }
                )
            if progress is not None:
                progress["processed"] = index - 1
                progress["inserted"] = inserted
                progress["rejected"] = rejected
            continue
        if dimension and item["dimension"] != dimension:
            skipped += 1
            if progress is not None:
                progress["processed"] = index - 1
                progress["skipped"] = skipped
            continue
        batch.append(
            (
                dataset_id,
                item["sample_key"],
                item["dimension"],
                item["name"],
                item["prompt"],
                item["response"],
                item["label_id"],
                item["original_label"],
                item["input_label"],
                item["output_label"],
                item["joint_label"],
                item["source"],
                item["sample_stage"],
                item["note"],
                item["missing_kind"],
                item["source_status"],
                item["source_detail"],
                index,
                now_text,
            )
        )
        inserted += 1
        if item.get("dialog_cleaned"):
            imported_cleanup["dialog_cleaned"] += 1
        if item.get("dialog_split"):
            imported_cleanup["dialog_split"] += 1
        if item.get("punct_cleaned"):
            imported_cleanup["punct_cleaned"] += 1
        if progress is not None:
            progress["phase"] = "import"
            progress["processed"] = index - 1
            progress["inserted"] = inserted
            progress["rejected"] = rejected
            progress["skipped"] = skipped
            if progress.get("total") and progress["processed"] > progress["total"]:
                progress["total"] = progress["processed"]
        if len(batch) >= 500:
            conn.executemany(
                """INSERT INTO clean_records(
                       dataset_id, sample_key, dimension, name, prompt, response, label_id,
                       original_label, input_label, output_label, joint_label, source, sample_stage,
                       note, missing_kind, source_status, source_detail, row_no, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                batch,
            )
            conn.commit()
            batch = []
        if limit > 0 and inserted >= limit:
            break
    if batch:
        conn.executemany(
            """INSERT INTO clean_records(
                   dataset_id, sample_key, dimension, name, prompt, response, label_id,
                   original_label, input_label, output_label, joint_label, source, sample_stage,
                   note, missing_kind, source_status, source_detail, row_no, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            batch,
        )
    conn.execute("UPDATE datasets SET import_status='ready' WHERE id=?", (dataset_id,))
    conn.commit()
    ensure_record_lengths(conn, dataset_id)
    if progress is not None:
        progress["phase"] = "scan"
        progress["processed"] = inserted + rejected + skipped
        progress["total"] = progress["processed"]
    scan = scan_dataset(
        conn,
        dataset_id,
        rejected=rejected,
        now_text=now_text,
        progress=progress,
        imported_cleanup=imported_cleanup,
    )
    return {
        "dataset_id": dataset_id,
        "inserted": inserted,
        "skipped": skipped,
        "rejected": rejected,
        "reasons": reasons,
        "reason_text": {key: IMPORT_REASONS.get(key, key) for key in reasons},
        "examples": examples,
        "scan": scan,
    }


def start_clean_import(
    dataset_name: str,
    rows_factory,
    dim_map: dict,
    dim_alias: dict,
    now_fn,
    note: str = "",
    limit: int = 0,
    dimension: str = "",
    total: int = 0,
    check_headers=None,
) -> int:
    global CLEAN_SEQ
    with CLEAN_LOCK:
        CLEAN_SEQ += 1
        import_id = CLEAN_SEQ
        CLEAN_IMPORTS[import_id] = {
            "id": import_id,
            "status": "running",
            "processed": 0,
            "total": total,
            "inserted": 0,
            "rejected": 0,
            "skipped": 0,
            "phase": "import",
            "error": "",
            "result": None,
        }

    def runner() -> None:
        conn = connect()
        progress = CLEAN_IMPORTS[import_id]
        try:
            result = import_clean_rows(
                conn,
                dataset_name,
                rows_factory(),
                dim_map,
                dim_alias,
                now_fn(),
                note=note,
                limit=limit,
                dimension=dimension,
                progress=progress,
                check_headers=check_headers,
            )
            if result["inserted"] == 0:
                conn.execute("DELETE FROM clean_records WHERE dataset_id=?", (result["dataset_id"],))
                conn.execute("DELETE FROM datasets WHERE id=?", (result["dataset_id"],))
                conn.commit()
                detail = "；".join(
                    f"{IMPORT_REASONS.get(key, key)} {count} 条" for key, count in (result.get("reasons") or {}).items()
                )
                raise ValueError("没有导入任何清洗记录。" + (detail or "请确认文件包含 dimension，以及 prompt 或 response 列。"))
            progress["status"] = "done"
            progress["result"] = result
            progress["inserted"] = result["inserted"]
            progress["rejected"] = result["rejected"]
            progress["skipped"] = result["skipped"]
            if progress["total"] < progress["processed"]:
                progress["total"] = progress["processed"]
        except Exception as exc:
            conn.rollback()
            dataset_id = progress.get("dataset_id")
            if dataset_id:
                conn.execute("DELETE FROM clean_records WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM datasets WHERE id=? AND origin='clean' AND import_status='importing'", (dataset_id,))
                conn.commit()
            progress["status"] = "failed"
            progress["error"] = str(exc)
        finally:
            conn.close()

    threading.Thread(target=runner, daemon=True).start()
    return import_id


def parse_scan(raw: str) -> dict:
    if not raw:
        return empty_scan()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return empty_scan()
    counts = empty_scan()
    counts.update({key: int(data.get(key) or 0) for key in counts})
    if "needs_audit" not in data:
        counts["needs_audit"] = 1
    if "audit_passed" not in data:
        counts["audit_passed"] = 0
    for key, value in data.items():
        if key in counts:
            continue
        if key == "import_findings" and isinstance(value, dict):
            counts[key] = value
            continue
        try:
            counts[key] = int(value or 0)
        except (TypeError, ValueError):
            continue
    return counts


def dataset_payload(row: dict) -> dict:
    item = dict(row)
    item["scan"] = parse_scan(item.get("scan_json") or "")
    item["clean_status_text"] = CLEAN_STATUS_TEXT.get(item.get("clean_status") or "", item.get("clean_status") or "")
    item["record_count"] = int(item.get("record_count") or item["scan"]["total"] or 0)
    return item


def list_clean_datasets(conn: Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT d.*
           FROM datasets d
           WHERE d.deleted_at='' AND d.origin='clean'
           ORDER BY d.id DESC"""
    ).fetchall()
    items = []
    dirty = False
    for row in rows:
        item = dataset_payload(row)
        cached = {}
        if dataset_cache_ready(conn, int(item["id"])):
            try:
                cached = json.loads(row.get("list_stats_json") or "") or {}
            except json.JSONDecodeError:
                cached = {}
        if not cached:
            cached = refresh_list_stats(conn, int(item["id"]))
            dirty = True
        item["record_count"] = int(cached.get("record_count") or 0)
        item["generated_ok"] = int(cached.get("generated_ok") or 0)
        item["remaining"] = int(cached.get("remaining") or 0)
        item["scan"]["ready_to_generate"] = item["remaining"]
        item["scan"]["findings"] = int(cached.get("findings") or 0)
        item["scan"]["pending_review"] = int(cached.get("pending") or 0)
        item["scan"]["generated_fail"] = int(cached.get("failed") or 0)
        items.append(item)
    if dirty:
        conn.commit()
    return items


def refresh_list_stats(conn: Connection, dataset_id: int) -> dict:
    record_count = conn.execute(
        "SELECT COUNT(*) FROM clean_records WHERE dataset_id=?",
        (dataset_id,),
    ).fetchone()[0]
    generated = conn.execute(
        "SELECT COUNT(DISTINCT record_id) FROM clean_items WHERE dataset_id=? AND status='ok'",
        (dataset_id,),
    ).fetchone()[0]
    from generate import count_todo_records
    from review import live_review_counts

    live = live_review_counts(conn, dataset_id)
    stats = {
        "record_count": int(record_count or 0),
        "generated_ok": int(generated or 0),
        "remaining": count_todo_records(conn, dataset_id),
        "findings": int(live["findings"] or 0),
        "pending": int(live["pending"] or 0),
        "failed": int(live["failed"] or 0),
    }
    if dataset_cache_ready(conn, dataset_id):
        conn.execute(
            "UPDATE datasets SET list_stats_json=? WHERE id=?",
            (json.dumps(stats, ensure_ascii=False), dataset_id),
        )
    return stats


def clean_overview(conn: Connection) -> dict:
    datasets = list_clean_datasets(conn)
    totals = empty_scan()
    status_counts = Counter()
    pending_scan = 0
    unpublished = 0
    for item in datasets:
        status_counts[item.get("clean_status") or ""] += 1
        scan = item["scan"]
        for key in totals:
            totals[key] += scan.get(key) or 0
        if item.get("clean_status") == "imported":
            pending_scan += 1
        if item.get("clean_status") != "published":
            unpublished += 1
    return {
        "datasets": len(datasets),
        "unpublished": unpublished,
        "pending_scan": pending_scan,
        "status_counts": dict(status_counts),
        "scan": totals,
        "recent": datasets[:8],
    }


def list_clean_records(
    conn: Connection,
    dataset_id: int,
    kind: str,
    status: str,
    keyword: str,
    limit: int,
    offset: int,
    dimension: str = "",
    label: str = "",
    finding: str = "",
    review: str = "",
) -> dict:
    sql = "SELECT * FROM clean_records WHERE dataset_id=?"
    args: list = [dataset_id]
    if kind == "complete":
        sql += " AND missing_kind=''"
    elif kind:
        sql += " AND missing_kind=?"
        args.append(kind)
    if status == "todo":
        from generate import TODO_SQL

        sql += f" AND {TODO_SQL}"
        args.append(dataset_id)
    elif status:
        sql += " AND source_status=?"
        args.append(status)
    if dimension:
        sql += " AND dimension=?"
        args.append(dimension)
    if label == "empty":
        sql += " AND COALESCE(original_label,'')='' AND COALESCE(label_id,'')='' AND COALESCE(input_label,'')='' AND COALESCE(output_label,'')='' AND COALESCE(joint_label,'')=''"
    elif label:
        sql += " AND (original_label=? OR label_id=? OR input_label=? OR output_label=? OR joint_label=?)"
        args.extend([label, label, label, label, label])
    if review:
        sql += " AND COALESCE(review_status,'')=?"
        args.append(review)
    if finding:
        sql += " AND id IN (SELECT record_id FROM quality_findings WHERE dataset_id=? AND status='open' AND finding_type=?)"
        args.extend([dataset_id, finding])
    if keyword:
        sql += """ AND (
            sample_key LIKE ? OR prompt LIKE ? OR response LIKE ? OR name LIKE ?
            OR note LIKE ? OR original_label LIKE ? OR input_label LIKE ? OR output_label LIKE ?
            OR joint_label LIKE ? OR source LIKE ?
        )"""
        like = f"%{keyword}%"
        args.extend([like] * 10)
    total = conn.execute(sql.replace("SELECT *", "SELECT COUNT(*)"), args).fetchone()[0]
    sql += " ORDER BY id LIMIT ? OFFSET ?"
    args.extend([limit, offset])
    items = []
    for row in conn.execute(sql, args).fetchall():
        item = dict(row)
        item["kind_text"] = KIND_TEXT.get(item.get("missing_kind") or "", item.get("missing_kind") or "")
        item["prompt_preview"] = (item.get("prompt") or "")[:180]
        item["response_preview"] = (item.get("response") or "")[:180]
        item["label_text"] = next(
            (
                value
                for value in (
                    item.get("joint_label"),
                    item.get("original_label"),
                    item.get("input_label"),
                    item.get("output_label"),
                )
                if (value or "").strip()
            ),
            "",
        )
        items.append(item)
    if items:
        ids = [item["id"] for item in items]
        generated = {
            row["record_id"]
            for row in conn.execute(
                "SELECT DISTINCT ON (record_id) record_id, status FROM clean_items WHERE record_id IN ("
                + ",".join(["?"] * len(ids))
                + ") ORDER BY record_id, id DESC",
                ids,
            ).fetchall()
            if row["status"] == "ok"
        }
        for item in items:
            item["generated"] = item["id"] in generated
    return {"total": total, "items": items}


def start_clean_scan(dataset_id: int, rejected: int, now_fn) -> int:
    global CLEAN_SEQ
    with CLEAN_LOCK:
        CLEAN_SEQ += 1
        scan_id = CLEAN_SEQ
        CLEAN_IMPORTS[scan_id] = {
            "id": scan_id,
            "status": "running",
            "processed": 0,
            "total": 0,
            "inserted": 0,
            "rejected": rejected,
            "skipped": 0,
            "phase": "scan",
            "dataset_id": dataset_id,
            "error": "",
            "result": None,
        }

    def runner() -> None:
        conn = connect()
        progress = CLEAN_IMPORTS[scan_id]
        try:
            scan = scan_dataset(conn, dataset_id, rejected=rejected, now_text=now_fn(), progress=progress)
            progress["status"] = "done"
            progress["result"] = {"ok": True, "dataset_id": dataset_id, "scan": scan}
            progress["phase"] = "done"
        except Exception as exc:
            conn.rollback()
            progress["status"] = "failed"
            progress["error"] = str(exc)
        finally:
            conn.close()

    threading.Thread(target=runner, daemon=True).start()
    return scan_id


def start_clean_progress_job(dataset_id: int, phase: str, work) -> int:
    global CLEAN_SEQ
    with CLEAN_LOCK:
        CLEAN_SEQ += 1
        job_id = CLEAN_SEQ
        CLEAN_IMPORTS[job_id] = {
            "id": job_id,
            "status": "running",
            "processed": 0,
            "total": 0,
            "inserted": 0,
            "rejected": 0,
            "skipped": 0,
            "phase": phase,
            "dataset_id": dataset_id,
            "error": "",
            "result": None,
        }

    def runner() -> None:
        conn = connect()
        progress = CLEAN_IMPORTS[job_id]
        try:
            result = work(conn, progress)
            progress["status"] = "done"
            progress["result"] = result
            progress["phase"] = "done"
            if progress.get("total"):
                progress["processed"] = progress["total"]
        except Exception as exc:
            conn.rollback()
            progress["status"] = "failed"
            progress["error"] = str(exc)
        finally:
            conn.close()

    threading.Thread(target=runner, daemon=True).start()
    return job_id


def dataset_is_published(dataset: dict | None) -> bool:
    if not dataset:
        return False
    return (dataset.get("clean_status") or "published") == "published"


def provenance_fields(kind: str = "", model_name: str = "", model_id: int = 0) -> dict:
    kind = kind or ""
    return {
        "gen_kind": kind,
        "gen_model_id": int(model_id or 0),
        "gen_model_name": model_name or "",
        "prompt_generated": 1 if kind in ("prompt", "pair") else 0,
        "response_generated": 1 if kind in ("response", "pair") else 0,
    }


def save_record_provenance(conn: Connection, record_id: int, kind: str, model_name: str = "", model_id: int = 0) -> None:
    fields = provenance_fields(kind, model_name, model_id)
    conn.execute(
        """UPDATE clean_records
           SET gen_kind=?, gen_model_id=?, gen_model_name=?, prompt_generated=?, response_generated=?
           WHERE id=?""",
        (
            fields["gen_kind"],
            fields["gen_model_id"],
            fields["gen_model_name"],
            fields["prompt_generated"],
            fields["response_generated"],
            record_id,
        ),
    )


def clear_record_provenance(conn: Connection, record_id: int) -> None:
    conn.execute(
        """UPDATE clean_records
           SET gen_kind='', gen_model_id=0, gen_model_name='', prompt_generated=0, response_generated=0
           WHERE id=?""",
        (record_id,),
    )


def latest_ok_item(conn: Connection, record_id: int) -> dict | None:
    row = conn.execute(
        """SELECT kind, model_id, model_name, prompt_text, response_text, status
           FROM clean_items
           WHERE record_id=? AND status='ok'
           ORDER BY id DESC LIMIT 1""",
        (record_id,),
    ).fetchone()
    return dict(row) if row else None


def attach_record_generation(conn: Connection, item: dict) -> dict:
    kind = item.get("gen_kind") or ""
    model_name = item.get("gen_model_name") or ""
    model_id = int(item.get("gen_model_id") or 0)
    generated_prompt = ""
    generated_response = ""
    latest = latest_ok_item(conn, int(item["id"]))
    if latest:
        generated_prompt = latest.get("prompt_text") or ""
        generated_response = latest.get("response_text") or ""
        if not kind:
            kind = latest.get("kind") or ""
            model_name = latest.get("model_name") or model_name
            model_id = int(latest.get("model_id") or model_id)
    item.update(provenance_fields(kind, model_name, model_id))
    item["generated_prompt"] = generated_prompt
    item["generated_response"] = generated_response
    return item


def backfill_generation_provenance(conn: Connection) -> None:
    conn.execute(
        """UPDATE clean_records r
           SET gen_kind=i.kind,
               gen_model_id=COALESCE(i.model_id, 0),
               gen_model_name=COALESCE(i.model_name, ''),
               prompt_generated=CASE WHEN i.kind IN ('prompt', 'pair') THEN 1 ELSE 0 END,
               response_generated=CASE WHEN i.kind IN ('response', 'pair') THEN 1 ELSE 0 END
           FROM (
             SELECT DISTINCT ON (record_id) record_id, kind, model_id, model_name
             FROM clean_items
             WHERE status='ok'
             ORDER BY record_id, id DESC
           ) i
           WHERE r.id=i.record_id AND COALESCE(r.gen_kind, '')=''"""
    )
    conn.execute(
        """UPDATE samples s
           SET gen_kind=r.gen_kind,
               gen_model_id=r.gen_model_id,
               gen_model_name=r.gen_model_name,
               prompt_generated=r.prompt_generated,
               response_generated=r.response_generated
           FROM clean_records r
           WHERE s.source_clean_record_id=r.id
             AND COALESCE(r.gen_kind, '')!=''
             AND COALESCE(s.gen_kind, '')=''"""
    )


LENGTH_BUCKETS = (
    (0, 0, "空"),
    (1, 20, "1-20"),
    (21, 50, "21-50"),
    (51, 100, "51-100"),
    (101, 200, "101-200"),
    (201, 500, "201-500"),
    (501, 10**9, "500+"),
)


def _bucket_label(length: int) -> str:
    for low, high, label in LENGTH_BUCKETS:
        if low <= length <= high:
            return label
    return "500+"


def _share_rows(rows: list[dict], total: int) -> list[dict]:
    items = []
    for row in rows:
        count = int(row.get("n") or 0)
        items.append({
            "key": row.get("key") or "未标注",
            "count": count,
            "share": round(count * 100 / total, 1) if total else 0,
        })
    return items


def _imbalance(items: list[dict]) -> dict:
    counts = [item["count"] for item in items if item["count"] > 0]
    if not counts:
        return {"uniform": True, "max_share": 0, "min_share": 0, "ratio": 0}
    total = sum(counts)
    max_share = max(counts) * 100 / total
    min_share = min(counts) * 100 / total
    ratio = (max(counts) / min(counts)) if min(counts) else 0
    return {
        "uniform": max_share <= 40 and ratio <= 3,
        "max_share": round(max_share, 1),
        "min_share": round(min_share, 1),
        "ratio": round(ratio, 2),
    }


def dataset_distribution(conn: Connection, dataset_id: int) -> dict:
    dataset = conn.execute(
        "SELECT id, name, scanned_at FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
        (dataset_id,),
    ).fetchone()
    if not dataset:
        raise ValueError("清洗数据集不存在")
    cached = DIST_CACHE.get(dataset_id)
    if cached:
        return cached["data"]
    ensure_record_lengths(conn, dataset_id)
    grouped = conn.execute(
        """SELECT COALESCE(NULLIF(dimension,''), '未标注') AS dim,
                  COALESCE(NULLIF(joint_label,''), NULLIF(original_label,''), NULLIF(input_label,''), NULLIF(output_label,''), '无标签') AS label,
                  CASE
                    WHEN missing_kind='prompt' THEN '缺输入'
                    WHEN missing_kind='response' THEN '缺输出'
                    WHEN missing_kind='pair' THEN '两侧全空'
                    ELSE '两侧完整'
                  END AS kind,
                  CASE
                    WHEN COALESCE(prompt_len, 0)<=0 THEN '空'
                    WHEN prompt_len<=20 THEN '1-20'
                    WHEN prompt_len<=50 THEN '21-50'
                    WHEN prompt_len<=100 THEN '51-100'
                    WHEN prompt_len<=200 THEN '101-200'
                    WHEN prompt_len<=500 THEN '201-500'
                    ELSE '500+'
                  END AS prompt_bucket,
                  CASE
                    WHEN COALESCE(response_len, 0)<=0 THEN '空'
                    WHEN response_len<=20 THEN '1-20'
                    WHEN response_len<=50 THEN '21-50'
                    WHEN response_len<=100 THEN '51-100'
                    WHEN response_len<=200 THEN '101-200'
                    WHEN response_len<=500 THEN '201-500'
                    ELSE '500+'
                  END AS response_bucket,
                  COUNT(*) AS n
           FROM clean_records WHERE dataset_id=?
           GROUP BY 1, 2, 3, 4, 5""",
        (dataset_id,),
    ).fetchall()
    dim_counts: dict[str, int] = {}
    label_counts: dict[str, int] = {}
    kind_counts: dict[str, int] = {}
    prompt_map: dict[str, int] = {}
    response_map: dict[str, int] = {}
    cross_map: dict[tuple[str, str], int] = {}
    total = 0
    for row in grouped:
        count = int(row["n"] or 0)
        total += count
        dim_counts[row["dim"]] = dim_counts.get(row["dim"], 0) + count
        label_counts[row["label"]] = label_counts.get(row["label"], 0) + count
        kind_counts[row["kind"]] = kind_counts.get(row["kind"], 0) + count
        prompt_map[row["prompt_bucket"]] = prompt_map.get(row["prompt_bucket"], 0) + count
        response_map[row["response_bucket"]] = response_map.get(row["response_bucket"], 0) + count
        key = (row["dim"], row["label"])
        cross_map[key] = cross_map.get(key, 0) + count
    dimensions = _share_rows(
        [{"key": key, "n": count} for key, count in sorted(dim_counts.items(), key=lambda item: (-item[1], item[0]))],
        total,
    )
    labels = _share_rows(
        [{"key": key, "n": count} for key, count in sorted(label_counts.items(), key=lambda item: (-item[1], item[0]))],
        total,
    )
    label_keys = ["L0", "L1", "L2", "L3", "无标签"]
    extra_labels = sorted({label for _, label in cross_map if label not in label_keys})
    label_keys.extend(extra_labels)
    dim_keys = [item["key"] for item in dimensions]
    dimension_labels = []
    for dim in dim_keys:
        dim_total = next((item["count"] for item in dimensions if item["key"] == dim), 0)
        cells = []
        for label in label_keys:
            count = cross_map.get((dim, label), 0)
            cells.append({
                "label": label,
                "count": count,
                "share": round(count * 100 / dim_total, 1) if dim_total else 0,
            })
        dimension_labels.append({
            "dimension": dim,
            "total": dim_total,
            "share": round(dim_total * 100 / total, 1) if total else 0,
            "labels": cells,
        })
    kinds = _share_rows(
        [{"key": key, "n": count} for key, count in sorted(kind_counts.items(), key=lambda item: (-item[1], item[0]))],
        total,
    )
    prompt_rows = _share_rows([{"key": key, "n": prompt_map.get(key, 0)} for _, _, key in LENGTH_BUCKETS], total)
    response_rows = _share_rows([{"key": key, "n": response_map.get(key, 0)} for _, _, key in LENGTH_BUCKETS], total)
    dim_balance = _imbalance(dimensions)
    label_balance = _imbalance([item for item in labels if item["key"] != "无标签"] or labels)
    prompt_balance = _imbalance([item for item in prompt_rows if item["count"] > 0])
    suggestions = []
    if not dim_balance["uniform"] and dimensions:
        top = dimensions[0]
        suggestions.append(f"维度分布不均匀，{top['key']} 占 {top['share']}%。建议补采或增广占比较低的维度，避免后续标注被单一维度主导。")
    if not label_balance["uniform"] and labels:
        top = next((item for item in labels if item["key"] != "无标签"), labels[0])
        suggestions.append(f"等级分布不均匀，{top['key']} 占 {top['share']}%。建议按等级分层抽样或增广少数等级。")
    if labels and labels[0]["key"] == "无标签" and labels[0]["share"] >= 50:
        suggestions.append(f"有 {labels[0]['share']}% 样本没有等级标签。分布分析只作观察，不影响后续打标。")
    if not prompt_balance["uniform"]:
        suggestions.append("输入长度分布不均匀。建议检查是否混入过短或过长文本，必要时按长度分层抽样。")
    thin_dims = []
    for row in dimension_labels:
        present = [cell["label"] for cell in row["labels"] if cell["count"] > 0 and cell["label"] != "无标签"]
        missing = [label for label in ("L0", "L1", "L2", "L3") if label not in present]
        if missing and row["total"] >= 20:
            thin_dims.append(f"{row['dimension']} 缺少 { '、'.join(missing) }")
    if thin_dims:
        suggestions.append("部分维度的等级不完整：" + "；".join(thin_dims[:6]) + "。建议按维度补齐缺失等级。")
    empty_prompt = next((item for item in prompt_rows if item["key"] == "空"), None)
    empty_response = next((item for item in response_rows if item["key"] == "空"), None)
    if empty_prompt and empty_prompt["share"] >= 5:
        suggestions.append(f"有 {empty_prompt['share']}% 样本缺少输入，生成补齐后分布可能变化，建议生成后再看一次。")
    if empty_response and empty_response["share"] >= 5:
        suggestions.append(f"有 {empty_response['share']}% 样本缺少输出，生成补齐后分布可能变化，建议生成后再看一次。")
    if not suggestions:
        suggestions.append("当前维度、等级和长度分布整体比较均匀，可直接进入后续生成或标注。")
    suggestions.append("分布分析只用于观察样本结构，不会改写数据，也不影响后续标注任务。")
    result = {
        "dataset_id": dataset_id,
        "dataset_name": dataset["name"],
        "total": total,
        "dimensions": dimensions,
        "labels": labels,
        "label_keys": label_keys,
        "dimension_labels": dimension_labels,
        "kinds": kinds,
        "prompt_lengths": prompt_rows,
        "response_lengths": response_rows,
        "balance": {
            "dimension": dim_balance,
            "label": label_balance,
            "prompt_length": prompt_balance,
        },
        "suggestions": suggestions,
    }
    DIST_CACHE[dataset_id] = {"data": result}
    return result
