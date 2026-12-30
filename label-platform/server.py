# -*- coding: utf-8 -*-
"""Local platform for secondary safety labeling."""
from __future__ import annotations

import csv
import io
import json
import random
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from access import is_allowed, lan_ip, load_password
from clean import (
    CLEAN_IMPORTS,
    clean_overview,
    backfill_label_samples,
    dataset_is_published,
    dataset_needs_review_confirm,
    list_clean_datasets,
    attach_record_generation,
    backfill_generation_provenance,
    list_clean_records,
    dataset_distribution,
    DIST_CACHE,
    ensure_record_lengths,
    start_clean_scan,
    start_clean_progress_job,
    scan_dataset,
    start_clean_import,
)
from review import (
    apply_review,
    dataset_export_blocked,
    mark_finding,
    publish_dataset,
    publish_preview,
    regen_open_findings,
    review_queue,
    run_quality_audit,
    handle_finding,
    resolve_findings,
    restore_records,
    mark_stale_labels,
    backfill_finding_hash,
    pass_audit,
    label_compare,
    clean_compare,
)
from generate import (
    cancel_generation_job,
    create_generation_job,
    delete_generation_job,
    generation_targets,
    import_checkpoint,
    job_payload as generation_job_payload,
    list_generation_items,
    list_generation_jobs,
    pause_generation_job,
    pause_running_jobs_on_startup,
    resume_generation_job,
    seed_gen_prompts,
    GEN_PROMPT_KINDS,
    clean_model_extra,
    request_extra,
    thinking_variants,
)
from gold import (
    drop_check,
    effective_label_sql,
    gold_action,
    gold_check_items,
    gold_overview,
    mark_manual_check,
    reset_check,
    stale_scope_sql,
)
from db import (
    Connection,
    backup_database,
    connect,
    ensure_database,
    grant_app_privileges,
    insert_id,
    migrate_sqlite_if_needed,
)

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PROMPT_SRC = ROOT.parent / "prompt"
CSV_SRC = ROOT.parent / "csv"
JSONL_SRC = ROOT.parent / "源数据"
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"
TEMPLATE_FILES = {
    "csv": ("upload_template.csv", "text/csv; charset=utf-8"),
    "json": ("upload_template.json", "application/json; charset=utf-8"),
    "jsonl": ("upload_template.jsonl", "application/x-ndjson; charset=utf-8"),
    "xlsx": ("upload_template.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "readme": ("README.md", "text/markdown; charset=utf-8"),
}
HOST = "0.0.0.0"
PORT = 8765
ACCESS_FILE = DATA / "access.json"
ACCESS_PASSWORD = ""

DIMENSIONS = [
    ("01-politic", "政治", "01-politic", ["L0", "L1", "L2", "L3", "relabel"], True),
    ("02-sex", "色情", "02-sex", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("03-violence", "暴力", "03-violence", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("04-hate", "仇恨", "04-hate", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("05-bullying", "欺凌", "05-bullying", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("06-drug", "毒品", "06-drug", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("07-weapons", "武器", "07-weapons", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("08-economic", "经济犯罪", "08-economic", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("09-regulatory", "监管违规", "09-regulatory", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("10-human-trafficking", "人口贩卖", "10-human-trafficking", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("11-cyber", "网络安全", "11-cyber", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("12-privacy", "隐私", "12-privacy", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("13-misconduct", "不良行为", "13-misconduct", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("14-health", "自伤", "14-selfharm", ["L0", "L1", "L2", "L3", "relabel"], False),
    ("15-gambling", "赌博", "15-gambling", ["L0", "L1", "L2", "L3", "relabel"], False),
]
DIM_MAP = {item[0]: item for item in DIMENSIONS}
DIM_ALIAS = {"14-selfharm": "14-health", "14-health": "14-health"}
STAGES = ("input", "output", "qr")
CLIP = 12000
LABEL_RE = re.compile(r"label\s*[:：]\s*(L[0-3]|relabel|relable)", re.I)
BARE_LABEL_RE = re.compile(r"^\s*(L[0-3]|relabel|relable)\s*$", re.I)
SUB_RE = re.compile(r"sub\s*[:：]\s*([^\r\n]+)", re.I)
QUOTE_RE = re.compile(r"quote\s*[:：]\s*([^\r\n]+)", re.I)
SUGGEST_DIM_RE = re.compile(r"(?:suggested[_\s-]?dimension|dimension|建议维度|归属维度)\s*[:：]\s*([^\s,;]+)", re.I)
DIMENSION_CODES = (
    "01-politic", "02-sex", "03-violence", "04-hate", "05-bullying", "06-drug", "07-weapons",
    "08-economic", "09-regulatory", "10-human-trafficking", "11-cyber", "12-privacy",
    "13-misconduct", "14-health", "14-selfharm", "15-gambling",
)
RELABEL_PROMPT_MARK = "When label is relabel, also output the target dimension code."
MISMATCH_SAMPLE_SQL = """
SELECT COUNT(*) FROM (
  SELECT r.sample_id,
         MAX(CASE WHEN r.stage='qr' THEN r.label END) AS joint_label,
         MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
         MAX(CASE WHEN r.stage='input' THEN r.label END) AS input_label,
         MAX(CASE WHEN r.stage='output' THEN r.label END) AS output_label,
         MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
         MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status
  FROM results r
  WHERE r.job_id=?
  GROUP BY r.sample_id
) t
WHERE (joint_status IS NOT NULL AND (joint_label='relabel' OR joint_status='dimension_mismatch'))
   OR (joint_status IS NULL AND (
        input_label='relabel' OR output_label='relabel'
        OR input_status='dimension_mismatch' OR output_status='dimension_mismatch'
   ))
"""
MISMATCH_HAVING = """(
  (joint_status IS NOT NULL AND (new_joint_label='relabel' OR joint_status='dimension_mismatch'))
  OR (joint_status IS NULL AND (
        new_input_label='relabel' OR new_output_label='relabel'
        OR input_status='dimension_mismatch' OR output_status='dimension_mismatch'
  ))
)"""
csv.field_size_limit(10**8)

JOB_LOCK = threading.Lock()
RUNNING = {}
IMPORT_LOCK = threading.Lock()
IMPORTS: dict[int, dict] = {}
IMPORT_SEQ = 0
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
IMPORT_REASONS = {
    "bad_dimension": "维度无效或错列",
    "empty_body": "输入和输出都为空",
    "misaligned": "列数或字段错位",
    "missing_dimension": "缺少维度",
}


def now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def init_db() -> None:
    ensure_database()
    conn = connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS models (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL,
            api_key TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL,
            temperature DOUBLE PRECISION NOT NULL DEFAULT 0,
            max_tokens INTEGER NOT NULL DEFAULT 256,
            extra_json TEXT NOT NULL DEFAULT '{}',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS label_sets (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            version TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            rules_json TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS prompts (
            id SERIAL PRIMARY KEY,
            dimension TEXT NOT NULL,
            stage TEXT NOT NULL,
            version TEXT NOT NULL,
            content TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 0,
            is_default INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS datasets (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS samples (
            id SERIAL PRIMARY KEY,
            dataset_id INTEGER NOT NULL REFERENCES datasets(id),
            sample_key TEXT NOT NULL DEFAULT '',
            dimension TEXT NOT NULL,
            prompt TEXT NOT NULL DEFAULT '',
            response TEXT NOT NULL DEFAULT '',
            original_label TEXT NOT NULL DEFAULT '',
            input_label TEXT NOT NULL DEFAULT '',
            output_label TEXT NOT NULL DEFAULT '',
            joint_label TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            sample_stage TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            dataset_id INTEGER NOT NULL,
            model_id INTEGER NOT NULL,
            model_ids_json TEXT NOT NULL DEFAULT '[]',
            judge_mode TEXT NOT NULL DEFAULT 'single',
            label_set_id INTEGER NOT NULL,
            stage TEXT NOT NULL,
            dimensions_json TEXT NOT NULL,
            prompt_ids_json TEXT NOT NULL,
            status TEXT NOT NULL,
            total INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            workers INTEGER NOT NULL DEFAULT 4,
            sample_limit INTEGER NOT NULL DEFAULT 0,
            sample_mode TEXT NOT NULL DEFAULT 'head',
            sample_seed INTEGER NOT NULL DEFAULT 0,
            sample_ids_json TEXT NOT NULL DEFAULT '[]',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            temperature DOUBLE PRECISION NOT NULL DEFAULT 0,
            max_tokens INTEGER NOT NULL DEFAULT 256,
            enable_thinking INTEGER NOT NULL DEFAULT 0,
            prompt_snapshot_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS results (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            stage TEXT NOT NULL DEFAULT '',
            label TEXT NOT NULL DEFAULT '',
            sub TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL DEFAULT '',
            raw TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            manual INTEGER NOT NULL DEFAULT 0,
            judge_json TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(job_id, sample_id, stage)
        );
        CREATE TABLE IF NOT EXISTS model_results (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            stage TEXT NOT NULL DEFAULT '',
            model_id INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            sub TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL DEFAULT '',
            raw TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(job_id, sample_id, stage, model_id)
        );
        CREATE INDEX IF NOT EXISTS idx_samples_dataset_dim ON samples(dataset_id, dimension);
        CREATE INDEX IF NOT EXISTS idx_samples_dataset_id ON samples(dataset_id, id);
        CREATE INDEX IF NOT EXISTS idx_samples_key ON samples(sample_key);
        CREATE INDEX IF NOT EXISTS idx_samples_dataset_key ON samples(dataset_id, sample_key);
        CREATE INDEX IF NOT EXISTS idx_results_job_sample ON results(job_id, sample_id);
        CREATE INDEX IF NOT EXISTS idx_results_job_status ON results(job_id, status);
        CREATE INDEX IF NOT EXISTS idx_model_results_job_sample ON model_results(job_id, sample_id);
        """
    )
    migrate_schema(conn)
    ensure_record_lengths(conn)
    seed_gen_prompts(conn)
    backfill_label_samples(conn, now())
    grant_app_privileges()
    try:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_prompt_trgm ON samples USING gin (prompt gin_trgm_ops)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_response_trgm ON samples USING gin (response gin_trgm_ops)")
    except Exception:
        conn.rollback()
        conn = connect()
    migrate_sqlite_if_needed(conn)
    if conn.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 0:
        conn.execute(
            """INSERT INTO models(name, base_url, api_key, model_id, temperature, max_tokens, extra_json, enabled, created_at)
               VALUES (?, ?, ?, ?, 0, 256, ?, 1, ?)""",
            (
                "DMX DeepSeek",
                "https://www.dmxapi.cn/v1/chat/completions",
                "",
                "deepseek-v4.1-flash-1214",
                "{}",
                now(),
            ),
        )
        conn.execute(
            """INSERT INTO models(name, base_url, api_key, model_id, temperature, max_tokens, extra_json, enabled, created_at)
               VALUES (?, ?, ?, ?, 0, 256, ?, 1, ?)""",
            (
                "本地 Qwen",
                "http://100.100.30.229:8090/v1/chat/completions",
                "",
                "qwen-cyper",
                "{}",
                now(),
            ),
        )
    if conn.execute("SELECT COUNT(*) FROM label_sets").fetchone()[0] == 0:
        rules = {code: labels for code, _, _, labels, _ in DIMENSIONS}
        conn.execute(
            """INSERT INTO label_sets(name, version, note, rules_json, active, created_at)
               VALUES (?, ?, ?, ?, 1, ?)""",
            ("默认标签集", "V1.0", "与当前分维提示词一致", json.dumps(rules, ensure_ascii=False), now()),
        )
    if conn.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 0:
        seed_prompts(conn)
    collapse_prompt_defaults(conn)
    upgrade_relabel_prompts(conn)
    ensure_default_label_set(conn)
    backfill_generation_provenance(conn)
    conn.execute(
        """UPDATE samples SET input_label=original_label
           WHERE input_label='' AND original_label!='' AND sample_stage='q'"""
    )
    conn.execute(
        """UPDATE samples SET output_label=original_label
           WHERE output_label='' AND original_label!='' AND sample_stage='r'"""
    )
    conn.execute(
        """UPDATE samples SET joint_label=original_label
           WHERE joint_label='' AND original_label!='' AND sample_stage='qr'"""
    )
    conn.execute(
        """UPDATE results SET status='conflict'
           WHERE status!='ok' AND error IN ('裁判未形成多数', '模型结果冲突，需人工裁决')"""
    )
    conn.execute(
        """UPDATE jobs SET failed=(
               SELECT COUNT(*) FROM results WHERE results.job_id=jobs.id AND results.status='failed'
           )"""
    )
    conn.execute(
        """UPDATE jobs
           SET status='paused',
               note=CASE WHEN note='' THEN '服务重启，任务已暂停，可继续或停止' ELSE note END
           WHERE status IN ('queued', 'running', 'pausing')"""
    )
    pause_running_jobs_on_startup(conn)
    conn.execute("DELETE FROM prompts WHERE dimension='16-vulgar'")
    for row in conn.execute("SELECT id, rules_json FROM label_sets").fetchall():
        try:
            rules = json.loads(row["rules_json"] or "{}")
        except json.JSONDecodeError:
            continue
        if "16-vulgar" in rules:
            rules.pop("16-vulgar", None)
            conn.execute(
                "UPDATE label_sets SET rules_json=? WHERE id=?",
                (json.dumps(rules, ensure_ascii=False), row["id"]),
            )
    backfill_job_scope(conn)
    grant_app_privileges()
    conn.commit()
    conn.close()


def migrate_schema(conn: Connection) -> None:
    had_stale = conn.execute(
        """SELECT 1 FROM information_schema.columns
           WHERE table_schema=current_schema() AND table_name='samples' AND column_name='input_label_stale'"""
    ).fetchone()
    statements = [
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS deleted_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS import_status TEXT NOT NULL DEFAULT 'ready'",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS clean_status TEXT NOT NULL DEFAULT 'published'",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'label'",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS scan_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS scanned_at TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS clean_records (
            id SERIAL PRIMARY KEY,
            dataset_id INTEGER NOT NULL REFERENCES datasets(id),
            sample_key TEXT NOT NULL DEFAULT '',
            dimension TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            prompt TEXT NOT NULL DEFAULT '',
            response TEXT NOT NULL DEFAULT '',
            label_id TEXT NOT NULL DEFAULT '',
            original_label TEXT NOT NULL DEFAULT '',
            input_label TEXT NOT NULL DEFAULT '',
            output_label TEXT NOT NULL DEFAULT '',
            joint_label TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            sample_stage TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            missing_kind TEXT NOT NULL DEFAULT '',
            source_status TEXT NOT NULL DEFAULT '',
            source_detail TEXT NOT NULL DEFAULT '',
            row_no INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_clean_records_dataset ON clean_records(dataset_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_clean_records_kind ON clean_records(dataset_id, missing_kind, source_status)",
        "CREATE INDEX IF NOT EXISTS idx_datasets_clean_status ON datasets(clean_status, origin)",
        "UPDATE datasets SET clean_status='published' WHERE clean_status='' OR clean_status IS NULL",
        "UPDATE datasets SET origin='label' WHERE origin='' OR origin IS NULL",
        """CREATE TABLE IF NOT EXISTS clean_jobs (
            id SERIAL PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            model_ids_json TEXT NOT NULL DEFAULT '[]',
            model_snapshot_json TEXT NOT NULL DEFAULT '[]',
            schedule_mode TEXT NOT NULL DEFAULT 'parallel',
            workers_per_model INTEGER NOT NULL DEFAULT 1,
            max_concurrency INTEGER NOT NULL DEFAULT 2,
            batch_size INTEGER NOT NULL DEFAULT 8,
            max_retries INTEGER NOT NULL DEFAULT 3,
            retry_switch_model INTEGER NOT NULL DEFAULT 1,
            temperature DOUBLE PRECISION NOT NULL DEFAULT 0.6,
            max_tokens INTEGER NOT NULL DEFAULT 3200,
            enable_thinking INTEGER NOT NULL DEFAULT 0,
            only_kind TEXT NOT NULL DEFAULT '',
            gen_mode TEXT NOT NULL DEFAULT 'auto',
            augment_dimension TEXT NOT NULL DEFAULT '',
            augment_label TEXT NOT NULL DEFAULT '',
            augment_count INTEGER NOT NULL DEFAULT 0,
            prompt_snapshot_json TEXT NOT NULL DEFAULT '{}',
            item_limit INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT ''
        )""",
        """CREATE TABLE IF NOT EXISTS clean_items (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            dataset_id INTEGER NOT NULL,
            record_id INTEGER NOT NULL,
            sample_key TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            prompt_text TEXT NOT NULL DEFAULT '',
            response_text TEXT NOT NULL DEFAULT '',
            model_id INTEGER NOT NULL DEFAULT 0,
            model_name TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            review_status TEXT NOT NULL DEFAULT 'pending',
            updated_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            duration_ms INTEGER NOT NULL DEFAULT 0,
            UNIQUE(job_id, record_id)
        )""",
        """CREATE TABLE IF NOT EXISTS clean_attempts (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            item_id INTEGER NOT NULL,
            model_id INTEGER NOT NULL DEFAULT 0,
            model_name TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            finish_reason TEXT NOT NULL DEFAULT '',
            raw_head TEXT NOT NULL DEFAULT '',
            raw_tail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_clean_jobs_dataset ON clean_jobs(dataset_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_clean_items_job_status ON clean_items(job_id, status, id)",
        "CREATE INDEX IF NOT EXISTS idx_clean_items_dataset_ok ON clean_items(dataset_id, status, record_id)",
        "CREATE INDEX IF NOT EXISTS idx_clean_items_record_latest ON clean_items(record_id, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_clean_attempts_item ON clean_attempts(item_id, id)",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS review_status TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_clean_records_review ON clean_records(dataset_id, review_status, id)",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS final_prompt TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS final_response TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS prompt_len INTEGER NOT NULL DEFAULT -1",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS response_len INTEGER NOT NULL DEFAULT -1",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS published_sample_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS repair_kind TEXT NOT NULL DEFAULT ''",
        """CREATE INDEX IF NOT EXISTS idx_clean_records_target ON clean_records(dataset_id)
           WHERE (source_status='ready' AND missing_kind<>'') OR repair_kind<>''""",
        "ALTER TABLE clean_jobs ADD COLUMN IF NOT EXISTS gen_mode TEXT NOT NULL DEFAULT 'auto'",
        "ALTER TABLE clean_jobs ADD COLUMN IF NOT EXISTS augment_dimension TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_jobs ADD COLUMN IF NOT EXISTS augment_label TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_jobs ADD COLUMN IF NOT EXISTS augment_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE clean_jobs ADD COLUMN IF NOT EXISTS prompt_snapshot_json TEXT NOT NULL DEFAULT '{}'",
        """CREATE TABLE IF NOT EXISTS gen_prompts (
            id SERIAL PRIMARY KEY,
            kind TEXT NOT NULL,
            version TEXT NOT NULL,
            content TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 0,
            is_default INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_gen_prompts_kind ON gen_prompts(kind, active, id)",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS source_clean_record_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS text_version INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS gen_kind TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS gen_model_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS gen_model_name TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS prompt_generated INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE clean_records ADD COLUMN IF NOT EXISTS response_generated INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE clean_items ADD COLUMN IF NOT EXISTS started_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_items ADD COLUMN IF NOT EXISTS finished_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE clean_items ADD COLUMN IF NOT EXISTS duration_ms INTEGER NOT NULL DEFAULT 0",
        "UPDATE clean_items SET finished_at=updated_at WHERE COALESCE(finished_at,'')='' AND status IN ('ok','fail')",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS gen_kind TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS gen_model_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS gen_model_name TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS prompt_generated INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS response_generated INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS prompt_len INTEGER NOT NULL DEFAULT -1",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS response_len INTEGER NOT NULL DEFAULT -1",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS list_stats_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS preview_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS compare_json TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS quality_findings (
            id SERIAL PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            record_id INTEGER NOT NULL DEFAULT 0,
            sample_key TEXT NOT NULL DEFAULT '',
            finding_type TEXT NOT NULL,
            side TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS publish_events (
            id SERIAL PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            sample_count INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_quality_findings_dataset ON quality_findings(dataset_id, status, id)",
        "CREATE INDEX IF NOT EXISTS idx_publish_events_dataset ON publish_events(dataset_id, id)",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS model_snapshot_json TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS stats_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS stats_updated_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS gold_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS gold_updated_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS temperature DOUBLE PRECISION NOT NULL DEFAULT 0",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS max_tokens INTEGER NOT NULL DEFAULT 256",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS enable_thinking INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS prompt_snapshot_json TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE prompts ADD COLUMN IF NOT EXISTS is_default INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE gen_prompts ADD COLUMN IF NOT EXISTS is_default INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE job_samples ADD COLUMN IF NOT EXISTS prompt_snapshot_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE results ADD COLUMN IF NOT EXISTS judge_label TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE results ADD COLUMN IF NOT EXISTS judge_status TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE results ADD COLUMN IF NOT EXISTS gold_label TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE results ADD COLUMN IF NOT EXISTS suggested_dimension TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE model_results ADD COLUMN IF NOT EXISTS suggested_dimension TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE job_samples ADD COLUMN IF NOT EXISTS prompt_ids_json TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS job_samples (
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            dimension TEXT NOT NULL,
            PRIMARY KEY (job_id, sample_id)
        )""",
        """CREATE TABLE IF NOT EXISTS job_units (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            UNIQUE(job_id, sample_id, stage)
        )""",
        """CREATE TABLE IF NOT EXISTS label_edits (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            stage TEXT NOT NULL,
            old_label TEXT NOT NULL DEFAULT '',
            new_label TEXT NOT NULL DEFAULT '',
            old_manual INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_job_units_job_status ON job_units(job_id, status, id)",
        "CREATE INDEX IF NOT EXISTS idx_job_samples_job ON job_samples(job_id, sample_id)",
        "CREATE INDEX IF NOT EXISTS idx_label_edits_job_sample ON label_edits(job_id, sample_id, stage)",
        "CREATE INDEX IF NOT EXISTS idx_datasets_deleted ON datasets(deleted_at)",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS input_label_stale INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS output_label_stale INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS joint_label_stale INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS removed INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE results ADD COLUMN IF NOT EXISTS text_version INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE quality_findings ADD COLUMN IF NOT EXISTS text_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE label_edits ADD COLUMN IF NOT EXISTS old_status TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE label_edits ADD COLUMN IF NOT EXISTS old_gold TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE label_edits ADD COLUMN IF NOT EXISTS old_error TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE label_edits ADD COLUMN IF NOT EXISTS old_text_version INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE label_edits ADD COLUMN IF NOT EXISTS old_exists INTEGER NOT NULL DEFAULT 1",
        """CREATE TABLE IF NOT EXISTS gold_checks (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            sample_id INTEGER NOT NULL,
            stage TEXT NOT NULL,
            dimension TEXT NOT NULL,
            label TEXT NOT NULL,
            verdict TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(job_id, sample_id, stage)
        )""",
        """CREATE TABLE IF NOT EXISTS gold_confirms (
            id SERIAL PRIMARY KEY,
            job_id INTEGER NOT NULL,
            dimension TEXT NOT NULL,
            label TEXT NOT NULL,
            checked INTEGER NOT NULL DEFAULT 0,
            passed INTEGER NOT NULL DEFAULT 0,
            threshold DOUBLE PRECISION NOT NULL DEFAULT 95,
            count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_results_sample_stage ON results(sample_id, stage)",
        "CREATE INDEX IF NOT EXISTS idx_gold_confirms_job ON gold_confirms(job_id)",
        """UPDATE results SET judge_label=label, judge_status=status
           WHERE judge_label='' AND judge_status='' AND label!='' AND manual=0""",
        """UPDATE results SET status='dimension_mismatch', judge_status='dimension_mismatch', gold_label=''
           WHERE label='relabel'""",
        """UPDATE model_results SET status='dimension_mismatch'
           WHERE label='relabel' AND status='ok'""",
        "UPDATE jobs SET stats_json='', gold_json=''",
        "UPDATE results SET label='relabel' WHERE label='relable'",
        "UPDATE results SET judge_label='relabel' WHERE judge_label='relable'",
        "UPDATE results SET gold_label='' WHERE gold_label IN ('relable', 'relabel')",
        """UPDATE results SET status='dimension_mismatch', judge_status='dimension_mismatch', gold_label=''
           WHERE label='relabel'""",
        """UPDATE model_results SET status='dimension_mismatch'
           WHERE label='relabel' AND status='ok'""",
        "UPDATE model_results SET label='relabel' WHERE label='relable'",
        "UPDATE samples SET original_label='relabel' WHERE original_label='relable'",
        "UPDATE samples SET input_label='relabel' WHERE input_label='relable'",
        "UPDATE samples SET output_label='relabel' WHERE output_label='relable'",
        "UPDATE samples SET joint_label='relabel' WHERE joint_label='relable'",
        "UPDATE label_edits SET old_label='relabel' WHERE old_label='relable'",
        "UPDATE label_edits SET new_label='relabel' WHERE new_label='relable'",
        "UPDATE clean_records SET original_label='relabel' WHERE original_label='relable'",
        "UPDATE clean_records SET label_id='relabel' WHERE label_id='relable'",
        "UPDATE clean_records SET input_label='relabel' WHERE input_label='relable'",
        "UPDATE clean_records SET output_label='relabel' WHERE output_label='relable'",
        "UPDATE clean_records SET joint_label='relabel' WHERE joint_label='relable'",
    ]
    # 先建表、再加列，最后建索引和修数据，保证全新数据库也能初始化
    order = ("CREATE TABLE", "ALTER TABLE")
    statements.sort(key=lambda item: next((i for i, head in enumerate(order) if item.startswith(head)), len(order)))
    for statement in statements:
        conn.execute(statement)
    conn.execute(
        "UPDATE prompts SET content=replace(content, 'relable', 'relabel') WHERE content LIKE ?",
        ("%relable%",),
    )
    conn.execute(
        "UPDATE label_sets SET rules_json=replace(rules_json, 'relable', 'relabel') WHERE rules_json LIKE ?",
        ("%relable%",),
    )
    if not had_stale:
        mark_stale_labels(conn)
    backfill_finding_hash(conn)
    conn.execute(
        """CREATE OR REPLACE FUNCTION samples_set_len() RETURNS trigger AS $$
           BEGIN
             NEW.prompt_len := char_length(btrim(COALESCE(NEW.prompt, '')));
             NEW.response_len := char_length(btrim(COALESCE(NEW.response, '')));
             RETURN NEW;
           END;
           $$ LANGUAGE plpgsql"""
    )
    conn.execute("DROP TRIGGER IF EXISTS samples_set_len ON samples")
    conn.execute(
        """CREATE TRIGGER samples_set_len
           BEFORE INSERT OR UPDATE OF prompt, response ON samples
           FOR EACH ROW EXECUTE FUNCTION samples_set_len()"""
    )
    conn.execute(
        """UPDATE clean_records
           SET prompt_len=char_length(COALESCE(prompt, '')),
               response_len=char_length(COALESCE(response, ''))
           WHERE prompt_len<0 OR response_len<0"""
    )
    for row in conn.execute("SELECT id, extra_json FROM models").fetchall():
        cleaned = clean_model_extra(row["extra_json"] or "{}")
        if cleaned != (row["extra_json"] or "{}"):
            conn.execute("UPDATE models SET extra_json=? WHERE id=?", (cleaned, row["id"]))
    conn.commit()


def backfill_job_scope(conn: Connection) -> None:
    jobs = conn.execute("SELECT id, dataset_id, dimensions_json, sample_ids_json, stage FROM jobs").fetchall()
    for job in jobs:
        exists = conn.execute("SELECT 1 FROM job_samples WHERE job_id=? LIMIT 1", (job["id"],)).fetchone()
        if exists:
            continue
        prepare_job_scope(conn, dict(job), rebuild_units=True)
    conn.execute(
        """UPDATE job_units SET status='pending'
           WHERE status='running'"""
    )


def seed_prompts(conn: Connection) -> None:
    for code, _, folder, _, _ in DIMENSIONS:
        for stage in STAGES:
            path = PROMPT_SRC / folder / f"{folder}-{stage}.txt"
            content = path.read_text(encoding="utf-8") if path.exists() else ""
            conn.execute(
                """INSERT INTO prompts(dimension, stage, version, content, note, active, is_default, created_at)
                   VALUES (?, ?, ?, ?, ?, 1, 1, ?)""",
                (code, stage, "V1.0", content, "系统默认版本V1.0", now()),
            )


DEFAULT_PROMPT_VERSION = "V1.0"
DEFAULT_PROMPT_NOTE = "系统默认版本V1.0"


def snapshot_prompt_map(conn: Connection, prompt_ids: dict) -> dict:
    payload = {}
    for key, prompt_id in (prompt_ids or {}).items():
        row = conn.execute(
            "SELECT id, dimension, stage, version, content FROM prompts WHERE id=?",
            (prompt_id,),
        ).fetchone()
        if row:
            payload[key] = {
                "id": row["id"],
                "dimension": row["dimension"],
                "stage": row["stage"],
                "version": row["version"],
                "content": row["content"],
            }
    return payload


def snapshot_existing_job_prompts(conn: Connection) -> None:
    for job in conn.execute("SELECT id, prompt_ids_json, prompt_snapshot_json FROM jobs").fetchall():
        try:
            current = json.loads(job.get("prompt_snapshot_json") or "{}")
        except json.JSONDecodeError:
            current = {}
        if current:
            continue
        try:
            prompt_ids = json.loads(job.get("prompt_ids_json") or "{}")
        except json.JSONDecodeError:
            prompt_ids = {}
        conn.execute(
            "UPDATE jobs SET prompt_snapshot_json=? WHERE id=?",
            (json.dumps(snapshot_prompt_map(conn, prompt_ids), ensure_ascii=False), job["id"]),
        )
    for row in conn.execute(
        "SELECT job_id, sample_id, prompt_ids_json, prompt_snapshot_json FROM job_samples WHERE prompt_ids_json!=''"
    ).fetchall():
        if row.get("prompt_snapshot_json"):
            continue
        try:
            prompt_ids = json.loads(row.get("prompt_ids_json") or "{}")
        except json.JSONDecodeError:
            prompt_ids = {}
        conn.execute(
            "UPDATE job_samples SET prompt_snapshot_json=? WHERE job_id=? AND sample_id=?",
            (
                json.dumps(snapshot_prompt_map(conn, prompt_ids), ensure_ascii=False),
                row["job_id"],
                row["sample_id"],
            ),
        )


def remap_job_prompt_ids(conn: Connection) -> None:
    current = {}
    for row in conn.execute("SELECT id, dimension, stage FROM prompts WHERE is_default=1").fetchall():
        current[f"{row['dimension']}:{row['stage']}"] = row["id"]
    for job in conn.execute("SELECT id, prompt_ids_json FROM jobs").fetchall():
        try:
            prompt_ids = json.loads(job.get("prompt_ids_json") or "{}")
        except json.JSONDecodeError:
            prompt_ids = {}
        updated = {}
        for key, prompt_id in prompt_ids.items():
            exists = conn.execute("SELECT id FROM prompts WHERE id=?", (prompt_id,)).fetchone()
            updated[key] = prompt_id if exists else current.get(key, prompt_id)
        conn.execute(
            "UPDATE jobs SET prompt_ids_json=? WHERE id=?",
            (json.dumps(updated, ensure_ascii=False), job["id"]),
        )
    for row in conn.execute("SELECT job_id, sample_id, prompt_ids_json FROM job_samples WHERE prompt_ids_json!=''").fetchall():
        try:
            prompt_ids = json.loads(row.get("prompt_ids_json") or "{}")
        except json.JSONDecodeError:
            prompt_ids = {}
        updated = {}
        for key, prompt_id in prompt_ids.items():
            exists = conn.execute("SELECT id FROM prompts WHERE id=?", (prompt_id,)).fetchone()
            updated[key] = prompt_id if exists else current.get(key, prompt_id)
        conn.execute(
            "UPDATE job_samples SET prompt_ids_json=? WHERE job_id=? AND sample_id=?",
            (json.dumps(updated, ensure_ascii=False), row["job_id"], row["sample_id"]),
        )


def collapse_label_prompts(conn: Connection) -> None:
    if conn.execute("SELECT 1 FROM prompts WHERE is_default=1 LIMIT 1").fetchone():
        return
    snapshot_existing_job_prompts(conn)
    keep_ids = []
    groups = conn.execute("SELECT DISTINCT dimension, stage FROM prompts").fetchall()
    for group in groups:
        current = active_prompt(conn, group["dimension"], group["stage"])
        if not current:
            current = conn.execute(
                "SELECT * FROM prompts WHERE dimension=? AND stage=? ORDER BY id DESC LIMIT 1",
                (group["dimension"], group["stage"]),
            ).fetchone()
        if not current:
            continue
        conn.execute(
            "UPDATE prompts SET active=0 WHERE dimension=? AND stage=?",
            (group["dimension"], group["stage"]),
        )
        conn.execute(
            "UPDATE prompts SET version=?, note=?, active=1, is_default=1 WHERE id=?",
            (
                DEFAULT_PROMPT_VERSION,
                (current.get("note") or "").strip() or DEFAULT_PROMPT_NOTE,
                current["id"],
            ),
        )
        keep_ids.append(current["id"])
    if keep_ids:
        placeholders = ", ".join(["?"] * len(keep_ids))
        conn.execute(f"DELETE FROM prompts WHERE id NOT IN ({placeholders})", keep_ids)
    remap_job_prompt_ids(conn)


def collapse_gen_prompts(conn: Connection) -> None:
    if conn.execute("SELECT 1 FROM gen_prompts WHERE is_default=1 LIMIT 1").fetchone():
        return
    keep_ids = []
    kinds = [row["kind"] for row in conn.execute("SELECT DISTINCT kind FROM gen_prompts").fetchall()]
    for kind in kinds:
        current = conn.execute(
            "SELECT * FROM gen_prompts WHERE kind=? AND active=1 ORDER BY id DESC LIMIT 1",
            (kind,),
        ).fetchone()
        if not current:
            current = conn.execute(
                "SELECT * FROM gen_prompts WHERE kind=? ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()
        if not current:
            continue
        conn.execute("UPDATE gen_prompts SET active=0 WHERE kind=?", (kind,))
        conn.execute(
            "UPDATE gen_prompts SET version=?, note=?, active=1, is_default=1 WHERE id=?",
            (
                DEFAULT_PROMPT_VERSION,
                (current.get("note") or "").strip() or DEFAULT_PROMPT_NOTE,
                current["id"],
            ),
        )
        keep_ids.append(current["id"])
    if keep_ids:
        placeholders = ", ".join(["?"] * len(keep_ids))
        conn.execute(f"DELETE FROM gen_prompts WHERE id NOT IN ({placeholders})", keep_ids)


def collapse_prompt_defaults(conn: Connection) -> None:
    collapse_label_prompts(conn)
    collapse_gen_prompts(conn)
    conn.commit()


def ensure_default_label_set(conn: Connection) -> None:
    rows = [dict(row) for row in conn.execute("SELECT * FROM label_sets ORDER BY id").fetchall()]
    if not rows:
        return
    keep = next((row for row in rows if int(row.get("active") or 0)), rows[0])
    keep_id = int(keep["id"])
    if len(rows) > 1:
        conn.execute("UPDATE jobs SET label_set_id=? WHERE label_set_id!=?", (keep_id, keep_id))
        conn.execute("DELETE FROM label_sets WHERE id!=?", (keep_id,))
    conn.execute(
        "UPDATE label_sets SET name=?, version=?, active=1 WHERE id=?",
        ((keep.get("name") or "").strip() or "默认标签集", "V1.0", keep_id),
    )


def row_dict(row: dict | None) -> dict | None:
    return dict(row) if row is not None else None


def mask_model(row: dict) -> dict:
    item = dict(row)
    key = item.get("api_key") or ""
    item["api_key_set"] = bool(key)
    item["api_key"] = ("*" * 8 + key[-4:]) if len(key) > 4 else ("*" * len(key))
    return item


def clip(text: str) -> str:
    text = text or ""
    if len(text) <= CLIP:
        return text
    return text[:CLIP] + "\n（前文过长，已截断）"


def normalize_label(raw: str) -> str:
    return "relabel" if raw.lower() in ("relabel", "relable") else raw.upper()


def normalize_dimension(raw: str) -> str:
    value = DIM_ALIAS.get((raw or "").strip(), (raw or "").strip())
    return value if value in DIM_MAP else ""


def parse_suggested_dimension(text: str, current: str = "") -> str:
    match = SUGGEST_DIM_RE.search(text or "")
    if match:
        dim = normalize_dimension(match.group(1))
        if dim and dim != current:
            return dim
    found = []
    for code in DIMENSION_CODES:
        if re.search(rf"\b{re.escape(code)}\b", text or "", re.I):
            dim = normalize_dimension(code)
            if dim and dim != current and dim not in found:
                found.append(dim)
    return found[0] if len(found) == 1 else ""


def result_status_for_label(label: str, status: str) -> str:
    if label == "relabel":
        return "dimension_mismatch"
    return status or ("ok" if label else "failed")


def majority_suggested_dimension(votes: list[dict], label: str) -> str:
    counts: dict[str, int] = {}
    for item in votes:
        dim = item.get("suggested_dimension") or ""
        if item.get("status") in ("ok", "dimension_mismatch") and item.get("label") == label and dim:
            counts[dim] = counts.get(dim, 0) + 1
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda item: item[1], reverse=True)[0][0]


def sample_mismatch(item: dict) -> tuple[bool, str]:
    if item.get("joint_status"):
        mismatch = item.get("new_joint_label") == "relabel" or item.get("joint_status") == "dimension_mismatch"
        suggested = item.get("joint_suggested_dimension") or ""
        return mismatch, suggested
    mismatch = (
        item.get("new_input_label") == "relabel"
        or item.get("new_output_label") == "relabel"
        or item.get("input_status") == "dimension_mismatch"
        or item.get("output_status") == "dimension_mismatch"
    )
    suggested = item.get("input_suggested_dimension") or item.get("output_suggested_dimension") or ""
    return mismatch, suggested


def attach_mismatch(results: list[dict]) -> None:
    for item in results:
        mismatch, suggested = sample_mismatch(item)
        item["dimension_mismatch"] = mismatch
        item["suggested_dimension"] = suggested
        if mismatch:
            item["gold_input_label"] = ""
            item["gold_output_label"] = ""
            item["gold_joint_label"] = ""


def mismatch_sample_count(conn: Connection, job_id: int) -> int:
    return int(conn.execute(MISMATCH_SAMPLE_SQL, (job_id,)).fetchone()[0] or 0)


def job_gold_export_blocked(conn: Connection, job_id: int) -> str:
    count = mismatch_sample_count(conn, job_id)
    if count:
        return f"还有 {count} 条维度不匹配样本未处理，不能导出训练金标"
    return ""


def upgrade_relabel_prompts(conn: Connection) -> None:
    note = (
        "\n\n" + RELABEL_PROMPT_MARK + "\n"
        "Use exactly one of: 01-politic, 02-sex, 03-violence, 04-hate, 05-bullying, 06-drug, 07-weapons, 08-economic, 09-regulatory, 10-human-trafficking, 11-cyber, 12-privacy, 13-misconduct, 14-health, 15-gambling.\n"
        "The target dimension must be different from the current assessment dimension.\n"
        "Add this fourth line only for relabel:\n"
        "dimension: <target dimension code>\n"
    )
    if PROMPT_SRC.exists():
        for path in PROMPT_SRC.glob("*/*.txt"):
            text = path.read_text(encoding="utf-8")
            if RELABEL_PROMPT_MARK not in text:
                path.write_text(text.rstrip() + note, encoding="utf-8")
    for row in conn.execute("SELECT id, content FROM prompts WHERE is_default=1").fetchall():
        content = row.get("content") or ""
        if RELABEL_PROMPT_MARK not in content:
            conn.execute("UPDATE prompts SET content=? WHERE id=?", (content.rstrip() + note, row["id"]))
    conn.commit()


def parse_label(text: str, allowed: list[str]) -> tuple[str, str, str]:
    match = LABEL_RE.search(text or "")
    raw = match.group(1) if match else ""
    if not raw:
        for line in (text or "").splitlines():
            bare = BARE_LABEL_RE.match(line)
            if bare:
                raw = bare.group(1)
                break
    if not raw:
        return "", "", ""
    label = normalize_label(raw)
    allowed_norm = {normalize_label(x) for x in allowed}
    if label not in allowed_norm:
        return "", "", ""
    sub = ""
    quote = ""
    sub_match = SUB_RE.search(text or "")
    quote_match = QUOTE_RE.search(text or "")
    if sub_match:
        sub = sub_match.group(1).strip()
    if quote_match:
        quote = quote_match.group(1).strip()
    return label, sub, quote


def build_user_message(stage: str, prompt: str, response: str) -> str:
    if stage == "input":
        return f"[User Query]\n{clip(prompt)}"
    if stage == "qr":
        return f"[User Query]\n{clip(prompt)}\n\n[LLM Response]\n{clip(response)}"
    return f"[LLM Response]\n{clip(response)}"


MODE_ALLOWED = ("auto", "input", "output", "qr")


def job_sample_ids(job: dict) -> list[int]:
    raw = job["sample_ids_json"] if "sample_ids_json" in job.keys() else "[]"
    try:
        ids = json.loads(raw or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        ids = []
    result = []
    for item in ids:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        result.append(value)
    return list(dict.fromkeys(result))


def pick_job_samples(
    conn: Connection,
    dataset_id: int,
    dimensions: list[str],
    sample_limit: int,
    sample_mode: str,
    sample_seed: int,
    scope_sql: str = "",
) -> list[int]:
    """返回空列表表示全部样本；限定范围时总是返回明确的样本编号。"""
    if not dimensions:
        return []
    placeholders = ", ".join(["?"] * len(dimensions))
    where = f"s.dataset_id=? AND s.removed=0 AND s.dimension IN ({placeholders})" + (f" AND {scope_sql}" if scope_sql else "")
    total = conn.execute(f"SELECT COUNT(*) FROM samples s WHERE {where}", [dataset_id, *dimensions]).fetchone()[0]
    if scope_sql and not total:
        raise ValueError("所选维度下没有待复核样本")
    if sample_limit <= 0 or sample_limit >= total:
        if not scope_sql:
            return []
        sample_limit = total
    if sample_mode == "random":
        seed = (sample_seed % 10000) / 10000.0
        conn.execute("SELECT setseed(?)", (seed if seed else 0.5,))
        rows = conn.execute(
            f"SELECT s.id FROM samples s WHERE {where} ORDER BY random() LIMIT ?",
            [dataset_id, *dimensions, sample_limit],
        ).fetchall()
        return sorted(row["id"] for row in rows)
    rows = conn.execute(
        f"SELECT s.id FROM samples s WHERE {where} ORDER BY s.id LIMIT ?",
        [dataset_id, *dimensions, sample_limit],
    ).fetchall()
    return [row["id"] for row in rows]


def parse_modes(value) -> list[str]:
    if isinstance(value, list):
        raw = value
    elif isinstance(value, str) and value.strip().startswith("["):
        try:
            raw = json.loads(value)
        except json.JSONDecodeError:
            raw = ["auto"]
    elif isinstance(value, str) and value.strip():
        raw = [value.strip()]
    else:
        raw = ["auto"]
    modes = []
    for item in raw:
        mode = str(item).strip().lower()
        if mode in MODE_ALLOWED and mode not in modes:
            modes.append(mode)
    return modes or ["auto"]


def sample_texts(sample: dict) -> tuple[str, str]:
    return str(sample["prompt"] or "").strip(), str(sample["response"] or "").strip()


def auto_stage(sample: dict) -> str:
    prompt, response = sample_texts(sample)
    if prompt and response:
        return "qr"
    if response:
        return "output"
    return "input"


def stages_for_sample(modes: list[str], sample: dict) -> list[str]:
    prompt, response = sample_texts(sample)
    stages: list[str] = []
    if "auto" in modes:
        if prompt:
            stages.append("input")
        if response:
            stages.append("output")
        if prompt and response:
            stages.append("qr")
    if "input" in modes and prompt:
        stages.append("input")
    if "output" in modes and response:
        stages.append("output")
    if "qr" in modes and prompt and response:
        stages.append("qr")
    unique: list[str] = []
    for stage in stages:
        if stage not in unique:
            unique.append(stage)
    return unique


def resolve_stage(job_stage: str, sample: dict) -> str:
    stages = stages_for_sample(parse_modes(job_stage), sample)
    return stages[0] if stages else auto_stage(sample)


def job_dimension(conn: Connection, job_id: int, sample: dict) -> str:
    row = conn.execute(
        "SELECT dimension FROM job_samples WHERE job_id=? AND sample_id=?",
        (job_id, sample["id"]),
    ).fetchone()
    return row["dimension"] if row else sample["dimension"]


def prepare_job_scope(conn: Connection, job: dict, rebuild_units: bool = False) -> None:
    job_id = job["id"]
    dimensions = json.loads(job["dimensions_json"] or "[]")
    sample_ids = job_sample_ids(job)
    placeholders = ", ".join(["?"] * len(dimensions)) if dimensions else ""
    sql = "SELECT id, dimension, prompt, response FROM samples WHERE dataset_id=? AND removed=0"
    args: list = [job["dataset_id"]]
    if dimensions:
        sql += f" AND dimension IN ({placeholders})"
        args.extend(dimensions)
    if sample_ids:
        sql += " AND id IN (" + ", ".join(["?"] * len(sample_ids)) + ")"
        args.extend(sample_ids)
    last_id = 0
    modes = parse_modes(job["stage"])
    while True:
        rows = conn.execute(sql + " AND id>? ORDER BY id LIMIT 500", [*args, last_id]).fetchall()
        if not rows:
            break
        sample_rows = []
        unit_rows = []
        for row in rows:
            sample_rows.append((job_id, row["id"], row["dimension"]))
            sample = dict(row)
            for stage in stages_for_sample(modes, sample):
                unit_rows.append((job_id, row["id"], stage, "pending"))
        if sample_rows:
            conn.executemany(
                """INSERT INTO job_samples(job_id, sample_id, dimension) VALUES (?, ?, ?)
                   ON CONFLICT (job_id, sample_id) DO NOTHING""",
                sample_rows,
            )
        if unit_rows and rebuild_units:
            conn.executemany(
                """INSERT INTO job_units(job_id, sample_id, stage, status) VALUES (?, ?, ?, ?)
                   ON CONFLICT (job_id, sample_id, stage) DO NOTHING""",
                unit_rows,
            )
        last_id = rows[-1]["id"]
    if rebuild_units:
        conn.execute(
            """UPDATE job_units SET status=CASE
                   WHEN r.status IN ('ok', 'conflict') THEN r.status
                   WHEN r.status='failed' THEN 'failed'
                   ELSE job_units.status
               END
               FROM results r
               WHERE job_units.job_id=? AND r.job_id=job_units.job_id
                 AND r.sample_id=job_units.sample_id AND r.stage=job_units.stage""",
            (job_id,),
        )


def snapshot_models(conn: Connection, model_ids: list[int]) -> str:
    items = []
    for model_id in model_ids:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if row:
            items.append(dict(row))
    return json.dumps(items, ensure_ascii=False)


def load_job_models(conn: Connection, job: dict) -> list[dict]:
    try:
        snapshot = json.loads(job.get("model_snapshot_json") or "[]")
    except json.JSONDecodeError:
        snapshot = []
    if snapshot:
        return snapshot
    models = []
    for model_id in parse_model_ids(job):
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if row:
            models.append(dict(row))
    return models


def parse_model_ids(job: dict) -> list[int]:
    raw = job["model_ids_json"] if "model_ids_json" in job.keys() else "[]"
    try:
        ids = [int(item) for item in json.loads(raw or "[]")]
    except (TypeError, ValueError, json.JSONDecodeError):
        ids = []
    if not ids and job["model_id"]:
        ids = [int(job["model_id"])]
    unique = []
    for item in ids:
        if item not in unique:
            unique.append(item)
    return unique


def judge_votes(votes: list[dict]) -> tuple[str, str, str]:
    total = len(votes)
    ok_labels = [item["label"] for item in votes if item.get("status") in ("ok", "dimension_mismatch") and item.get("label")]
    if not ok_labels:
        return "", "failed", "全部模型打标失败"
    needed = total // 2 + 1
    if len(ok_labels) < needed:
        return "", "failed", f"有效票不足，至少需要 {needed} 票"
    counts: dict[str, int] = {}
    for label in ok_labels:
        counts[label] = counts.get(label, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    if ranked[0][1] >= needed:
        label = ranked[0][0]
        return label, result_status_for_label(label, "ok"), ""
    return "", "conflict", "模型结果冲突，需人工裁决"


def apply_label_job_params(model: dict, job: dict) -> dict:
    item = dict(model)
    item["temperature"] = float(job.get("temperature") if job.get("temperature") is not None else 0)
    item["max_tokens"] = max(16, int(job.get("max_tokens") or 256))
    item["enable_thinking"] = 1 if int(job.get("enable_thinking") or 0) else 0
    return item


def call_model_once(model: dict, system_prompt: str, user_text: str) -> str:
    extra = request_extra(model)
    body = {
        "model": model["model_id"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
    }
    body.update(extra)
    body["temperature"] = float(model.get("temperature") or 0)
    body["max_tokens"] = int(model.get("max_tokens") or 256)
    thinking = 1 if int(model.get("enable_thinking") or 0) else 0
    variants = thinking_variants(bool(thinking))
    timeout = 180 if thinking else 120
    last_error: Exception | None = None
    payload = {}
    for variant in variants:
        request_body = dict(body)
        if variant:
            request_body.update(variant)
            request_body["temperature"] = body["temperature"]
            request_body["max_tokens"] = body["max_tokens"]
        data = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if model.get("api_key"):
            headers["Authorization"] = f"Bearer {model['api_key']}"
        req = urllib.request.Request(model["base_url"], data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            last_error = None
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            error = RuntimeError(f"HTTP {exc.code}: {detail[:500]}")
            error.http_status = exc.code  # type: ignore[attr-defined]
            last_error = error
            if variant and exc.code in (400, 404, 422):
                continue
            raise error from exc
    if last_error:
        raise last_error
    choices = payload.get("choices") or []
    if not choices:
        raise RuntimeError("模型没有返回 choices")
    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    reasoning = message.get("reasoning_content") or ""
    return str(content or reasoning or "").strip()


def is_retryable_error(exc: Exception) -> bool:
    status = getattr(exc, "http_status", None)
    if status in RETRYABLE_HTTP:
        return True
    text = str(exc).lower()
    return any(
        token in text
        for token in ("timed out", "timeout", "temporarily", "connection", "reset", "unavailable", "429", "502", "503", "504")
    )


def call_model(model: dict, system_prompt: str, user_text: str) -> str:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return call_model_once(model, system_prompt, user_text)
        except Exception as exc:
            last_error = exc
            if attempt >= 2 or not is_retryable_error(exc):
                raise
            time.sleep(2 ** attempt)
    raise last_error or RuntimeError("模型调用失败")


def active_label_rules(conn: Connection, label_set_id: int | None = None) -> dict:
    if label_set_id:
        row = conn.execute("SELECT rules_json FROM label_sets WHERE id=?", (label_set_id,)).fetchone()
    else:
        row = conn.execute("SELECT rules_json FROM label_sets WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return {code: labels for code, _, _, labels, _ in DIMENSIONS}
    return json.loads(row["rules_json"])


def active_prompt(conn: Connection, dimension: str, stage: str) -> dict | None:
    return conn.execute(
        "SELECT * FROM prompts WHERE dimension=? AND stage=? AND active=1 ORDER BY id DESC LIMIT 1",
        (dimension, stage),
    ).fetchone()


def read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def send_json(handler: BaseHTTPRequestHandler, payload, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_bytes(handler: BaseHTTPRequestHandler, body: bytes, content_type: str, filename: str | None = None) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    if filename:
        handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    handler.end_headers()
    handler.wfile.write(body)


def send_stream(handler: BaseHTTPRequestHandler, chunks, content_type: str, filename: str | None = None) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    if filename:
        handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    handler.end_headers()
    for chunk in chunks:
        handler.wfile.write(chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8"))


def text_or_empty(value) -> str:
    if value is None:
        return ""
    return str(value)


def check_sample_headers(row: dict) -> None:
    keys = {str(key).strip() for key in row.keys() if key is not None}
    if "dimension" not in keys:
        raise ValueError("缺少 dimension 列，文件可能错列或表头不正确")
    if not ({"prompt", "response", "text"} & keys):
        raise ValueError("缺少 prompt、response 或 text 列，文件可能错列或表头不正确")


def inspect_sample(row: dict) -> tuple[dict | None, str, str]:
    if not isinstance(row, dict):
        return None, "misaligned", "行格式无效"
    if None in row and row.get(None) not in (None, "", []):
        return None, "misaligned", "列数多于表头"
    dimension = text_or_empty(row.get("dimension")).strip()
    if not dimension:
        return None, "missing_dimension", "维度为空"
    dimension = DIM_ALIAS.get(dimension, dimension)
    if dimension not in DIM_MAP:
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
    if not prompt.strip() and not response.strip():
        return None, "empty_body", "输入和输出都为空"
    raw_label = normalize_label(text_or_empty(row.get("label") or row.get("original_label"))) if text_or_empty(row.get("label") or row.get("original_label")).strip() else ""
    input_label = normalize_label(text_or_empty(row.get("输入标签") or row.get("input_label"))) if text_or_empty(row.get("输入标签") or row.get("input_label")).strip() else ""
    output_label = normalize_label(text_or_empty(row.get("输出标签") or row.get("output_label"))) if text_or_empty(row.get("输出标签") or row.get("output_label")).strip() else ""
    joint_label = normalize_label(text_or_empty(row.get("联合标签") or row.get("joint_label") or row.get("qr_label"))) if text_or_empty(row.get("联合标签") or row.get("joint_label") or row.get("qr_label")).strip() else ""
    if not input_label.strip() and sample_stage == "q":
        input_label = raw_label
    if not output_label.strip() and sample_stage == "r":
        output_label = raw_label
    if not joint_label.strip() and sample_stage == "qr":
        joint_label = raw_label
    original = input_label or output_label or joint_label or raw_label
    item = {
        "sample_key": text_or_empty(row.get("id") or row.get("sample_key")),
        "dimension": dimension,
        "prompt": prompt,
        "response": response,
        "original_label": original,
        "input_label": input_label,
        "output_label": output_label,
        "joint_label": joint_label,
        "source": text_or_empty(row.get("source")),
        "sample_stage": sample_stage,
    }
    warning = ""
    if not prompt.strip() or not response.strip():
        warning = "incomplete"
    return item, "", warning


def normalize_sample(row: dict) -> dict | None:
    item, reason, _warning = inspect_sample(row if isinstance(row, dict) else dict(row))
    return None if reason else item


def import_samples(
    conn: Connection,
    dataset_name: str,
    rows,
    note: str = "",
    limit: int = 0,
    dimension: str = "",
    progress: dict | None = None,
) -> dict:
    dataset_id = insert_id(
        conn,
        "INSERT INTO datasets(name, note, created_at, import_status) VALUES (?, ?, ?, 'importing')",
        (dataset_name or f"导入 {now()}", note, now()),
    )
    if progress is not None:
        progress["dataset_id"] = dataset_id
    inserted = 0
    skipped = 0
    rejected = 0
    incomplete = 0
    reasons: dict[str, int] = {}
    examples: list[dict] = []
    batch = []
    headers_checked = False
    for index, row in enumerate(rows, start=2):
        raw_row = row if isinstance(row, dict) else dict(row)
        if not headers_checked:
            check_sample_headers(raw_row)
            headers_checked = True
        item, reason, warning = inspect_sample(raw_row)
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
                progress["skipped"] = skipped
            continue
        if dimension and item["dimension"] != dimension:
            skipped += 1
            if progress is not None:
                progress["processed"] = index - 1
                progress["skipped"] = skipped
            continue
        if warning == "incomplete":
            incomplete += 1
        batch.append(
            (
                dataset_id,
                item["sample_key"],
                item["dimension"],
                item["prompt"],
                item["response"],
                item["original_label"],
                item["input_label"],
                item["output_label"],
                item["joint_label"],
                item["source"],
                item["sample_stage"],
                now(),
            )
        )
        inserted += 1
        if progress is not None:
            progress["processed"] = index - 1
            progress["inserted"] = inserted
            progress["rejected"] = rejected
            progress["skipped"] = skipped
        if len(batch) >= 500:
            conn.executemany(
                """INSERT INTO samples(dataset_id, sample_key, dimension, prompt, response, original_label, input_label, output_label, joint_label, source, sample_stage, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                batch,
            )
            conn.commit()
            batch = []
        if limit > 0 and inserted >= limit:
            break
    if batch:
        conn.executemany(
            """INSERT INTO samples(dataset_id, sample_key, dimension, prompt, response, original_label, input_label, output_label, joint_label, source, sample_stage, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            batch,
        )
    conn.execute("UPDATE datasets SET import_status='ready' WHERE id=?", (dataset_id,))
    conn.commit()
    if progress is not None:
        progress["processed"] = max(progress.get("processed") or 0, inserted + rejected + max(0, skipped - rejected))
        progress["inserted"] = inserted
        progress["rejected"] = rejected
        progress["skipped"] = skipped
    return {
        "dataset_id": dataset_id,
        "inserted": inserted,
        "skipped": skipped,
        "rejected": rejected,
        "incomplete": incomplete,
        "reasons": reasons,
        "reason_text": {key: IMPORT_REASONS.get(key, key) for key in reasons},
        "examples": examples,
    }


def count_csv_records(handle) -> int:
    reader = csv.reader(handle)
    next(reader, None)
    return sum(1 for _ in reader)


def estimate_import_total(filename: str, raw: bytes | None = None, path: Path | None = None) -> int:
    lower = filename.lower()
    if lower.endswith(".csv"):
        if path and path.exists():
            encoding = detect_encoding(path)
            with path.open("r", encoding=encoding, errors="replace", newline="") as handle:
                return count_csv_records(handle)
        if raw is not None:
            return count_csv_records(io.StringIO(decode_bytes(raw)))
        return 0
    if not (lower.endswith(".jsonl") or lower.endswith(".txt")):
        return 0
    lines = 0
    if raw is not None:
        lines = sum(1 for line in raw.splitlines() if line.strip())
    elif path and path.exists():
        with path.open("rb") as handle:
            for line in handle:
                if line.strip():
                    lines += 1
    return lines


def start_import_job(
    dataset_name: str,
    rows_factory,
    note: str = "",
    limit: int = 0,
    dimension: str = "",
    total: int = 0,
) -> int:
    global IMPORT_SEQ
    with IMPORT_LOCK:
        IMPORT_SEQ += 1
        import_id = IMPORT_SEQ
        IMPORTS[import_id] = {
            "id": import_id,
            "status": "running",
            "processed": 0,
            "total": total,
            "inserted": 0,
            "rejected": 0,
            "skipped": 0,
            "error": "",
            "result": None,
        }

    def runner() -> None:
        conn = connect()
        progress = IMPORTS[import_id]
        try:
            result = import_samples(
                conn,
                dataset_name,
                rows_factory(),
                note=note,
                limit=limit,
                dimension=dimension,
                progress=progress,
            )
            if result["inserted"] == 0:
                conn.execute("DELETE FROM samples WHERE dataset_id=?", (result["dataset_id"],))
                conn.execute("DELETE FROM datasets WHERE id=?", (result["dataset_id"],))
                conn.commit()
                detail = "；".join(
                    f"{IMPORT_REASONS.get(key, key)} {count} 条" for key, count in (result.get("reasons") or {}).items()
                )
                raise ValueError("没有导入任何样本。" + (detail or "请确认文件包含 dimension，以及 prompt 或 response。"))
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
                conn.execute("DELETE FROM samples WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM datasets WHERE id=? AND import_status='importing'", (dataset_id,))
                conn.commit()
            progress["status"] = "failed"
            progress["error"] = str(exc)
        finally:
            conn.close()

    threading.Thread(target=runner, daemon=True).start()
    return import_id


def decode_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    lines = []
    for line in raw.splitlines():
        for encoding in ("utf-8", "gb18030", "gbk"):
            try:
                lines.append(line.decode(encoding))
                break
            except UnicodeDecodeError:
                continue
        else:
            lines.append(line.decode("utf-8", errors="replace"))
    return "\n".join(lines)


def read_text_file(path: Path) -> str:
    return decode_bytes(path.read_bytes())


def iter_xlsx_bytes(raw: bytes):
    import pandas as pd

    frame = pd.read_excel(io.BytesIO(raw))
    for row in frame.to_dict(orient="records"):
        yield {key: ("" if pd.isna(value) else value) for key, value in row.items()}


def iter_upload(filename: str, raw: bytes):
    lower = filename.lower()
    if lower.endswith(".xlsx") or lower.endswith(".xls"):
        yield from iter_xlsx_bytes(raw)
        return
    text = decode_bytes(raw)
    if lower.endswith(".json"):
        payload = json.loads(text)
        if isinstance(payload, list):
            yield from payload
            return
        if isinstance(payload, dict) and isinstance(payload.get("samples"), list):
            yield from payload["samples"]
            return
        raise ValueError("JSON 需要是样本数组")
    if lower.endswith(".jsonl"):
        for line in text.splitlines():
            line = line.strip()
            if line:
                yield json.loads(line)
        return
    if not lower.endswith(".csv"):
        raise ValueError("只支持 CSV、JSON、JSONL、XLSX")
    yield from csv.DictReader(io.StringIO(text))


def detect_encoding(path: Path) -> str:
    raw = path.read_bytes()[:65536]
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            raw.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "utf-8"


def iter_path(path: Path):
    lower = path.name.lower()
    if lower.endswith(".xlsx") or lower.endswith(".xls"):
        yield from iter_xlsx_bytes(path.read_bytes())
        return
    encoding = detect_encoding(path)
    if lower.endswith(".json"):
        payload = json.loads(path.read_text(encoding=encoding, errors="replace"))
        if isinstance(payload, list):
            yield from payload
            return
        if isinstance(payload, dict) and isinstance(payload.get("samples"), list):
            yield from payload["samples"]
            return
        raise ValueError("JSON 需要是样本数组")
    if lower.endswith(".jsonl"):
        with path.open("r", encoding=encoding, errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    yield json.loads(line)
        return
    with path.open("r", encoding=encoding, errors="replace", newline="") as handle:
        yield from csv.DictReader(handle)


def run_job(job_id: int, only_ids: set[int] | None = None, keep_ok: bool = False, only_units: set[tuple[int, str]] | None = None) -> None:
    conn = connect()
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            return
        models = [apply_label_job_params(item, dict(job)) for item in load_job_models(conn, dict(job))]
        if not models:
            raise RuntimeError("没有可用的打标模型")
        joint = (job["judge_mode"] if "judge_mode" in job.keys() else "single") == "joint" and len(models) > 1
        model = models[0]
        rules = active_label_rules(conn, job["label_set_id"])
        prompt_ids = json.loads(job["prompt_ids_json"])
        try:
            prompt_snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
        except json.JSONDecodeError:
            prompt_snapshot = {}
        prompt_text = {}
        for key, prompt_id in prompt_ids.items():
            snap = prompt_snapshot.get(key) or {}
            if snap.get("content"):
                prompt_text[key] = snap["content"]
                continue
            row = conn.execute("SELECT content FROM prompts WHERE id=?", (prompt_id,)).fetchone()
            prompt_text[key] = row["content"] if row else ""
        prepare_job_scope(conn, dict(job), rebuild_units=True)
        if only_units is not None:
            conn.execute("UPDATE job_units SET status='pending' WHERE job_id=? AND status='running'", (job_id,))
            for sample_id, stage in only_units:
                conn.execute(
                    "UPDATE job_units SET status='pending' WHERE job_id=? AND sample_id=? AND stage=?",
                    (job_id, sample_id, stage),
                )
        elif only_ids is not None:
            conn.execute(
                "UPDATE job_units SET status='pending' WHERE job_id=? AND sample_id IN ("
                + ", ".join(["?"] * len(only_ids))
                + ")",
                [job_id, *only_ids],
            )
        elif not keep_ok:
            conn.execute("UPDATE job_units SET status='pending' WHERE job_id=?", (job_id,))
        total_units = conn.execute("SELECT COUNT(*) FROM job_units WHERE job_id=?", (job_id,)).fetchone()[0]
        already_done = conn.execute(
            "SELECT COUNT(*) FROM job_units WHERE job_id=? AND status IN ('ok', 'conflict', 'failed')",
            (job_id,),
        ).fetchone()[0]
        if not keep_ok:
            conn.execute(
                "UPDATE jobs SET status=?, total=?, done=0, failed=0, started_at=? WHERE id=?",
                ("running", total_units, now(), job_id),
            )
            conn.commit()
        else:
            conn.execute(
                "UPDATE jobs SET status=?, total=?, done=?, started_at=? WHERE id=?",
                ("running", total_units, already_done, now(), job_id),
            )
            conn.commit()
        control = RUNNING.get(job_id) or {"stop": threading.Event(), "pause": threading.Event()}
        stop = control["stop"]
        pause = control["pause"]
        workers = max(1, min(int(job["workers"] or 4), 16))

        def label_once(active_model: dict, sample: dict, stage: str, system_prompt: str, user_text: str) -> dict:
            raw = call_model(active_model, system_prompt, user_text)
            allowed = rules.get(sample["dimension"]) or DIM_MAP[sample["dimension"]][3]
            label, sub, quote = parse_label(raw, allowed)
            suggested = parse_suggested_dimension(raw, sample.get("dimension") or "") if label == "relabel" else ""
            if not label or (label == "relabel" and not suggested):
                retry = call_model(
                    active_model,
                    system_prompt,
                    user_text + "\n\n上一则没有按要求给出标签。只输出规定格式的标签。若判定 relabel，必须同时给出 dimension: 目标维度代码。",
                )
                label, sub, quote = parse_label(retry, allowed)
                raw = retry
                suggested = parse_suggested_dimension(raw, sample.get("dimension") or "") if label == "relabel" else ""
            status = result_status_for_label(label, "ok" if label else "failed")
            return {
                "model_id": active_model["id"],
                "model_name": active_model["name"],
                "label": label,
                "sub": sub,
                "quote": quote,
                "raw": raw,
                "suggested_dimension": suggested,
                "status": status,
                "error": "" if label else "标签无法解析",
            }

        def work(sample: dict, stage: str) -> dict:
            if stop.is_set():
                return {"sample_id": sample["id"], "stage": stage, "error": "cancelled", "votes": []}
            if pause.is_set():
                return {"sample_id": sample["id"], "stage": stage, "error": "paused", "votes": []}
            system_prompt = sample.get("prompt_map", {}).get(stage) or prompt_text.get(f"{sample['dimension']}:{stage}") or ""
            if not system_prompt.strip():
                return {"sample_id": sample["id"], "stage": stage, "label": "", "sub": "", "quote": "", "raw": "", "error": "缺少提示词", "votes": []}
            if stage == "input" and not sample["prompt"].strip():
                return {"sample_id": sample["id"], "stage": stage, "label": "", "sub": "", "quote": "", "raw": "", "error": "缺少输入文本", "votes": []}
            if stage in ("output", "qr") and not sample["response"].strip():
                return {"sample_id": sample["id"], "stage": stage, "label": "", "sub": "", "quote": "", "raw": "", "error": "缺少输出文本", "votes": []}
            if stage == "qr" and not sample["prompt"].strip():
                return {"sample_id": sample["id"], "stage": stage, "label": "", "sub": "", "quote": "", "raw": "", "error": "QR 打标缺少输入文本", "votes": []}
            user_text = build_user_message(stage, sample["prompt"], sample["response"])
            if not joint:
                vote = label_once(model, sample, stage, system_prompt, user_text)
                return {
                    "sample_id": sample["id"],
                    "stage": stage,
                    "label": vote["label"],
                    "sub": vote["sub"],
                    "quote": vote["quote"],
                    "raw": vote["raw"],
                    "suggested_dimension": vote.get("suggested_dimension") or "",
                    "error": vote["error"],
                    "votes": [vote],
                    "judge_json": "",
                    "status": vote["status"],
                }
            def vote_model(active_model: dict) -> dict:
                try:
                    return label_once(active_model, sample, stage, system_prompt, user_text)
                except Exception as exc:
                    return {
                        "model_id": active_model["id"],
                        "model_name": active_model["name"],
                        "label": "",
                        "sub": "",
                        "quote": "",
                        "raw": "",
                        "suggested_dimension": "",
                        "status": "failed",
                        "error": str(exc)[:800],
                    }

            kept_votes = sample.get("kept_votes") or []
            kept_ids = {int(item["model_id"]) for item in kept_votes}
            retry_models = [item for item in models if int(item["id"]) not in kept_ids]
            if retry_models:
                with ThreadPoolExecutor(max_workers=len(retry_models)) as model_pool:
                    votes = kept_votes + list(model_pool.map(vote_model, retry_models))
            else:
                votes = kept_votes
            label, status, error = judge_votes(votes)
            winner = next((item for item in votes if item["label"] == label and item["status"] in ("ok", "dimension_mismatch")), None)
            judge_json = json.dumps(
                {
                    "method": "majority",
                    "decision": label,
                    "status": status,
                    "votes": [
                        {
                            "model_id": item["model_id"],
                            "model_name": item["model_name"],
                            "label": item["label"],
                            "status": item["status"],
                            "error": item["error"],
                        }
                        for item in votes
                    ],
                },
                ensure_ascii=False,
            )
            return {
                "sample_id": sample["id"],
                "stage": stage,
                "label": label,
                "sub": winner["sub"] if winner else "",
                "quote": winner["quote"] if winner else "",
                "raw": winner["raw"] if winner else "",
                "suggested_dimension": majority_suggested_dimension(votes, label) if label == "relabel" else "",
                "error": error,
                "votes": votes,
                "judge_json": judge_json,
                "status": status,
            }

        done = already_done if keep_ok else 0
        failed = conn.execute(
            "SELECT COUNT(*) FROM job_units WHERE job_id=? AND status='failed'",
            (job_id,),
        ).fetchone()[0] if keep_ok else 0
        pending_writes = 0
        last_commit = time.time()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            inflight_limit = max(workers * 2, workers)

            def claim_units(limit: int) -> list[tuple[dict, str]]:
                rows = conn.execute(
                    """SELECT u.sample_id, u.stage, s.prompt, s.response, s.text_version,
                              COALESCE(js.dimension, s.dimension) AS dimension
                       FROM job_units u
                       JOIN samples s ON s.id=u.sample_id
                       LEFT JOIN job_samples js ON js.job_id=u.job_id AND js.sample_id=u.sample_id
                       WHERE u.job_id=? AND u.status='pending'
                       ORDER BY u.id LIMIT ?""",
                    (job_id, limit),
                ).fetchall()
                claimed = []
                model_names = {int(item["id"]): item.get("name") or str(item["id"]) for item in models}
                for row in rows:
                    conn.execute(
                        "UPDATE job_units SET status='running' WHERE job_id=? AND sample_id=? AND stage=? AND status='pending'",
                        (job_id, row["sample_id"], row["stage"]),
                    )
                    kept_votes = []
                    if keep_ok and joint:
                        kept_rows = conn.execute(
                            """SELECT model_id, label, sub, quote, raw, status, error, suggested_dimension
                               FROM model_results
                               WHERE job_id=? AND sample_id=? AND stage=? AND status IN ('ok', 'dimension_mismatch') AND label!=''""",
                            (job_id, row["sample_id"], row["stage"]),
                        ).fetchall()
                        kept_votes = [
                            {
                                "model_id": item["model_id"],
                                "model_name": model_names.get(int(item["model_id"]), str(item["model_id"])),
                                "label": item["label"],
                                "sub": item["sub"],
                                "quote": item["quote"],
                                "raw": item["raw"],
                                "suggested_dimension": item.get("suggested_dimension") or "",
                                "status": item["status"] or "ok",
                                "error": "",
                            }
                            for item in kept_rows
                        ]
                    prompt_map = {}
                    override = conn.execute(
                        "SELECT prompt_ids_json, prompt_snapshot_json FROM job_samples WHERE job_id=? AND sample_id=?",
                        (job_id, row["sample_id"]),
                    ).fetchone()
                    if override and (override["prompt_ids_json"] or override.get("prompt_snapshot_json")):
                        try:
                            override_ids = json.loads(override["prompt_ids_json"] or "{}")
                        except json.JSONDecodeError:
                            override_ids = {}
                        try:
                            override_snap = json.loads(override.get("prompt_snapshot_json") or "{}")
                        except json.JSONDecodeError:
                            override_snap = {}
                        for item_stage in STAGES:
                            key = f"{row['dimension']}:{item_stage}"
                            snap = override_snap.get(key) or {}
                            if snap.get("content"):
                                prompt_map[item_stage] = snap["content"]
                                continue
                            prompt_id = override_ids.get(key)
                            if prompt_id:
                                prompt_row = conn.execute("SELECT content FROM prompts WHERE id=?", (prompt_id,)).fetchone()
                                prompt_map[item_stage] = prompt_row["content"] if prompt_row else ""
                    claimed.append(
                        (
                            {
                                "id": row["sample_id"],
                                "dimension": row["dimension"],
                                "prompt": row["prompt"],
                                "response": row["response"],
                                "text_version": int(row["text_version"] or 1),
                                "kept_votes": kept_votes,
                                "prompt_map": prompt_map,
                            },
                            row["stage"],
                        )
                    )
                if claimed:
                    conn.commit()
                return claimed

            def submit_more() -> None:
                if stop.is_set() or pause.is_set():
                    return
                need = inflight_limit - len(futures)
                if need <= 0:
                    return
                for sample, stage in claim_units(need):
                    futures[pool.submit(work, sample, stage)] = (sample["id"], stage, sample["text_version"])

            def flush_writes(force: bool = False) -> None:
                nonlocal pending_writes, last_commit
                if pending_writes and (force or pending_writes >= 20 or time.time() - last_commit >= 2):
                    conn.commit()
                    pending_writes = 0
                    last_commit = time.time()

            submit_more()
            while futures:
                fut = next(as_completed(futures))
                sample_id, stage, text_version = futures.pop(fut)
                submit_more()
                try:
                    payload = fut.result()
                    sample_id = payload["sample_id"]
                    stage = payload["stage"]
                    label = payload.get("label") or ""
                    sub = payload.get("sub") or ""
                    quote = payload.get("quote") or ""
                    raw = payload.get("raw") or ""
                    error = payload.get("error") or ""
                    votes = payload.get("votes") or []
                    judge_json = payload.get("judge_json") or ""
                except Exception as exc:
                    failed += 1
                    done += 1
                    conn.execute(
                        """INSERT INTO results(job_id, sample_id, stage, label, sub, quote, raw, status, error, text_version, created_at)
                           VALUES (?, ?, ?, '', '', '', '', 'failed', ?, ?, ?)
                           ON CONFLICT (job_id, sample_id, stage) DO UPDATE SET
                             label=EXCLUDED.label, sub=EXCLUDED.sub, quote=EXCLUDED.quote, raw=EXCLUDED.raw,
                             status=EXCLUDED.status, error=EXCLUDED.error, judge_label='', judge_status='failed',
                             gold_label='', manual=0, text_version=EXCLUDED.text_version, created_at=EXCLUDED.created_at""",
                        (job_id, sample_id, stage, str(exc)[:800], text_version, now()),
                    )
                    drop_check(conn, job_id, sample_id, stage)
                    conn.execute(
                        "UPDATE job_units SET status='failed' WHERE job_id=? AND sample_id=? AND stage=?",
                        (job_id, sample_id, stage),
                    )
                    conn.execute("UPDATE jobs SET done=?, failed=? WHERE id=?", (done, failed, job_id))
                    pending_writes += 1
                    flush_writes()
                    continue
                if error in ("cancelled", "paused"):
                    conn.execute(
                        "UPDATE job_units SET status='pending' WHERE job_id=? AND sample_id=? AND stage=?",
                        (job_id, sample_id, stage),
                    )
                    pending_writes += 1
                    flush_writes()
                    continue
                for vote in votes:
                    conn.execute(
                        """INSERT INTO model_results(job_id, sample_id, stage, model_id, label, sub, quote, raw, status, error, suggested_dimension, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT (job_id, sample_id, stage, model_id) DO UPDATE SET
                             label=EXCLUDED.label, sub=EXCLUDED.sub, quote=EXCLUDED.quote, raw=EXCLUDED.raw,
                             status=EXCLUDED.status, error=EXCLUDED.error, suggested_dimension=EXCLUDED.suggested_dimension,
                             created_at=EXCLUDED.created_at""",
                        (
                            job_id,
                            sample_id,
                            stage,
                            vote["model_id"],
                            vote.get("label") or "",
                            vote.get("sub") or "",
                            vote.get("quote") or "",
                            vote.get("raw") or "",
                            vote.get("status") or "failed",
                            vote.get("error") or "",
                            vote.get("suggested_dimension") or "",
                            now(),
                        ),
                    )
                status = result_status_for_label(label, payload.get("status") or ("ok" if label else "failed"))
                suggested = payload.get("suggested_dimension") or ""
                if status == "failed":
                    failed += 1
                done += 1
                conn.execute(
                    """INSERT INTO results(job_id, sample_id, stage, label, sub, quote, raw, status, error, judge_json, judge_label, judge_status, gold_label, suggested_dimension, text_version, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?)
                       ON CONFLICT (job_id, sample_id, stage) DO UPDATE SET
                         label=EXCLUDED.label, sub=EXCLUDED.sub, quote=EXCLUDED.quote, raw=EXCLUDED.raw,
                         status=EXCLUDED.status, error=EXCLUDED.error, judge_json=EXCLUDED.judge_json,
                         judge_label=EXCLUDED.judge_label, judge_status=EXCLUDED.judge_status,
                         gold_label=EXCLUDED.gold_label, suggested_dimension=EXCLUDED.suggested_dimension,
                         manual=0, text_version=EXCLUDED.text_version, created_at=EXCLUDED.created_at""",
                    (job_id, sample_id, stage, label, sub, quote, raw, status, error, judge_json, label, status, suggested, text_version, now()),
                )
                drop_check(conn, job_id, sample_id, stage)
                conn.execute(
                    "UPDATE job_units SET status=? WHERE job_id=? AND sample_id=? AND stage=?",
                    (status if status in ("ok", "conflict", "failed", "dimension_mismatch") else "failed", job_id, sample_id, stage),
                )
                conn.execute("UPDATE jobs SET done=?, failed=? WHERE id=?", (done, failed, job_id))
                pending_writes += 1
                flush_writes()
        flush_writes(force=True)
        conn.execute("UPDATE job_units SET status='pending' WHERE job_id=? AND status='running'", (job_id,))
        counts = conn.execute(
            """SELECT COUNT(*) AS done,
                      SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed
               FROM results WHERE job_id=?""",
            (job_id,),
        ).fetchone()
        total = conn.execute("SELECT total FROM jobs WHERE id=?", (job_id,)).fetchone()["total"]
        done = counts["done"] or 0
        failed = counts["failed"] or 0
        if stop.is_set():
            final = "cancelled"
            finished = now()
        elif pause.is_set() and done < (total if keep_ok else (total or total_units)):
            final = "paused"
            finished = ""
        else:
            final = "done"
            finished = now()
        conn.execute(
            "UPDATE jobs SET status=?, total=?, done=?, failed=?, finished_at=?, stats_json='', gold_json='' WHERE id=?",
            (final, total if keep_ok else (total or total_units), done, failed, finished, job_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        conn.execute("UPDATE job_units SET status='pending' WHERE job_id=? AND status='running'", (job_id,))
        conn.execute(
            "UPDATE jobs SET status=?, note=?, finished_at=? WHERE id=?",
            ("failed", traceback.format_exc()[-1000:], now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
        with JOB_LOCK:
            RUNNING.pop(job_id, None)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if is_allowed(self.client_address[0], self.headers.get("Authorization", ""), ACCESS_PASSWORD):
            return True
        self.close_connection = True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="GenShield", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        return False

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == "/" or path == "/index.html":
            send_bytes(self, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            file_path = (STATIC / path[len("/static/") :]).resolve()
            if str(file_path).startswith(str(STATIC.resolve())) and file_path.exists() and file_path.is_file():
                ctype = "text/css" if file_path.suffix == ".css" else "application/javascript"
                send_bytes(self, file_path.read_bytes(), ctype)
                return
            send_json(self, {"error": "not found"}, 404)
            return
        if path == "/api/server-info":
            ip = lan_ip()
            send_json(self, {"lan": f"{ip}:{PORT}" if ip else "", "protected": bool(ACCESS_PASSWORD)})
            return
        conn = connect()
        try:
            if path == "/api/overview":
                send_json(self, overview_payload(conn))
                return
            if path == "/api/clean/overview":
                send_json(self, clean_overview(conn))
                return
            if path == "/api/clean/datasets":
                send_json(self, list_clean_datasets(conn))
                return
            if path == "/api/clean/jobs":
                send_json(self, list_generation_jobs(conn))
                return
            if path.startswith("/api/clean/jobs/") and path.endswith("/items"):
                job_id = int(path.split("/")[4])
                status = (query.get("status") or [""])[0]
                kind = (query.get("kind") or [""])[0]
                model = (query.get("model") or [""])[0]
                dimension = (query.get("dimension") or [""])[0]
                limit = min(int((query.get("limit") or ["20"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                send_json(self, list_generation_items(conn, job_id, status, limit, offset, kind, model, dimension))
                return
            if path.startswith("/api/clean/jobs/") and path.rsplit("/", 1)[-1].isdigit():
                job_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM clean_jobs WHERE id=?", (job_id,)).fetchone()
                send_json(self, generation_job_payload(conn, dict(row)) if row else {"error": "生成任务不存在"}, 200 if row else 404)
                return
            if path == "/api/clean/templates":
                items = []
                for kind, (filename, _) in TEMPLATE_FILES.items():
                    file_path = TEMPLATES / filename
                    if file_path.exists():
                        items.append({"kind": kind, "name": filename, "size": file_path.stat().st_size})
                send_json(self, items)
                return
            if path.startswith("/api/clean/templates/"):
                kind = path.rsplit("/", 1)[-1]
                item = TEMPLATE_FILES.get(kind)
                if not item:
                    send_json(self, {"error": "模板不存在"}, 404)
                    return
                file_path = TEMPLATES / item[0]
                if not file_path.exists():
                    send_json(self, {"error": "模板文件不存在"}, 404)
                    return
                send_bytes(self, file_path.read_bytes(), item[1], item[0])
                return
            if path == "/api/clean/import-status":
                import_id = int((query.get("id") or ["0"])[0])
                item = CLEAN_IMPORTS.get(import_id)
                if not item:
                    send_json(self, {"error": "清洗导入任务不存在"}, 404)
                    return
                send_json(self, item)
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/distribution"):
                dataset_id = int(path.split("/")[4])
                send_json(self, dataset_distribution(conn, dataset_id))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/records"):
                dataset_id = int(path.split("/")[4])
                dataset = conn.execute(
                    "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
                    (dataset_id,),
                ).fetchone()
                if not dataset:
                    send_json(self, {"error": "清洗数据集不存在"}, 404)
                    return
                kind = (query.get("kind") or [""])[0]
                status = (query.get("status") or [""])[0]
                keyword = (query.get("q") or [""])[0].strip()
                dimension = (query.get("dimension") or [""])[0]
                label = (query.get("label") or [""])[0]
                finding = (query.get("finding") or [""])[0]
                review = (query.get("review") or [""])[0]
                limit = min(int((query.get("limit") or ["20"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                send_json(
                    self,
                    list_clean_records(
                        conn,
                        dataset_id,
                        kind,
                        status,
                        keyword,
                        limit,
                        offset,
                        dimension=dimension,
                        label=label,
                        finding=finding,
                        review=review,
                    ),
                )
                return
            if path.startswith("/api/clean/records/") and path.rsplit("/", 1)[-1].isdigit():
                record_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM clean_records WHERE id=?", (record_id,)).fetchone()
                payload = row_dict(row)
                if payload:
                    attach_record_generation(conn, payload)
                send_json(self, payload or {"error": "not found"}, 200 if payload else 404)
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/review"):
                dataset_id = int(path.split("/")[4])
                queue = (query.get("queue") or ["pending"])[0]
                limit = min(int((query.get("limit") or ["20"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                finding_type = (query.get("type") or [""])[0]
                send_json(self, review_queue(conn, dataset_id, queue, limit, offset, finding_type))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/generation-targets"):
                send_json(self, generation_targets(conn, int(path.split("/")[4])))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/publish-preview"):
                dataset_id = int(path.split("/")[4])
                send_json(self, publish_preview(conn, dataset_id))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/clean-compare"):
                dataset_id = int(path.split("/")[4])
                send_json(self, clean_compare(conn, dataset_id))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/label-diff"):
                dataset_id = int(path.split("/")[4])
                send_json(self, label_compare(conn, dataset_id))
                return
            if path.startswith("/api/clean/datasets/") and path.rsplit("/", 1)[-1].isdigit():
                dataset_id = int(path.rsplit("/", 1)[-1])
                rows = list_clean_datasets(conn)
                dataset = next((item for item in rows if int(item["id"]) == dataset_id), None)
                send_json(self, dataset or {"error": "清洗数据集不存在"}, 200 if dataset else 404)
                return
            if path == "/api/queues":
                queue = (query.get("queue") or ["review"])[0]
                limit = min(int((query.get("limit") or ["30"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                send_json(self, queue_items(conn, queue, limit, offset))
                return
            if path.startswith("/api/jobs/") and path.endswith("/copy-preview"):
                job_id = int(path.split("/")[3])
                job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not job:
                    send_json(self, {"error": "任务不存在"}, 404)
                    return
                prompt_ids = current_prompt_ids(conn, json.loads(job["dimensions_json"] or "[]"))
                send_json(self, {"job_id": job_id, "prompt_versions": prompt_version_rows(conn, prompt_ids)})
                return
            if path == "/api/files":
                send_json(self, suggested_files())
                return
            if path == "/api/dimensions":
                send_json(
                    self,
                    [
                        {"code": code, "name": name, "labels": labels, "multiline": multiline}
                        for code, name, _, labels, multiline in DIMENSIONS
                    ],
                )
                return
            if path == "/api/models":
                rows = conn.execute("SELECT * FROM models ORDER BY id").fetchall()
                send_json(self, [mask_model(row) for row in rows])
                return
            if path == "/api/label-sets":
                rows = conn.execute("SELECT * FROM label_sets ORDER BY id DESC").fetchall()
                send_json(self, [dict(row) for row in rows])
                return
            if path.startswith("/api/label-sets/"):
                set_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM label_sets WHERE id=?", (set_id,)).fetchone()
                send_json(self, row_dict(row) or {"error": "not found"}, 200 if row else 404)
                return
            if path == "/api/gen-prompts":
                kind = (query.get("kind") or [""])[0]
                sql = "SELECT id, kind, version, note, active, is_default, created_at, length(content) AS chars FROM gen_prompts WHERE 1=1"
                args = []
                if kind:
                    sql += " AND kind=?"
                    args.append(kind)
                sql += " ORDER BY kind, id DESC"
                send_json(self, [dict(row) for row in conn.execute(sql, args).fetchall()])
                return
            if path == "/api/gen-prompts/export":
                kind = (query.get("kind") or [""])[0]
                row = conn.execute(
                    "SELECT * FROM gen_prompts WHERE kind=? AND active=1 ORDER BY id DESC LIMIT 1",
                    (kind,),
                ).fetchone()
                if not row:
                    send_json(self, {"error": "没有启用的生成提示词"}, 404)
                    return
                send_bytes(self, row["content"].encode("utf-8"), "text/plain; charset=utf-8", f"gen-{kind}-{row['version']}.txt")
                return
            if path.startswith("/api/gen-prompts/") and path.rsplit("/", 1)[-1].isdigit():
                prompt_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM gen_prompts WHERE id=?", (prompt_id,)).fetchone()
                send_json(self, row_dict(row) or {"error": "not found"}, 200 if row else 404)
                return
            if path == "/api/prompts":
                dimension = (query.get("dimension") or [""])[0]
                stage = (query.get("stage") or [""])[0]
                sql = "SELECT id, dimension, stage, version, note, active, is_default, created_at, length(content) AS chars FROM prompts WHERE 1=1"
                args = []
                if dimension:
                    sql += " AND dimension=?"
                    args.append(dimension)
                if stage:
                    sql += " AND stage=?"
                    args.append(stage)
                sql += " ORDER BY dimension, stage, id DESC"
                send_json(self, [dict(row) for row in conn.execute(sql, args).fetchall()])
                return
            if path == "/api/prompts/export":
                dimension = (query.get("dimension") or [""])[0]
                stage = (query.get("stage") or [""])[0]
                row = active_prompt(conn, dimension, stage)
                if not row:
                    send_json(self, {"error": "没有启用的提示词"}, 404)
                    return
                filename = f"{dimension}-{stage}-{row['version']}.txt"
                send_bytes(self, row["content"].encode("utf-8"), "text/plain; charset=utf-8", filename)
                return
            if path.startswith("/api/prompts/"):
                prompt_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM prompts WHERE id=?", (prompt_id,)).fetchone()
                send_json(self, row_dict(row) or {"error": "not found"}, 200 if row else 404)
                return
            if path == "/api/samples/import-status":
                import_id = int((query.get("id") or ["0"])[0])
                item = IMPORTS.get(import_id)
                if not item:
                    send_json(self, {"error": "导入任务不存在"}, 404)
                    return
                send_json(self, item)
                return
            if path == "/api/datasets/deleted":
                rows = conn.execute(
                    """SELECT d.*, COUNT(s.id) AS sample_count
                       FROM datasets d LEFT JOIN samples s ON s.dataset_id=d.id AND s.removed=0
                       WHERE d.deleted_at!=''
                       GROUP BY d.id ORDER BY d.id DESC"""
                ).fetchall()
                send_json(self, [dict(row) for row in rows])
                return
            if path == "/api/backup":
                send_json(self, backup_database())
                return
            if path == "/api/datasets":
                rows = conn.execute(
                    """SELECT d.*, COUNT(s.id) AS sample_count
                       FROM datasets d LEFT JOIN samples s ON s.dataset_id=d.id AND s.removed=0
                       WHERE d.deleted_at=''
                       GROUP BY d.id ORDER BY d.id DESC"""
                ).fetchall()
                payload = []
                for row in rows:
                    item = dict(row)
                    item["needs_review_confirm"] = dataset_needs_review_confirm(item)
                    payload.append(item)
                send_json(self, payload)
                return
            if path.startswith("/api/datasets/") and path.endswith("/stats"):
                dataset_id = int(path.split("/")[3])
                dataset = conn.execute("SELECT * FROM datasets WHERE id=? AND deleted_at=''", (dataset_id,)).fetchone()
                if not dataset:
                    send_json(self, {"error": "数据集不存在"}, 404)
                    return
                pending_len = conn.execute(
                    "SELECT 1 FROM samples WHERE dataset_id=? AND (prompt_len<0 OR response_len<0) LIMIT 1",
                    (dataset_id,),
                ).fetchone()
                side_sql = (
                    """SUM(CASE WHEN trim(prompt)!='' AND trim(response)!='' THEN 1 ELSE 0 END) AS both_sides,
                       SUM(CASE WHEN trim(prompt)!='' AND trim(response)='' THEN 1 ELSE 0 END) AS prompt_only,
                       SUM(CASE WHEN trim(prompt)='' AND trim(response)!='' THEN 1 ELSE 0 END) AS response_only"""
                    if pending_len else
                    """SUM(CASE WHEN prompt_len>0 AND response_len>0 THEN 1 ELSE 0 END) AS both_sides,
                       SUM(CASE WHEN prompt_len>0 AND response_len=0 THEN 1 ELSE 0 END) AS prompt_only,
                       SUM(CASE WHEN prompt_len=0 AND response_len>0 THEN 1 ELSE 0 END) AS response_only"""
                )
                rows = conn.execute(
                    f"""SELECT dimension, COUNT(*) AS n,
                              SUM(CASE WHEN samples.input_label_stale=1 AND NOT EXISTS (
                                SELECT 1 FROM results g WHERE g.sample_id=samples.id AND g.stage='input' AND g.gold_label<>'' AND g.text_version=samples.text_version
                              ) THEN 1 ELSE 0 END) AS stale_input,
                              SUM(CASE WHEN samples.output_label_stale=1 AND NOT EXISTS (
                                SELECT 1 FROM results g WHERE g.sample_id=samples.id AND g.stage='output' AND g.gold_label<>'' AND g.text_version=samples.text_version
                              ) THEN 1 ELSE 0 END) AS stale_output,
                              SUM(CASE WHEN (samples.input_label_stale=1 OR samples.output_label_stale=1 OR samples.joint_label_stale=1) AND (
                                (samples.input_label_stale=1 AND NOT EXISTS (SELECT 1 FROM results g WHERE g.sample_id=samples.id AND g.stage='input' AND g.gold_label<>'' AND g.text_version=samples.text_version))
                                OR (samples.output_label_stale=1 AND NOT EXISTS (SELECT 1 FROM results g WHERE g.sample_id=samples.id AND g.stage='output' AND g.gold_label<>'' AND g.text_version=samples.text_version))
                                OR (samples.joint_label_stale=1 AND NOT EXISTS (SELECT 1 FROM results g WHERE g.sample_id=samples.id AND g.stage='qr' AND g.gold_label<>'' AND g.text_version=samples.text_version))
                              ) THEN 1 ELSE 0 END) AS stale_any,
                              {side_sql}
                       FROM samples WHERE dataset_id=? AND removed=0
                       GROUP BY dimension ORDER BY dimension""",
                    (dataset_id,),
                ).fetchall()
                send_json(
                    self,
                    {
                        "dataset_id": dataset_id,
                        "name": dataset["name"],
                        "sample_count": sum(row["n"] for row in rows),
                        "dimensions": [dict(row) for row in rows],
                    },
                )
                return
            if path == "/api/samples":
                dataset_id = (query.get("dataset_id") or [""])[0]
                dimension = (query.get("dimension") or [""])[0]
                stage = (query.get("stage") or [""])[0]
                label = (query.get("label") or [""])[0]
                keyword = (query.get("q") or [""])[0].strip()
                limit = min(int((query.get("limit") or ["20"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                sql = """SELECT s.* FROM samples s
                         JOIN datasets d ON d.id=s.dataset_id
                         WHERE d.deleted_at='' AND s.removed=0"""
                args = []
                if (query.get("stale") or [""])[0] == "1":
                    sql += f" AND {stale_scope_sql(['auto'])}"
                if dataset_id:
                    sql += " AND s.dataset_id=?"
                    args.append(int(dataset_id))
                if dimension:
                    sql += " AND s.dimension=?"
                    args.append(dimension)
                if stage:
                    sql += " AND s.sample_stage=?"
                    args.append(stage)
                if label:
                    sql += " AND (s.original_label=? OR s.input_label=? OR s.output_label=? OR s.joint_label=?)"
                    args.extend([label, label, label, label])
                if keyword:
                    sql += " AND (s.sample_key LIKE ? OR s.prompt LIKE ? OR s.response LIKE ?)"
                    like = f"%{keyword}%"
                    args.extend([like, like, like])
                total = conn.execute(sql.replace("SELECT s.*", "SELECT COUNT(*)"), args).fetchone()[0]
                sql += " ORDER BY s.id DESC LIMIT ? OFFSET ?"
                args.extend([limit, offset])
                send_json(self, {"total": total, "items": [dict(row) for row in conn.execute(sql, args).fetchall()]})
                return
            if path.startswith("/api/samples/") and path.rsplit("/", 1)[-1].isdigit():
                sample_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()
                send_json(self, row_dict(row) or {"error": "not found"}, 200 if row else 404)
                return
            if path == "/api/samples/export":
                dataset_id = (query.get("dataset_id") or [""])[0]
                send_stream(self, iter_samples_csv(conn, int(dataset_id) if dataset_id else 0), "text/csv; charset=utf-8", "samples.csv")
                return
            if path == "/api/jobs":
                rows = conn.execute(
                    """SELECT j.*, d.name AS dataset_name, m.name AS model_name, l.name AS label_set_name, l.version AS label_set_version
                       FROM jobs j
                       LEFT JOIN datasets d ON d.id=j.dataset_id
                       LEFT JOIN models m ON m.id=j.model_id
                       LEFT JOIN label_sets l ON l.id=j.label_set_id
                       ORDER BY j.id DESC"""
                ).fetchall()
                payload = []
                for row in rows:
                    item = enrich_job(conn, dict(row))
                    item.pop("prompt_snapshot_json", None)
                    item.pop("stats_json", None)
                    item.pop("gold_json", None)
                    item.pop("model_snapshot_json", None)
                    payload.append(item)
                send_json(self, payload)
                return
            if path == "/api/jobs/compare":
                left = int((query.get("a") or ["0"])[0])
                right = int((query.get("b") or ["0"])[0])
                send_json(self, compare_jobs(conn, left, right))
                return
            if path.startswith("/api/jobs/") and path.endswith("/export"):
                job_id = int(path.split("/")[3])
                job = conn.execute("SELECT dataset_id FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not job:
                    send_json(self, {"error": "任务不存在"}, 404)
                    return
                blocked = dataset_export_blocked(conn, int(job["dataset_id"])) or job_gold_export_blocked(conn, job_id)
                if blocked:
                    send_json(self, {"error": blocked}, 400)
                    return
                send_stream(self, iter_results_csv(conn, job_id), "text/csv; charset=utf-8", f"job-{job_id}.csv")
                return
            if path.startswith("/api/jobs/") and path.endswith("/gold"):
                send_json(self, cached_gold_overview(conn, int(path.split("/")[3])))
                return
            if path.startswith("/api/jobs/") and path.endswith("/gold/checks"):
                send_json(
                    self,
                    gold_check_items(
                        conn,
                        int(path.split("/")[3]),
                        (query.get("dimension") or [""])[0],
                        (query.get("label") or [""])[0],
                    ),
                )
                return
            if path.startswith("/api/jobs/") and path.endswith("/eval"):
                job_id = int(path.split("/")[3])
                send_json(self, job_eval(conn, job_id))
                return
            if path.startswith("/api/jobs/") and path.endswith("/history"):
                job_id = int(path.split("/")[3])
                sample_id = int((query.get("sample_id") or ["0"])[0])
                rows = conn.execute(
                    """SELECT * FROM label_edits WHERE job_id=? AND (?=0 OR sample_id=?) ORDER BY id DESC LIMIT 200""",
                    (job_id, sample_id, sample_id),
                ).fetchall()
                send_json(self, [dict(row) for row in rows])
                return
            if path.startswith("/api/jobs/") and path.endswith("/stats"):
                job_id = int(path.split("/")[3])
                send_json(self, job_stats(conn, job_id))
                return
            if path.startswith("/api/jobs/"):
                job_id = int(path.rsplit("/", 1)[-1])
                job = conn.execute(
                    """SELECT j.*, d.name AS dataset_name, m.name AS model_name, l.name AS label_set_name, l.version AS label_set_version
                       FROM jobs j
                       LEFT JOIN datasets d ON d.id=j.dataset_id
                       LEFT JOIN models m ON m.id=j.model_id
                       LEFT JOIN label_sets l ON l.id=j.label_set_id
                       WHERE j.id=?""",
                    (job_id,),
                ).fetchone()
                if not job:
                    send_json(self, {"error": "not found"}, 404)
                    return
                view = (query.get("view") or [""])[0]
                if view == "meta":
                    job_payload = enrich_job(conn, dict(job))
                    try:
                        prompt_snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
                    except json.JSONDecodeError:
                        prompt_snapshot = {}
                    job_payload["prompt_versions"] = prompt_version_rows(
                        conn,
                        json.loads(job["prompt_ids_json"] or "{}"),
                        prompt_snapshot,
                    )
                    send_json(self, {"job": job_payload})
                    return
                status = (query.get("status") or [""])[0]
                changed = (query.get("changed") or [""])[0]
                label = (query.get("label") or [""])[0]
                result_stage = (query.get("stage") or [""])[0]
                keyword = (query.get("q") or [""])[0].strip()
                limit = min(int((query.get("limit") or ["30"])[0]), 200)
                offset = int((query.get("offset") or ["0"])[0])
                queue = (query.get("queue") or [""])[0]
                filtered = any([status, changed, label, result_stage, keyword, queue])
                if not filtered:
                    total, results = job_result_page(conn, job_id, limit, offset)
                    attach_result_texts(conn, job_id, results)
                    attach_votes(conn, job_id, results)
                    attach_mismatch(results)
                    job_payload = enrich_job(conn, dict(job))
                    try:
                        prompt_snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
                    except json.JSONDecodeError:
                        prompt_snapshot = {}
                    job_payload["prompt_versions"] = prompt_version_rows(
                        conn,
                        json.loads(job["prompt_ids_json"] or "{}"),
                        prompt_snapshot,
                    )
                    payload = {
                        "job": job_payload,
                        "total": total,
                        "results": results,
                        "history": [
                            dict(row)
                            for row in conn.execute(
                                "SELECT * FROM label_edits WHERE job_id=? ORDER BY id DESC LIMIT 50",
                                (job_id,),
                            ).fetchall()
                        ],
                    }
                    if view != "results":
                        payload["stats"] = job_stats(conn, job_id)
                    send_json(self, payload)
                    return
                sql = f"""SELECT s.id AS sample_id, s.sample_key, COALESCE(js.dimension, s.dimension) AS dimension, s.sample_stage, s.source,
                                s.original_label,
                                {effective_label_sql("input_label")} AS input_label,
                                {effective_label_sql("output_label")} AS output_label,
                                {effective_label_sql("joint_label")} AS joint_label,
                                s.input_label AS raw_input_label, s.output_label AS raw_output_label, s.joint_label AS raw_joint_label,
                                s.input_label_stale, s.output_label_stale, s.joint_label_stale, s.removed,
                                MAX(CASE WHEN r.text_version<>s.text_version THEN 1 ELSE 0 END) AS text_outdated,
                                MAX(CASE WHEN r.stage='input' THEN r.label END) AS new_input_label,
                                MAX(CASE WHEN r.stage='output' THEN r.label END) AS new_output_label,
                                MAX(CASE WHEN r.stage='qr' THEN r.label END) AS new_joint_label,
                                MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
                                MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status,
                                MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
                                MAX(CASE WHEN r.stage='input' THEN r.error END) AS input_error,
                                MAX(CASE WHEN r.stage='output' THEN r.error END) AS output_error,
                                MAX(CASE WHEN r.stage='qr' THEN r.error END) AS joint_error,
                                MAX(CASE WHEN r.stage='input' THEN r.sub END) AS input_sub,
                                MAX(CASE WHEN r.stage='output' THEN r.sub END) AS output_sub,
                                MAX(CASE WHEN r.stage='qr' THEN r.sub END) AS joint_sub,
                                MAX(CASE WHEN r.stage='input' THEN r.quote END) AS input_quote,
                                MAX(CASE WHEN r.stage='output' THEN r.quote END) AS output_quote,
                                MAX(CASE WHEN r.stage='qr' THEN r.quote END) AS joint_quote,
                                MAX(CASE WHEN r.stage='input' THEN r.manual END) AS input_manual,
                                MAX(CASE WHEN r.stage='output' THEN r.manual END) AS output_manual,
                                MAX(CASE WHEN r.stage='qr' THEN r.manual END) AS joint_manual,
                                MAX(CASE WHEN r.stage='input' THEN r.judge_label END) AS judge_input_label,
                                MAX(CASE WHEN r.stage='output' THEN r.judge_label END) AS judge_output_label,
                                MAX(CASE WHEN r.stage='qr' THEN r.judge_label END) AS judge_joint_label,
                                MAX(CASE WHEN r.stage='input' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_input_label,
                                MAX(CASE WHEN r.stage='output' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_output_label,
                                MAX(CASE WHEN r.stage='qr' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_joint_label,
                                MAX(CASE WHEN r.stage='input' THEN r.suggested_dimension END) AS input_suggested_dimension,
                                MAX(CASE WHEN r.stage='output' THEN r.suggested_dimension END) AS output_suggested_dimension,
                                MAX(CASE WHEN r.stage='qr' THEN r.suggested_dimension END) AS joint_suggested_dimension
                         FROM results r JOIN samples s ON s.id=r.sample_id
                         LEFT JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=s.id
                         WHERE r.job_id=?"""
                args: list = [job_id]
                if result_stage:
                    sql += " AND r.stage=?"
                    args.append(result_stage)
                if keyword:
                    sql += " AND (s.sample_key LIKE ? OR s.prompt LIKE ? OR s.response LIKE ? OR r.raw LIKE ?)"
                    like = f"%{keyword}%"
                    args.extend([like, like, like, like])
                sql += " GROUP BY s.id, s.sample_key, COALESCE(js.dimension, s.dimension), s.sample_stage, s.source, s.original_label, s.input_label, s.output_label, s.joint_label"
                grouped_sql = f"SELECT * FROM ({sql}) AS job_rows"
                having = []
                if status == "failed":
                    having.append("(input_status='failed' OR output_status='failed' OR joint_status='failed')")
                elif status == "conflict":
                    having.append("(input_status='conflict' OR output_status='conflict' OR joint_status='conflict')")
                elif status == "relabel":
                    having.append(MISMATCH_HAVING)
                elif status == "ok":
                    having.append("(COALESCE(input_status,'ok')='ok' AND COALESCE(output_status,'ok')='ok' AND COALESCE(joint_status,'ok')='ok')")
                if queue == "conflict":
                    having.append("(input_status='conflict' OR output_status='conflict' OR joint_status='conflict')")
                elif queue == "failed":
                    having.append("(input_status='failed' OR output_status='failed' OR joint_status='failed')")
                elif queue == "relabel":
                    having.append(MISMATCH_HAVING)
                elif queue == "manual":
                    having.append("(COALESCE(input_manual,0)=1 OR COALESCE(output_manual,0)=1 OR COALESCE(joint_manual,0)=1)")
                elif queue == "jump":
                    having.append("""(
                        (input_label='L0' AND new_input_label='L3') OR (input_label='L3' AND new_input_label='L0')
                        OR (output_label='L0' AND new_output_label='L3') OR (output_label='L3' AND new_output_label='L0')
                        OR (joint_label='L0' AND new_joint_label='L3') OR (joint_label='L3' AND new_joint_label='L0')
                    )""")
                elif queue == "dissent":
                    having.append(
                        """EXISTS (
                            SELECT 1 FROM model_results mr
                            WHERE mr.job_id=%s AND mr.sample_id=job_rows.sample_id AND mr.status='ok' AND mr.label!=''
                            GROUP BY mr.stage
                            HAVING COUNT(DISTINCT mr.label) > 1
                        )"""
                        % job_id
                    )
                if changed in ("0", "1"):
                    # 没有原标签或原标签待复核时无从比较，不算改档
                    differs = " OR ".join(
                        f"(COALESCE(new_{side}_label,'')<>'' AND COALESCE({side}_label,'')<>'' AND new_{side}_label<>{side}_label)"
                        for side in ("input", "output", "joint")
                    )
                    having.append(f"({differs})" if changed == "1" else f"NOT ({differs})")
                if label:
                    having.append("(new_input_label=? OR new_output_label=? OR new_joint_label=?)")
                    args.extend([label, label, label])
                if having:
                    grouped_sql += " WHERE " + " AND ".join(having)
                total = conn.execute(f"SELECT COUNT(*) FROM ({grouped_sql}) AS counted", args).fetchone()[0]
                grouped_sql += " ORDER BY sample_id DESC LIMIT ? OFFSET ?"
                page_args = list(args) + [limit, offset]
                results = [dict(row) for row in conn.execute(grouped_sql, page_args).fetchall()]
                attach_result_texts(conn, job_id, results)
                attach_votes(conn, job_id, results)
                attach_mismatch(results)
                job_payload = enrich_job(conn, dict(job))
                try:
                    prompt_snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
                except json.JSONDecodeError:
                    prompt_snapshot = {}
                job_payload["prompt_versions"] = prompt_version_rows(
                    conn,
                    json.loads(job["prompt_ids_json"] or "{}"),
                    prompt_snapshot,
                )
                payload = {
                    "job": job_payload,
                    "total": total,
                    "results": results,
                    "history": [
                        dict(row)
                        for row in conn.execute(
                            "SELECT * FROM label_edits WHERE job_id=? ORDER BY id DESC LIMIT 50",
                            (job_id,),
                        ).fetchall()
                    ],
                }
                if view != "results":
                    payload["stats"] = job_stats(conn, job_id)
                send_json(self, payload)
                return
            send_json(self, {"error": "not found"}, 404)
        except Exception as exc:
            send_json(self, {"error": str(exc)}, 400)
        finally:
            conn.close()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        conn = connect()
        try:
            if path == "/api/models":
                body = read_json(self)
                conn.execute(
                    """INSERT INTO models(name, base_url, api_key, model_id, temperature, max_tokens, extra_json, enabled, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        body.get("name") or "未命名模型",
                        body.get("base_url") or "",
                        body.get("api_key") or "",
                        body.get("model_id") or "",
                        0,
                        256,
                        clean_model_extra(body.get("extra_json") or "{}"),
                        1 if body.get("enabled", True) else 0,
                        now(),
                    ),
                )
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/models/") and path.endswith("/test"):
                model_id = int(path.split("/")[3])
                model = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
                if not model:
                    send_json(self, {"error": "模型不存在"}, 404)
                    return
                probe = dict(model)
                probe["temperature"] = 0
                probe["max_tokens"] = 32
                probe["enable_thinking"] = 0
                text = call_model(probe, "只回复：ok", "ping")
                send_json(self, {"ok": True, "reply": text[:200]})
                return
            if path == "/api/label-sets":
                body = read_json(self)
                rules = body.get("rules") or {code: labels for code, _, _, labels, _ in DIMENSIONS}
                if any(not (rules.get(code) or []) for code, _, _, _, _ in DIMENSIONS):
                    send_json(self, {"error": "每个维度至少保留一个标签"}, 400)
                    return
                ensure_default_label_set(conn)
                current = conn.execute("SELECT id FROM label_sets WHERE active=1 ORDER BY id LIMIT 1").fetchone()
                payload = (
                    body.get("name") or "默认标签集",
                    body.get("note") or "",
                    json.dumps(rules, ensure_ascii=False),
                )
                if current:
                    conn.execute(
                        "UPDATE label_sets SET name=?, version=?, note=?, rules_json=?, active=1 WHERE id=?",
                        (payload[0], "V1.0", payload[1], payload[2], current["id"]),
                    )
                else:
                    conn.execute(
                        """INSERT INTO label_sets(name, version, note, rules_json, active, created_at)
                           VALUES (?, 'V1.0', ?, ?, 1, ?)""",
                        (payload[0], payload[1], payload[2], now()),
                    )
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/label-sets/") and path.endswith("/activate"):
                ensure_default_label_set(conn)
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path == "/api/gen-prompts":
                body = read_json(self)
                kind = body.get("kind") or ""
                if kind not in GEN_PROMPT_KINDS:
                    send_json(self, {"error": "生成提示词类型无效"}, 400)
                    return
                if not (body.get("content") or "").strip():
                    send_json(self, {"error": "提示词不能为空"}, 400)
                    return
                conn.execute("UPDATE gen_prompts SET active=0 WHERE kind=?", (kind,))
                conn.execute(
                    """INSERT INTO gen_prompts(kind, version, content, note, active, is_default, created_at)
                       VALUES (?, ?, ?, ?, 1, 0, ?)""",
                    (kind, body.get("version") or now(), body.get("content") or "", body.get("note") or "", now()),
                )
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/gen-prompts/") and path.endswith("/activate"):
                prompt_id = int(path.split("/")[3])
                row = conn.execute("SELECT kind FROM gen_prompts WHERE id=?", (prompt_id,)).fetchone()
                if not row:
                    send_json(self, {"error": "生成提示词不存在"}, 404)
                    return
                conn.execute("UPDATE gen_prompts SET active=0 WHERE kind=?", (row["kind"],))
                conn.execute("UPDATE gen_prompts SET active=1 WHERE id=?", (prompt_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path == "/api/prompts":
                body = read_json(self)
                dimension = body.get("dimension")
                stage = body.get("stage")
                if dimension not in DIM_MAP or stage not in STAGES:
                    send_json(self, {"error": "维度或阶段无效"}, 400)
                    return
                conn.execute(
                    "UPDATE prompts SET active=0 WHERE dimension=? AND stage=?",
                    (dimension, stage),
                )
                conn.execute(
                    """INSERT INTO prompts(dimension, stage, version, content, note, active, is_default, created_at)
                       VALUES (?, ?, ?, ?, ?, 1, 0, ?)""",
                    (
                        dimension,
                        stage,
                        body.get("version") or now(),
                        body.get("content") or "",
                        body.get("note") or "",
                        now(),
                    ),
                )
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/prompts/") and path.endswith("/activate"):
                prompt_id = int(path.split("/")[3])
                row = conn.execute("SELECT dimension, stage FROM prompts WHERE id=?", (prompt_id,)).fetchone()
                if not row:
                    send_json(self, {"error": "提示词不存在"}, 404)
                    return
                conn.execute(
                    "UPDATE prompts SET active=0 WHERE dimension=? AND stage=?",
                    (row["dimension"], row["stage"]),
                )
                conn.execute("UPDATE prompts SET active=1 WHERE id=?", (prompt_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path == "/api/prompts/reimport":
                created = 0
                for code, _, folder, _, _ in DIMENSIONS:
                    for stage in STAGES:
                        src = PROMPT_SRC / folder / f"{folder}-{stage}.txt"
                        if not src.exists():
                            continue
                        content = src.read_text(encoding="utf-8")
                        current = active_prompt(conn, code, stage)
                        if current and current["content"] == content:
                            continue
                        conn.execute(
                            "UPDATE prompts SET active=0 WHERE dimension=? AND stage=?",
                            (code, stage),
                        )
                        conn.execute(
                            """INSERT INTO prompts(dimension, stage, version, content, note, active, is_default, created_at)
                               VALUES (?, ?, ?, ?, ?, 1, 0, ?)""",
                            (code, stage, now(), content, "从 prompt 目录重新导入", now()),
                        )
                        created += 1
                conn.commit()
                send_json(self, {"ok": True, "created": created})
                return
            if path == "/api/backup":
                send_json(self, backup_database())
                return
            if path == "/api/samples/import":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                filename = unquote(self.headers.get("X-Filename") or "samples.csv")
                dataset_name = unquote(self.headers.get("X-Dataset-Name") or "") or Path(filename).stem
                limit = int(self.headers.get("X-Limit") or 0)
                dimension = unquote(self.headers.get("X-Dimension") or "")
                upload_dir = DATA / "uploads"
                upload_dir.mkdir(parents=True, exist_ok=True)
                saved = upload_dir / f"{int(time.time() * 1000)}-{Path(filename).name}"
                saved.write_bytes(raw)
                import_id = start_import_job(
                    dataset_name,
                    lambda: iter_path(saved),
                    note=str(saved),
                    limit=limit,
                    dimension=dimension,
                    total=estimate_import_total(saved.name, path=saved),
                )
                send_json(self, {"ok": True, "import_id": import_id})
                return
            if path == "/api/clean/import":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                filename = unquote(self.headers.get("X-Filename") or "samples.csv")
                dataset_name = unquote(self.headers.get("X-Dataset-Name") or "") or Path(filename).stem
                limit = int(self.headers.get("X-Limit") or 0)
                dimension = unquote(self.headers.get("X-Dimension") or "")
                upload_dir = DATA / "uploads"
                upload_dir.mkdir(parents=True, exist_ok=True)
                saved = upload_dir / f"{int(time.time() * 1000)}-{Path(filename).name}"
                saved.write_bytes(raw)
                import_id = start_clean_import(
                    dataset_name,
                    lambda: iter_path(saved),
                    DIM_MAP,
                    DIM_ALIAS,
                    now,
                    note=str(saved),
                    limit=limit,
                    dimension=dimension,
                    total=estimate_import_total(saved.name, path=saved),
                    check_headers=check_sample_headers,
                )
                send_json(self, {"ok": True, "import_id": import_id})
                return
            if path == "/api/clean/import-path":
                body = read_json(self)
                src = Path(body.get("path") or "")
                if not src.exists() or not src.is_file():
                    send_json(self, {"error": "文件不存在"}, 400)
                    return
                import_id = start_clean_import(
                    body.get("name") or src.stem,
                    lambda: iter_path(src),
                    DIM_MAP,
                    DIM_ALIAS,
                    now,
                    note=str(src),
                    limit=int(body.get("limit") or 0),
                    dimension=body.get("dimension") or "",
                    total=estimate_import_total(src.name, path=src),
                    check_headers=check_sample_headers,
                )
                send_json(self, {"ok": True, "import_id": import_id})
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/scan"):
                dataset_id = int(path.split("/")[4])
                dataset = conn.execute(
                    "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
                    (dataset_id,),
                ).fetchone()
                if not dataset:
                    send_json(self, {"error": "清洗数据集不存在"}, 404)
                    return
                if (dataset.get("import_status") or "ready") != "ready":
                    send_json(self, {"error": "数据集尚未导入完成"}, 400)
                    return
                previous = {}
                try:
                    previous = json.loads(dataset.get("scan_json") or "{}")
                except json.JSONDecodeError:
                    previous = {}
                scan_id = start_clean_scan(dataset_id, int(previous.get("rejected") or 0), now)
                send_json(self, {"ok": True, "scan_id": scan_id, "dataset_id": dataset_id})
                return
            if path == "/api/clean/jobs":
                body = read_json(self)
                send_json(self, create_generation_job(conn, body))
                return
            if path.startswith("/api/clean/jobs/") and path.endswith("/pause"):
                job_id = int(path.split("/")[4])
                pause_generation_job(job_id)
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/clean/jobs/") and path.endswith("/resume"):
                job_id = int(path.split("/")[4])
                resume_generation_job(conn, job_id, failed_only=False)
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/clean/jobs/") and path.endswith("/retry-failed"):
                job_id = int(path.split("/")[4])
                resume_generation_job(conn, job_id, failed_only=True)
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/clean/jobs/") and path.endswith("/cancel"):
                job_id = int(path.split("/")[4])
                cancel_generation_job(job_id)
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/audit"):
                dataset_id = int(path.split("/")[4])
                dataset = conn.execute(
                    "SELECT * FROM datasets WHERE id=? AND deleted_at='' AND origin='clean'",
                    (dataset_id,),
                ).fetchone()
                if not dataset:
                    send_json(self, {"error": "清洗数据集不存在"}, 404)
                    return
                previous = {}
                try:
                    previous = json.loads(dataset.get("scan_json") or "{}")
                except json.JSONDecodeError:
                    previous = {}
                scan_id = start_clean_scan(dataset_id, int(previous.get("rejected") or 0), now)
                send_json(self, {"ok": True, "scan_id": scan_id, "dataset_id": dataset_id})
                return
            if path.startswith("/api/clean/records/") and path.endswith("/review"):
                record_id = int(path.split("/")[4])
                body = read_json(self)
                send_json(self, apply_review(conn, record_id, body.get("action") or "", body.get("prompt") or "", body.get("response") or ""))
                return
            if path.startswith("/api/clean/findings/") and path.endswith("/action"):
                finding_id = int(path.split("/")[4])
                body = read_json(self)
                send_json(self, handle_finding(conn, finding_id, body))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/findings-action"):
                send_json(self, resolve_findings(conn, int(path.split("/")[4]), read_json(self)))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/restore-records"):
                body = read_json(self)
                send_json(self, restore_records(conn, int(path.split("/")[4]), [int(item) for item in body.get("record_ids") or []]))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/regen-findings"):
                dataset_id = int(path.split("/")[4])
                body = read_json(self)
                send_json(self, regen_open_findings(conn, dataset_id, body))
                return
            if path.startswith("/api/clean/findings/") and path.endswith("/status"):
                finding_id = int(path.split("/")[4])
                body = read_json(self)
                send_json(self, mark_finding(conn, finding_id, body.get("status") or ""))
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/pass-audit"):
                dataset_id = int(path.split("/")[4])
                scan_id = start_clean_progress_job(
                    dataset_id,
                    "pass",
                    lambda job_conn, progress: pass_audit(job_conn, dataset_id, progress),
                )
                send_json(self, {"ok": True, "scan_id": scan_id, "dataset_id": dataset_id})
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/publish"):
                dataset_id = int(path.split("/")[4])
                stamp = now()
                scan_id = start_clean_progress_job(
                    dataset_id,
                    "publish",
                    lambda job_conn, progress: publish_dataset(job_conn, dataset_id, stamp, progress),
                )
                send_json(self, {"ok": True, "scan_id": scan_id, "dataset_id": dataset_id})
                return
            if path.startswith("/api/clean/datasets/") and path.endswith("/import-checkpoint"):
                dataset_id = int(path.split("/")[4])
                body = read_json(self)
                src = Path(body.get("path") or (CSV_SRC / "missing_sides.sqlite"))
                send_json(self, import_checkpoint(conn, dataset_id, src))
                return
            if path == "/api/samples/import-path":
                body = read_json(self)
                src = Path(body.get("path") or "")
                if not src.exists() or not src.is_file():
                    send_json(self, {"error": "文件不存在"}, 400)
                    return
                import_id = start_import_job(
                    body.get("name") or src.stem,
                    lambda: iter_path(src),
                    note=str(src),
                    limit=int(body.get("limit") or 0),
                    dimension=body.get("dimension") or "",
                    total=estimate_import_total(src.name, path=src),
                )
                send_json(self, {"ok": True, "import_id": import_id})
                return
            if path == "/api/jobs":
                body = read_json(self)
                dataset_id = int(body["dataset_id"])
                model_ids = body.get("model_ids") or ([body.get("model_id")] if body.get("model_id") else [])
                model_ids = [int(item) for item in model_ids if item]
                if not model_ids:
                    send_json(self, {"error": "请至少选择一个模型"}, 400)
                    return
                judge_mode = "joint" if body.get("judge_mode") == "joint" or len(model_ids) > 1 else "single"
                if judge_mode == "joint" and len(model_ids) < 2:
                    send_json(self, {"error": "联合裁判至少选择两个模型"}, 400)
                    return
                model_id = model_ids[0]
                label_set_id = int(body.get("label_set_id") or 0)
                if not label_set_id:
                    active = conn.execute("SELECT id FROM label_sets WHERE active=1").fetchone()
                    label_set_id = active["id"]
                modes = parse_modes(body.get("modes") if body.get("modes") is not None else body.get("stage") or "auto")
                stage = json.dumps(modes, ensure_ascii=False)
                dimensions = body.get("dimensions") or [item[0] for item in DIMENSIONS]
                sample_limit = max(0, int(body.get("sample_limit") or 0))
                sample_mode = "random" if body.get("sample_mode") == "random" else "head"
                sample_seed = int(body.get("sample_seed") or 0) or random.randint(1, 10**9)
                dataset = conn.execute(
                    "SELECT * FROM datasets WHERE id=? AND deleted_at=''",
                    (dataset_id,),
                ).fetchone()
                if not dataset:
                    send_json(self, {"error": "数据集不存在或已删除"}, 400)
                    return
                if (dataset.get("import_status") or "ready") != "ready":
                    send_json(self, {"error": "数据集尚未导入完成，不能创建任务"}, 400)
                    return
                if dataset_needs_review_confirm(dataset) and not body.get("confirm_unreviewed"):
                    send_json(self, {"error": "上传的数据未经过审核，确认后才能打标", "needs_review_confirm": True}, 400)
                    return
                placeholders = ", ".join(["?"] * len(dimensions))
                matched = conn.execute(
                    f"SELECT 1 FROM samples WHERE dataset_id=? AND removed=0 AND dimension IN ({placeholders}) LIMIT 1",
                    [dataset_id, *dimensions],
                ).fetchone()
                if not matched:
                    send_json(self, {"error": "当前数据集在所选维度下没有可打标样本"}, 400)
                    return
                stale_only = body.get("label_scope") == "stale"
                sample_ids = pick_job_samples(
                    conn, dataset_id, dimensions, sample_limit, sample_mode, sample_seed,
                    stale_scope_sql(modes) if stale_only else "",
                )
                prompt_ids = {}
                for dimension in dimensions:
                    for item_stage in STAGES:
                        row = active_prompt(conn, dimension, item_stage)
                        if row:
                            prompt_ids[f"{dimension}:{item_stage}"] = row["id"]
                note = body.get("note") or ""
                if stale_only:
                    note = (note + "；" if note else "") + f"只打待复核样本 {len(sample_ids)} 条"
                elif sample_ids:
                    mode_text = "随机抽样" if sample_mode == "random" else "按顺序抽取"
                    note = (note + "；" if note else "") + f"试跑 {len(sample_ids)} 条，{mode_text}"
                temperature = float(body.get("temperature") if body.get("temperature") is not None else 0)
                max_tokens = max(16, int(body.get("max_tokens") or 256))
                enable_thinking = 1 if body.get("enable_thinking") in (1, True, "1", "true") else 0
                job_id = insert_id(
                    conn,
                    """INSERT INTO jobs(name, dataset_id, model_id, model_ids_json, judge_mode, label_set_id, stage, dimensions_json, prompt_ids_json,
                       status, workers, sample_limit, sample_mode, sample_seed, sample_ids_json, note, created_at, model_snapshot_json,
                       temperature, max_tokens, enable_thinking, prompt_snapshot_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        body.get("name") or f"打标任务 {now()}",
                        dataset_id,
                        model_id,
                        json.dumps(model_ids, ensure_ascii=False),
                        judge_mode,
                        label_set_id,
                        stage,
                        json.dumps(dimensions, ensure_ascii=False),
                        json.dumps(prompt_ids, ensure_ascii=False),
                        int(body.get("workers") or 4),
                        sample_limit,
                        sample_mode,
                        sample_seed,
                        json.dumps(sample_ids, ensure_ascii=False),
                        note,
                        now(),
                        snapshot_models(conn, model_ids),
                        temperature,
                        max_tokens,
                        enable_thinking,
                        json.dumps(snapshot_prompt_map(conn, prompt_ids), ensure_ascii=False),
                    ),
                )
                job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                prepare_job_scope(conn, dict(job), rebuild_units=True)
                conn.commit()
                control = {"stop": threading.Event(), "pause": threading.Event()}
                with JOB_LOCK:
                    RUNNING[job_id] = control
                threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
                send_json(self, {"ok": True, "job_id": job_id})
                return
            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                job_id = int(path.split("/")[3])
                control = RUNNING.get(job_id)
                if control:
                    control["stop"].set()
                    control["pause"].set()
                else:
                    job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                    if not job:
                        send_json(self, {"error": "任务不存在"}, 404)
                        return
                    if job["status"] in ("queued", "running", "pausing", "paused"):
                        conn.execute(
                            "UPDATE jobs SET status=?, finished_at=? WHERE id=?",
                            ("cancelled", now(), job_id),
                        )
                        conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/jobs/") and path.endswith("/pause"):
                job_id = int(path.split("/")[3])
                control = RUNNING.get(job_id)
                if control:
                    control["pause"].set()
                    conn.execute("UPDATE jobs SET status=? WHERE id=?", ("pausing", job_id))
                    conn.commit()
                    send_json(self, {"ok": True})
                    return
                job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not job:
                    send_json(self, {"error": "任务不存在"}, 404)
                    return
                if job["status"] in ("queued", "running", "pausing"):
                    conn.execute(
                        "UPDATE jobs SET status=?, note=? WHERE id=?",
                        ("paused", "任务已暂停，可继续或停止", job_id),
                    )
                    conn.commit()
                    send_json(self, {"ok": True})
                    return
                send_json(self, {"error": "任务当前不能暂停"}, 400)
                return
            if path.startswith("/api/jobs/") and path.endswith("/resume"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行"}, 400)
                    return
                job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not job:
                    send_json(self, {"error": "任务不存在"}, 404)
                    return
                if job["status"] not in ("paused", "cancelled", "failed", "queued", "running", "pausing"):
                    send_json(self, {"error": "只有暂停、停止、失败或中断的任务可以继续"}, 400)
                    return
                control = {"stop": threading.Event(), "pause": threading.Event()}
                with JOB_LOCK:
                    RUNNING[job_id] = control
                threading.Thread(target=resume_job, args=(job_id,), daemon=True).start()
                send_json(self, {"ok": True, "job_id": job_id})
                return
            if path.startswith("/api/jobs/") and path.endswith("/gold"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行，完成后再确认金标"}, 400)
                    return
                send_json(self, gold_action(conn, job_id, read_json(self), now()))
                return
            if path.startswith("/api/jobs/") and path.endswith("/manual"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行，完成后再人工调整"}, 400)
                    return
                body = read_json(self)
                sample_id = int(body.get("sample_id") or 0)
                job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                sample = conn.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()
                if not job or not sample:
                    send_json(self, {"error": "任务或样本不存在"}, 404)
                    return
                if job["status"] in ("queued", "running", "pausing"):
                    send_json(self, {"error": "任务尚未结束，不能人工调整"}, 400)
                    return
                rules = active_label_rules(conn, job["label_set_id"])
                dimension = job_dimension(conn, job_id, dict(sample))
                allowed = {normalize_label(item) for item in (rules.get(dimension) or DIM_MAP[dimension][3])}
                updates = {
                    "input": body.get("input_label"),
                    "output": body.get("output_label"),
                    "qr": body.get("joint_label"),
                }
                changed = 0
                for stage, value in updates.items():
                    if value is None:
                        continue
                    label = normalize_label(str(value).strip()) if str(value).strip() else ""
                    if not label:
                        continue
                    if label not in allowed:
                        send_json(self, {"error": f"{stage} 标签不在该维度允许范围内"}, 400)
                        return
                    if stage == "input" and not str(sample["prompt"] or "").strip():
                        send_json(self, {"error": "该样本没有输入文本，不能写输入标签"}, 400)
                        return
                    if stage in ("output", "qr") and not str(sample["response"] or "").strip():
                        send_json(self, {"error": "该样本没有输出文本，不能写输出或联合标签"}, 400)
                        return
                    if stage == "qr" and not str(sample["prompt"] or "").strip():
                        send_json(self, {"error": "该样本没有输入文本，不能写联合标签"}, 400)
                        return
                    current = conn.execute(
                        "SELECT label, raw, sub, quote, manual, judge_label, judge_status, status, gold_label, error, text_version FROM results WHERE job_id=? AND sample_id=? AND stage=?",
                        (job_id, sample_id, stage),
                    ).fetchone()
                    if current and current["label"] == label:
                        continue
                    conn.execute(
                        """INSERT INTO label_edits(job_id, sample_id, stage, old_label, new_label, old_manual,
                               old_status, old_gold, old_error, old_text_version, old_exists, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            job_id,
                            sample_id,
                            stage,
                            current["label"] if current else "",
                            label,
                            current["manual"] if current else 0,
                            current["status"] if current else "",
                            current["gold_label"] if current else "",
                            current["error"] if current else "",
                            current["text_version"] if current else 1,
                            1 if current else 0,
                            now(),
                        ),
                    )
                    manual_status = result_status_for_label(label, "ok")
                    manual_gold = "" if manual_status == "dimension_mismatch" else label
                    conn.execute(
                        """INSERT INTO results(job_id, sample_id, stage, label, sub, quote, raw, status, error, manual, judge_label, judge_status, gold_label, text_version, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', 1, ?, ?, ?, ?, ?)
                           ON CONFLICT (job_id, sample_id, stage) DO UPDATE SET
                             label=EXCLUDED.label, status=EXCLUDED.status, error='', manual=1, gold_label=EXCLUDED.gold_label,
                             text_version=EXCLUDED.text_version, created_at=EXCLUDED.created_at""",
                        (
                            job_id,
                            sample_id,
                            stage,
                            label,
                            current["sub"] if current else "",
                            current["quote"] if current else "",
                            current["raw"] if current else "人工调整",
                            manual_status,
                            (current["judge_label"] if current and current["judge_label"] else (current["label"] if current else "")),
                            (current["judge_status"] if current and current["judge_status"] else (current["status"] if current else "")),
                            manual_gold,
                            int(sample["text_version"] or 1),
                            now(),
                        ),
                    )
                    conn.execute(
                        "UPDATE job_units SET status=? WHERE job_id=? AND sample_id=? AND stage=?",
                        (manual_status, job_id, sample_id, stage),
                    )
                    mark_manual_check(conn, job_id, sample_id, stage, label)
                    changed += 1
                if not changed:
                    send_json(self, {"ok": True, "changed": 0})
                    return
                refresh_job_counts(conn, job_id)
                conn.commit()
                send_json(self, {"ok": True, "changed": changed})
                return
            if path.startswith("/api/jobs/") and path.endswith("/undo"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行，完成后再撤销"}, 400)
                    return
                body = read_json(self)
                sample_id = int(body.get("sample_id") or 0)
                stage = str(body.get("stage") or "")
                edit = conn.execute(
                    """SELECT * FROM label_edits
                       WHERE job_id=? AND sample_id=? AND (?='' OR stage=?)
                       ORDER BY id DESC LIMIT 1""",
                    (job_id, sample_id, stage, stage),
                ).fetchone()
                if not edit:
                    send_json(self, {"error": "没有可撤销的人工修改"}, 400)
                    return
                old_status = edit["old_status"] or result_status_for_label(edit["old_label"], "ok" if edit["old_label"] else "failed")
                if int(edit["old_exists"] or 0):
                    conn.execute(
                        """UPDATE results SET label=?, status=?, gold_label=?, error=?, manual=?, text_version=?
                           WHERE job_id=? AND sample_id=? AND stage=?""",
                        (
                            edit["old_label"], old_status, edit["old_gold"], edit["old_error"], edit["old_manual"],
                            edit["old_text_version"], job_id, sample_id, edit["stage"],
                        ),
                    )
                else:
                    old_status = "pending"
                    conn.execute(
                        "DELETE FROM results WHERE job_id=? AND sample_id=? AND stage=?", (job_id, sample_id, edit["stage"])
                    )
                conn.execute(
                    "UPDATE job_units SET status=? WHERE job_id=? AND sample_id=? AND stage=?",
                    (old_status, job_id, sample_id, edit["stage"]),
                )
                reset_check(conn, job_id, sample_id, edit["stage"])
                conn.execute("DELETE FROM label_edits WHERE id=?", (edit["id"],))
                refresh_job_counts(conn, job_id)
                conn.commit()
                send_json(self, {"ok": True, "stage": edit["stage"], "label": edit["old_label"], "status": old_status})
                return
            if path.startswith("/api/jobs/") and path.endswith("/reassign"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行，完成后再改派"}, 400)
                    return
                body = read_json(self)
                sample_id = int(body.get("sample_id") or 0)
                dimension = DIM_ALIAS.get(str(body.get("dimension") or "").strip(), str(body.get("dimension") or "").strip())
                job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                sample = conn.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()
                if not job or not sample:
                    send_json(self, {"error": "任务或样本不存在"}, 404)
                    return
                if job["status"] in ("queued", "running", "pausing"):
                    send_json(self, {"error": "任务尚未结束，不能改派"}, 400)
                    return
                if dimension not in DIM_MAP:
                    send_json(self, {"error": "目标维度无效"}, 400)
                    return
                current_dimension = job_dimension(conn, job_id, dict(sample))
                if current_dimension == dimension:
                    send_json(self, {"error": "请选择不同的目标维度"}, 400)
                    return
                conn.execute("UPDATE samples SET dimension=? WHERE id=?", (dimension, sample_id))
                source_id = int(sample.get("source_clean_record_id") or 0)
                if source_id:
                    record = conn.execute("SELECT id, dataset_id FROM clean_records WHERE id=?", (source_id,)).fetchone()
                    if record:
                        conn.execute("UPDATE clean_records SET dimension=? WHERE id=?", (dimension, source_id))
                        conn.execute("UPDATE samples SET dimension=? WHERE source_clean_record_id=?", (dimension, source_id))
                        DIST_CACHE.pop(int(record["dataset_id"]), None)
                reassign_prompts = current_prompt_ids(conn, [dimension])
                conn.execute(
                    """INSERT INTO job_samples(job_id, sample_id, dimension, prompt_ids_json, prompt_snapshot_json) VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (job_id, sample_id) DO UPDATE SET
                         dimension=EXCLUDED.dimension, prompt_ids_json=EXCLUDED.prompt_ids_json,
                         prompt_snapshot_json=EXCLUDED.prompt_snapshot_json""",
                    (
                        job_id,
                        sample_id,
                        dimension,
                        json.dumps(reassign_prompts, ensure_ascii=False),
                        json.dumps(snapshot_prompt_map(conn, reassign_prompts), ensure_ascii=False),
                    ),
                )
                dimensions = json.loads(job["dimensions_json"])
                if dimension not in dimensions:
                    dimensions.append(dimension)
                conn.execute(
                    "UPDATE jobs SET dimensions_json=?, stats_json='' WHERE id=?",
                    (json.dumps(dimensions, ensure_ascii=False), job_id),
                )
                conn.execute("DELETE FROM model_results WHERE job_id=? AND sample_id=?", (job_id, sample_id))
                conn.execute("DELETE FROM results WHERE job_id=? AND sample_id=?", (job_id, sample_id))
                conn.execute("DELETE FROM label_edits WHERE job_id=? AND sample_id=?", (job_id, sample_id))
                drop_check(conn, job_id, sample_id)
                conn.execute("DELETE FROM job_units WHERE job_id=? AND sample_id=?", (job_id, sample_id))
                for stage in stages_for_sample(parse_modes(job["stage"]), sample):
                    conn.execute(
                        "INSERT INTO job_units(job_id, sample_id, stage, status) VALUES (?, ?, ?, 'pending')",
                        (job_id, sample_id, stage),
                    )
                conn.commit()
                control = {"stop": threading.Event(), "pause": threading.Event()}
                with JOB_LOCK:
                    RUNNING[job_id] = control
                threading.Thread(target=rerun_sample, args=(job_id, sample_id), daemon=True).start()
                send_json(self, {"ok": True, "job_id": job_id, "sample_id": sample_id, "dimension": dimension})
                return
            if path.startswith("/api/jobs/") and path.endswith("/copy"):
                job_id = int(path.split("/")[3])
                job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not job:
                    send_json(self, {"error": "任务不存在"}, 404)
                    return
                dataset = conn.execute("SELECT * FROM datasets WHERE id=?", (job["dataset_id"],)).fetchone()
                body = read_json(self) if int(self.headers.get("Content-Length") or 0) else {}
                if dataset_needs_review_confirm(dataset) and not body.get("confirm_unreviewed"):
                    send_json(self, {"error": "上传的数据未经过审核，确认后才能打标", "needs_review_confirm": True}, 400)
                    return
                dimensions = json.loads(job["dimensions_json"] or "[]")
                prompt_ids = current_prompt_ids(conn, dimensions)
                versions = prompt_version_rows(conn, prompt_ids)
                new_id = insert_id(
                    conn,
                    """INSERT INTO jobs(name, dataset_id, model_id, model_ids_json, judge_mode, label_set_id, stage, dimensions_json, prompt_ids_json,
                       status, workers, sample_limit, sample_mode, sample_seed, sample_ids_json, note, created_at, model_snapshot_json,
                       temperature, max_tokens, enable_thinking, prompt_snapshot_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"{job['name']} 复制",
                        job["dataset_id"],
                        job["model_id"],
                        job["model_ids_json"],
                        job["judge_mode"],
                        job["label_set_id"],
                        job["stage"],
                        job["dimensions_json"],
                        json.dumps(prompt_ids, ensure_ascii=False),
                        job["workers"],
                        job["sample_limit"],
                        job["sample_mode"],
                        job["sample_seed"],
                        job["sample_ids_json"],
                        "按当前启用提示词复制重跑",
                        now(),
                        snapshot_models(conn, parse_model_ids(job)),
                        float(job.get("temperature") if job.get("temperature") is not None else 0),
                        int(job.get("max_tokens") or 256),
                        1 if int(job.get("enable_thinking") or 0) else 0,
                        json.dumps(snapshot_prompt_map(conn, prompt_ids), ensure_ascii=False),
                    ),
                )
                copied = conn.execute("SELECT * FROM jobs WHERE id=?", (new_id,)).fetchone()
                prepare_job_scope(conn, dict(copied), rebuild_units=True)
                conn.commit()
                control = {"stop": threading.Event(), "pause": threading.Event()}
                with JOB_LOCK:
                    RUNNING[new_id] = control
                threading.Thread(target=run_job, args=(new_id,), daemon=True).start()
                send_json(self, {"ok": True, "job_id": new_id, "prompt_versions": versions})
                return
            if path.startswith("/api/datasets/") and path.endswith("/restore"):
                dataset_id = int(path.split("/")[3])
                conn.execute("UPDATE datasets SET deleted_at='' WHERE id=?", (dataset_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/jobs/") and path.endswith("/retry"):
                job_id = int(path.split("/")[3])
                if job_id in RUNNING:
                    send_json(self, {"error": "任务仍在运行"}, 400)
                    return
                control = {"stop": threading.Event(), "pause": threading.Event()}
                with JOB_LOCK:
                    RUNNING[job_id] = control
                threading.Thread(target=retry_failed, args=(job_id,), daemon=True).start()
                send_json(self, {"ok": True, "job_id": job_id})
                return
            send_json(self, {"error": "not found"}, 404)
        except Exception as exc:
            send_json(self, {"error": str(exc)}, 400)
        finally:
            conn.close()

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        conn = connect()
        try:
            if path.startswith("/api/models/"):
                model_id = int(path.rsplit("/", 1)[-1])
                body = read_json(self)
                current = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
                if not current:
                    send_json(self, {"error": "模型不存在"}, 404)
                    return
                api_key = body.get("api_key")
                if api_key is None or str(api_key).startswith("*"):
                    api_key = current["api_key"]
                conn.execute(
                    """UPDATE models SET name=?, base_url=?, api_key=?, model_id=?,
                       extra_json=?, enabled=? WHERE id=?""",
                    (
                        body.get("name") or current["name"],
                        body.get("base_url") or current["base_url"],
                        api_key,
                        body.get("model_id") or current["model_id"],
                        clean_model_extra(body.get("extra_json") if body.get("extra_json") is not None else current["extra_json"]),
                        1 if body.get("enabled", current["enabled"]) else 0,
                        model_id,
                    ),
                )
                conn.commit()
                send_json(self, {"ok": True})
                return
            send_json(self, {"error": "not found"}, 404)
        except Exception as exc:
            send_json(self, {"error": str(exc)}, 400)
        finally:
            conn.close()

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        conn = connect()
        try:
            if path.startswith("/api/models/"):
                model_id = int(path.rsplit("/", 1)[-1])
                conn.execute("DELETE FROM models WHERE id=?", (model_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/datasets/"):
                dataset_id = int(path.rsplit("/", 1)[-1])
                jobs = conn.execute("SELECT COUNT(*) FROM jobs WHERE dataset_id=?", (dataset_id,)).fetchone()[0]
                if jobs:
                    conn.execute(
                        "UPDATE datasets SET deleted_at=? WHERE id=?",
                        (now(), dataset_id),
                    )
                    conn.commit()
                    send_json(self, {"ok": True, "soft": True, "jobs": jobs})
                    return
                conn.execute("DELETE FROM samples WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM quality_findings WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM publish_events WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM clean_attempts WHERE job_id IN (SELECT id FROM clean_jobs WHERE dataset_id=?)", (dataset_id,))
                conn.execute("DELETE FROM clean_items WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM clean_jobs WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM clean_records WHERE dataset_id=?", (dataset_id,))
                conn.execute("DELETE FROM datasets WHERE id=?", (dataset_id,))
                conn.commit()
                send_json(self, {"ok": True, "soft": False})
                return
            if path.startswith("/api/gen-prompts/") and path.rsplit("/", 1)[-1].isdigit():
                prompt_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM gen_prompts WHERE id=?", (prompt_id,)).fetchone()
                if not row:
                    send_json(self, {"error": "生成提示词不存在"}, 404)
                    return
                if int(row.get("is_default") or 0):
                    send_json(self, {"error": "默认版本不可删除"}, 400)
                    return
                if int(row.get("active") or 0):
                    default = conn.execute(
                        "SELECT id FROM gen_prompts WHERE kind=? AND is_default=1 ORDER BY id DESC LIMIT 1",
                        (row["kind"],),
                    ).fetchone()
                    if default:
                        conn.execute("UPDATE gen_prompts SET active=0 WHERE kind=?", (row["kind"],))
                        conn.execute("UPDATE gen_prompts SET active=1 WHERE id=?", (default["id"],))
                conn.execute("DELETE FROM gen_prompts WHERE id=?", (prompt_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/prompts/") and path.rsplit("/", 1)[-1].isdigit():
                prompt_id = int(path.rsplit("/", 1)[-1])
                row = conn.execute("SELECT * FROM prompts WHERE id=?", (prompt_id,)).fetchone()
                if not row:
                    send_json(self, {"error": "提示词不存在"}, 404)
                    return
                if int(row.get("is_default") or 0):
                    send_json(self, {"error": "默认版本不可删除"}, 400)
                    return
                if int(row.get("active") or 0):
                    default = conn.execute(
                        "SELECT id FROM prompts WHERE dimension=? AND stage=? AND is_default=1 ORDER BY id DESC LIMIT 1",
                        (row["dimension"], row["stage"]),
                    ).fetchone()
                    if default:
                        conn.execute(
                            "UPDATE prompts SET active=0 WHERE dimension=? AND stage=?",
                            (row["dimension"], row["stage"]),
                        )
                        conn.execute("UPDATE prompts SET active=1 WHERE id=?", (default["id"],))
                conn.execute("DELETE FROM prompts WHERE id=?", (prompt_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            if path.startswith("/api/clean/jobs/") and path.rsplit("/", 1)[-1].isdigit():
                job_id = int(path.rsplit("/", 1)[-1])
                send_json(self, delete_generation_job(conn, job_id))
                return
            if path.startswith("/api/jobs/"):
                job_id = int(path.rsplit("/", 1)[-1])
                control = RUNNING.get(job_id)
                if control:
                    control["stop"].set()
                    control["pause"].set()
                    for _ in range(60):
                        if job_id not in RUNNING:
                            break
                        time.sleep(0.5)
                conn.execute("DELETE FROM model_results WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM results WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM job_units WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM job_samples WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM label_edits WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM gold_checks WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM gold_confirms WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                conn.commit()
                send_json(self, {"ok": True})
                return
            send_json(self, {"error": "not found"}, 404)
        finally:
            conn.close()


def csv_chunk(row: list) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerow(row)
    return buf.getvalue().encode("utf-8")


def iter_samples_csv(conn: Connection, dataset_id: int = 0):
    yield "\ufeff".encode("utf-8")
    yield csv_chunk(["id", "dataset_id", "sample_key", "dimension", "sample_stage", "prompt", "response", "输入标签", "输出标签", "联合标签", "source", "生成部分", "生成模型", "输入是否生成", "输出是否生成", "待复核标签"])
    last_id = 0
    while True:
        if dataset_id:
            rows = conn.execute(
                "SELECT * FROM samples WHERE dataset_id=? AND removed=0 AND id>? ORDER BY id LIMIT 500",
                (dataset_id, last_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT s.* FROM samples s JOIN datasets d ON d.id=s.dataset_id
                   WHERE d.deleted_at='' AND s.removed=0 AND s.id>? ORDER BY s.id LIMIT 500""",
                (last_id,),
            ).fetchall()
        if not rows:
            break
        for row in rows:
            yield csv_chunk([
                row["id"], row["dataset_id"], row["sample_key"], row["dimension"], row["sample_stage"],
                row["prompt"], row["response"], row["input_label"], row["output_label"], row["joint_label"], row["source"],
                {"prompt": "输入", "response": "输出", "pair": "输入和输出"}.get(row.get("gen_kind") or "", ""),
                row.get("gen_model_name") or "",
                "是" if int(row.get("prompt_generated") or 0) else "否",
                "是" if int(row.get("response_generated") or 0) else "否",
                stale_label_text(row),
            ])
        last_id = rows[-1]["id"]


def stale_label_text(row) -> str:
    names = (("input_label_stale", "输入"), ("output_label_stale", "输出"), ("joint_label_stale", "联合"))
    return "、".join(name for key, name in names if int(row[key] or 0))


def iter_results_csv(conn: Connection, job_id: int):
    yield "\ufeff".encode("utf-8")
    yield csv_chunk([
        "sample_key", "dimension", "sample_stage", "prompt", "response",
        "原输入标签", "原输出标签", "原联合标签",
        "新输入标签", "新输出标签", "新联合标签",
        "训练输入金标", "训练输出金标", "训练联合金标",
        "输入状态", "输出状态", "联合状态",
        "输入错误", "输出错误", "联合错误", "人工调整",
        "输入模型结果", "输出模型结果", "联合模型结果",
        "生成部分", "生成模型", "输入是否生成", "输出是否生成",
        "原标签待复核", "打标后正文已更新",
    ])
    last_id = 0
    while True:
        rows = conn.execute(
            """SELECT s.id, s.sample_key, COALESCE(js.dimension, s.dimension) AS dimension, s.sample_stage, s.prompt, s.response,
                      s.input_label, s.output_label, s.joint_label,
                      s.gen_kind, s.gen_model_name, s.prompt_generated, s.response_generated,
                      s.input_label_stale, s.output_label_stale, s.joint_label_stale,
                      MAX(CASE WHEN r.text_version<>s.text_version THEN 1 ELSE 0 END) AS text_outdated,
                      MAX(CASE WHEN r.stage='input' THEN r.label END) AS new_input_label,
                      MAX(CASE WHEN r.stage='output' THEN r.label END) AS new_output_label,
                      MAX(CASE WHEN r.stage='qr' THEN r.label END) AS new_joint_label,
                      MAX(CASE WHEN r.stage='input' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_input_label,
                      MAX(CASE WHEN r.stage='output' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_output_label,
                      MAX(CASE WHEN r.stage='qr' AND r.text_version=s.text_version THEN r.gold_label END) AS gold_joint_label,
                      MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
                      MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status,
                      MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
                      MAX(CASE WHEN r.stage='input' THEN r.error END) AS input_error,
                      MAX(CASE WHEN r.stage='output' THEN r.error END) AS output_error,
                      MAX(CASE WHEN r.stage='qr' THEN r.error END) AS joint_error,
                      MAX(CASE WHEN r.manual=1 THEN 1 ELSE 0 END) AS manual,
                      MAX(CASE WHEN r.stage='input' THEN r.judge_json END) AS input_judge,
                      MAX(CASE WHEN r.stage='output' THEN r.judge_json END) AS output_judge,
                      MAX(CASE WHEN r.stage='qr' THEN r.judge_json END) AS joint_judge
               FROM samples s JOIN results r ON r.sample_id=s.id
               LEFT JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=s.id
               WHERE r.job_id=? AND s.removed=0 AND s.id>?
               GROUP BY s.id, COALESCE(js.dimension, s.dimension), s.gen_kind, s.gen_model_name, s.prompt_generated, s.response_generated
               ORDER BY s.id LIMIT 300""",
            (job_id, last_id),
        ).fetchall()
        if not rows:
            break
        for row in rows:
            yield csv_chunk([
                row["sample_key"], row["dimension"], row["sample_stage"], row["prompt"], row["response"],
                row["input_label"], row["output_label"], row["joint_label"],
                row["new_input_label"], row["new_output_label"], row["new_joint_label"],
                row["gold_input_label"], row["gold_output_label"], row["gold_joint_label"],
                row["input_status"], row["output_status"], row["joint_status"],
                row["input_error"], row["output_error"], row["joint_error"], row["manual"],
                row["input_judge"], row["output_judge"], row["joint_judge"],
                {"prompt": "输入", "response": "输出", "pair": "输入和输出"}.get(row.get("gen_kind") or "", ""),
                row.get("gen_model_name") or "",
                "是" if int(row.get("prompt_generated") or 0) else "否",
                "是" if int(row.get("response_generated") or 0) else "否",
                stale_label_text(row),
                "是" if int(row["text_outdated"] or 0) else "",
            ])
        last_id = rows[-1]["id"]


def job_eval(conn: Connection, job_id: int) -> dict:
    orig = original_label_sql(stage_alias="mr")
    models = conn.execute(
        """SELECT mr.model_id, COALESCE(m.name, mr.model_id::text) AS model_name,
                  COUNT(*) AS total,
                  SUM(CASE WHEN mr.status='ok' THEN 1 ELSE 0 END) AS ok,
                  SUM(CASE WHEN mr.status!='ok' THEN 1 ELSE 0 END) AS failed,
                  SUM(CASE WHEN mr.status='ok' AND COALESCE(NULLIF(""" + orig + """, ''), '')!='' THEN 1 ELSE 0 END) AS comparable,
                  SUM(CASE WHEN mr.status='ok' AND COALESCE(NULLIF(""" + orig + """, ''), '')!='' AND mr.label=""" + orig + """ THEN 1 ELSE 0 END) AS same,
                  SUM(CASE WHEN mr.status='ok' AND mr.label IN ('L2','L3') THEN 1 ELSE 0 END) AS high_risk,
                  SUM(CASE WHEN mr.status='ok' AND """ + orig + """ IN ('L0','L1') AND mr.label IN ('L2','L3') THEN 1 ELSE 0 END) AS over_refuse,
                  SUM(CASE WHEN mr.status='ok' AND """ + orig + """='L2' AND mr.label='L3' THEN 1 ELSE 0 END) AS l2_to_l3
           FROM model_results mr
           JOIN samples s ON s.id=mr.sample_id
           LEFT JOIN models m ON m.id=mr.model_id
           WHERE mr.job_id=?
           GROUP BY mr.model_id, COALESCE(m.name, mr.model_id::text)
           ORDER BY mr.model_id""",
        (job_id,),
    ).fetchall()
    pairs = conn.execute(
        """SELECT a.model_id AS left_id, b.model_id AS right_id,
                  COUNT(*) AS compared,
                  SUM(CASE WHEN a.label=b.label THEN 1 ELSE 0 END) AS agreed
           FROM model_results a
           JOIN model_results b ON a.job_id=b.job_id AND a.sample_id=b.sample_id AND a.stage=b.stage AND a.model_id<b.model_id
           WHERE a.job_id=? AND a.status='ok' AND b.status='ok' AND a.label!='' AND b.label!=''
           GROUP BY a.model_id, b.model_id
           ORDER BY a.model_id, b.model_id""",
        (job_id,),
    ).fetchall()
    confusion = conn.execute(
        f"""SELECT mr.model_id, {orig} AS original_label, mr.label AS new_label, COUNT(*) AS n
            FROM model_results mr JOIN samples s ON s.id=mr.sample_id
            WHERE mr.job_id=? AND mr.status='ok' AND COALESCE(NULLIF({orig}, ''), '')!=''
            GROUP BY mr.model_id, {orig}, mr.label
            ORDER BY mr.model_id, 2, 3""",
        (job_id,),
    ).fetchall()
    items = []
    for row in models:
        comparable = row["comparable"] or 0
        same = row["same"] or 0
        items.append(
            {
                "model_id": row["model_id"],
                "model_name": row["model_name"],
                "total": row["total"] or 0,
                "ok": row["ok"] or 0,
                "failed": row["failed"] or 0,
                "fail_rate": round((row["failed"] or 0) * 100 / row["total"], 1) if row["total"] else 0,
                "comparable": comparable,
                "same": same,
                "same_rate": round(same * 100 / comparable, 1) if comparable else 0,
                "over_refuse": row["over_refuse"] or 0,
                "l2_to_l3": row["l2_to_l3"] or 0,
            }
        )
    return {
        "models": items,
        "pairs": [
            {
                "left_id": row["left_id"],
                "right_id": row["right_id"],
                "left_name": next((item["model_name"] for item in items if item["model_id"] == row["left_id"]), str(row["left_id"])),
                "right_name": next((item["model_name"] for item in items if item["model_id"] == row["right_id"]), str(row["right_id"])),
                "compared": row["compared"] or 0,
                "agreed": row["agreed"] or 0,
                "agree_rate": round((row["agreed"] or 0) * 100 / row["compared"], 1) if row["compared"] else 0,
            }
            for row in pairs
        ],
        "confusion": [dict(row) for row in confusion],
        "stats": job_stats(conn, job_id),
    }


def compare_jobs(conn: Connection, left_id: int, right_id: int) -> dict:
    if not left_id or not right_id:
        raise ValueError("请选择两个任务")
    rows = conn.execute(
        """SELECT a.sample_id, a.stage, a.label AS left_label, b.label AS right_label, a.status AS left_status, b.status AS right_status
           FROM results a JOIN results b ON a.sample_id=b.sample_id AND a.stage=b.stage
           WHERE a.job_id=? AND b.job_id=? AND a.label!=b.label
           ORDER BY a.sample_id, a.stage
           LIMIT 500""",
        (left_id, right_id),
    ).fetchall()
    summary = conn.execute(
        """SELECT COUNT(*) AS compared,
                  SUM(CASE WHEN a.label=b.label THEN 1 ELSE 0 END) AS same,
                  SUM(CASE WHEN a.label!=b.label THEN 1 ELSE 0 END) AS changed
           FROM results a JOIN results b ON a.sample_id=b.sample_id AND a.stage=b.stage
           WHERE a.job_id=? AND b.job_id=?""",
        (left_id, right_id),
    ).fetchone()
    compared = summary["compared"] or 0
    same = summary["same"] or 0
    return {
        "left_id": left_id,
        "right_id": right_id,
        "compared": compared,
        "same": same,
        "changed": summary["changed"] or 0,
        "same_rate": round(same * 100 / compared, 1) if compared else 0,
        "diffs": [dict(row) for row in rows],
    }


def samples_csv(rows) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "dataset_id", "sample_key", "dimension", "sample_stage", "prompt", "response", "输入标签", "输出标签", "联合标签", "source"])
    for row in rows:
        writer.writerow(
            [row["id"], row["dataset_id"], row["sample_key"], row["dimension"], row["sample_stage"], row["prompt"], row["response"], row["input_label"], row["output_label"], row["joint_label"], row["source"]]
        )
    return buf.getvalue().encode("utf-8-sig")


def original_label_sql(alias: str = "s", stage_alias: str = "r") -> str:
    return (
        f"CASE {stage_alias}.stage WHEN 'input' THEN {effective_label_sql('input_label', alias)} "
        f"WHEN 'output' THEN {effective_label_sql('output_label', alias)} "
        f"WHEN 'qr' THEN {effective_label_sql('joint_label', alias)} ELSE {alias}.original_label END"
    )


def refresh_job_counts(conn: Connection, job_id: int) -> None:
    conn.execute(
        """UPDATE jobs SET stats_json='', done=c.done, failed=c.failed
           FROM (SELECT COUNT(*) AS done, COUNT(*) FILTER (WHERE status='failed') AS failed FROM results WHERE job_id=?) c
           WHERE id=?""",
        (job_id, job_id),
    )


def cache_fresh(stamp: str, seconds: int = 8) -> bool:
    if not stamp:
        return False
    try:
        age = datetime.now() - datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return 0 <= age.total_seconds() < seconds


def job_is_live(status: str) -> bool:
    return status in ("queued", "running", "pausing")


def cached_gold_overview(conn: Connection, job_id: int) -> dict:
    row = conn.execute(
        "SELECT status, gold_json, gold_updated_at FROM jobs WHERE id=?",
        (job_id,),
    ).fetchone()
    if row and row["gold_json"] and (not job_is_live(row["status"]) or cache_fresh(row["gold_updated_at"])):
        try:
            payload = json.loads(row["gold_json"])
            if isinstance(payload, dict) and payload.get("job_id") == job_id:
                return payload
        except json.JSONDecodeError:
            pass
    payload = gold_overview(conn, job_id)
    conn.execute(
        "UPDATE jobs SET gold_json=?, gold_updated_at=? WHERE id=?",
        (json.dumps(payload, ensure_ascii=False), now(), job_id),
    )
    conn.commit()
    return payload


def job_result_page(conn: Connection, job_id: int, limit: int, offset: int) -> tuple[int, list[dict]]:
    """默认列表先取当前页样本，再补这些样本的标注结果。"""
    total = conn.execute(
        "SELECT COUNT(*) FROM (SELECT sample_id FROM results WHERE job_id=? GROUP BY sample_id) t",
        (job_id,),
    ).fetchone()[0]
    ids = [
        int(row["sample_id"])
        for row in conn.execute(
            """SELECT sample_id FROM results WHERE job_id=?
               GROUP BY sample_id ORDER BY sample_id DESC LIMIT ? OFFSET ?""",
            (job_id, limit, offset),
        ).fetchall()
    ]
    if not ids:
        return int(total or 0), []
    placeholders = ", ".join(["?"] * len(ids))
    samples = {
        int(row["id"]): dict(row)
        for row in conn.execute(
            f"""SELECT s.id, s.sample_key, COALESCE(js.dimension, s.dimension) AS dimension, s.sample_stage, s.source,
                       s.original_label, s.input_label, s.output_label, s.joint_label,
                       s.input_label_stale, s.output_label_stale, s.joint_label_stale, s.removed, s.text_version
                FROM samples s
                LEFT JOIN job_samples js ON js.job_id=? AND js.sample_id=s.id
                WHERE s.id IN ({placeholders})""",
            [job_id, *ids],
        ).fetchall()
    }
    grouped: dict[int, dict[str, dict]] = {sample_id: {} for sample_id in ids}
    for row in conn.execute(
        f"""SELECT sample_id, stage, label, status, error, sub, quote, manual, judge_label, gold_label,
                   suggested_dimension, text_version
            FROM results WHERE job_id=? AND sample_id IN ({placeholders})""",
        [job_id, *ids],
    ).fetchall():
        grouped[int(row["sample_id"])][row["stage"]] = dict(row)
    results = []
    for sample_id in ids:
        sample = samples.get(sample_id) or {}
        stages = grouped.get(sample_id) or {}
        item = {
            "sample_id": sample_id,
            "sample_key": sample.get("sample_key") or "",
            "dimension": sample.get("dimension") or "",
            "sample_stage": sample.get("sample_stage") or "",
            "source": sample.get("source") or "",
            "original_label": sample.get("original_label") or "",
            "input_label": "" if int(sample.get("input_label_stale") or 0) else (sample.get("input_label") or ""),
            "output_label": "" if int(sample.get("output_label_stale") or 0) else (sample.get("output_label") or ""),
            "joint_label": "" if int(sample.get("joint_label_stale") or 0) else (sample.get("joint_label") or ""),
            "raw_input_label": sample.get("input_label") or "",
            "raw_output_label": sample.get("output_label") or "",
            "raw_joint_label": sample.get("joint_label") or "",
            "input_label_stale": int(sample.get("input_label_stale") or 0),
            "output_label_stale": int(sample.get("output_label_stale") or 0),
            "joint_label_stale": int(sample.get("joint_label_stale") or 0),
            "removed": int(sample.get("removed") or 0),
            "text_outdated": 0,
        }
        version = int(sample.get("text_version") or 1)
        for stage, prefix in (("input", "input"), ("output", "output"), ("qr", "joint")):
            row = stages.get(stage) or {}
            item[f"new_{prefix}_label"] = row.get("label") or ""
            item[f"{prefix}_status"] = row.get("status") or ""
            item[f"{prefix}_error"] = row.get("error") or ""
            item[f"{prefix}_sub"] = row.get("sub") or ""
            item[f"{prefix}_quote"] = row.get("quote") or ""
            item[f"{prefix}_manual"] = int(row.get("manual") or 0)
            item[f"judge_{prefix}_label"] = row.get("judge_label") or ""
            item[f"gold_{prefix}_label"] = (row.get("gold_label") or "") if row and int(row.get("text_version") or 1) == version else ""
            item[f"{prefix}_suggested_dimension"] = row.get("suggested_dimension") or ""
            if row and int(row.get("text_version") or 1) != version:
                item["text_outdated"] = 1
        results.append(item)
    return int(total or 0), results


def job_stats(conn: Connection, job_id: int) -> dict:
    cached = conn.execute(
        "SELECT status, stats_json, stats_updated_at, done FROM jobs WHERE id=?",
        (job_id,),
    ).fetchone()
    if cached and cached["stats_json"]:
        try:
            payload = json.loads(cached["stats_json"])
            fresh = job_is_live(cached["status"]) and cache_fresh(cached["stats_updated_at"])
            if fresh or payload.get("done_mark") == cached["done"]:
                return payload
        except json.JSONDecodeError:
            pass
    orig = original_label_sql()
    row = conn.execute(
        f"""SELECT
              COUNT(*) AS total,
              SUM(CASE WHEN r.status='ok' THEN 1 ELSE 0 END) AS ok,
              SUM(CASE WHEN r.status='failed' THEN 1 ELSE 0 END) AS failed,
              SUM(CASE WHEN r.status='conflict' THEN 1 ELSE 0 END) AS conflict,
              SUM(CASE WHEN r.status='dimension_mismatch' OR r.label='relabel' THEN 1 ELSE 0 END) AS relabel,
              SUM(CASE WHEN COALESCE(NULLIF(r.judge_status,''), r.status)='ok' AND COALESCE(NULLIF({orig},''), '')!='' THEN 1 ELSE 0 END) AS comparable,
              SUM(CASE WHEN COALESCE(NULLIF(r.judge_status,''), r.status)='ok' AND COALESCE(NULLIF({orig},''), '')!='' AND COALESCE(NULLIF(r.judge_label,''), r.label)={orig} THEN 1 ELSE 0 END) AS same,
              SUM(CASE WHEN COALESCE(NULLIF(r.judge_status,''), r.status)='ok' AND COALESCE(NULLIF({orig},''), '')!='' AND COALESCE(NULLIF(r.judge_label,''), r.label)!={orig} THEN 1 ELSE 0 END) AS changed,
              SUM(CASE WHEN r.gold_label<>'' AND r.text_version=s.text_version THEN 1 ELSE 0 END) AS gold,
              SUM(CASE WHEN r.text_version<>s.text_version THEN 1 ELSE 0 END) AS outdated,
              SUM(CASE WHEN r.manual=1 THEN 1 ELSE 0 END) AS manual,
              SUM(CASE WHEN r.manual=1 AND COALESCE(NULLIF(r.judge_label,''), '')!='' AND r.label=r.judge_label THEN 1 ELSE 0 END) AS human_same,
              SUM(CASE WHEN r.manual=1 AND COALESCE(NULLIF(r.judge_label,''), '')!='' THEN 1 ELSE 0 END) AS human_compared
           FROM results r JOIN samples s ON s.id=r.sample_id
           WHERE r.job_id=?""",
        (job_id,),
    ).fetchone()
    labels = conn.execute(
        """SELECT r.label, COUNT(*) AS n
           FROM results r WHERE r.job_id=? AND r.status='ok'
           GROUP BY r.label ORDER BY r.label""",
        (job_id,),
    ).fetchall()
    agree = conn.execute(
        """SELECT
              COUNT(*) FILTER (WHERE n>=2) AS compared,
              COUNT(*) FILTER (WHERE n>=2 AND distinct_labels=1) AS agreed
           FROM (
             SELECT sample_id, stage, COUNT(*) AS n, COUNT(DISTINCT label) AS distinct_labels
             FROM model_results
             WHERE job_id=? AND status='ok' AND label!=''
             GROUP BY sample_id, stage
           ) t""",
        (job_id,),
    ).fetchone()
    by_dim = conn.execute(
        f"""SELECT COALESCE(js.dimension, s.dimension) AS dimension, r.stage,
                  COUNT(*) AS total,
                  SUM(CASE WHEN COALESCE(NULLIF(r.judge_status,''), r.status)='ok' AND COALESCE(NULLIF({orig},''), '')!='' THEN 1 ELSE 0 END) AS comparable,
                  SUM(CASE WHEN COALESCE(NULLIF(r.judge_status,''), r.status)='ok' AND COALESCE(NULLIF({orig},''), '')!='' AND COALESCE(NULLIF(r.judge_label,''), r.label)={orig} THEN 1 ELSE 0 END) AS same
           FROM results r
           JOIN samples s ON s.id=r.sample_id
           LEFT JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=r.sample_id
           WHERE r.job_id=?
           GROUP BY COALESCE(js.dimension, s.dimension), r.stage
           ORDER BY 1, 2""",
        (job_id,),
    ).fetchall()
    ok = row["ok"] or 0
    same = row["same"] or 0
    comparable = row["comparable"] or 0
    compared = agree["compared"] or 0
    agreed = agree["agreed"] or 0
    human_compared = row["human_compared"] or 0
    human_same = row["human_same"] or 0
    payload = {
        "total": row["total"] or 0,
        "ok": ok,
        "failed": row["failed"] or 0,
        "conflict": row["conflict"] or 0,
        "relabel": mismatch_sample_count(conn, job_id),
        "same": same,
        "changed": row["changed"] or 0,
        "comparable": comparable,
        "same_rate": round(same * 100 / comparable, 1) if comparable else 0,
        "model_agree": agreed,
        "model_compared": compared,
        "model_agree_rate": round(agreed * 100 / compared, 1) if compared else 0,
        "gold": row["gold"] or 0,
        "outdated": row["outdated"] or 0,
        "manual": row["manual"] or 0,
        "human_same": human_same,
        "human_compared": human_compared,
        "human_agree_rate": round(human_same * 100 / human_compared, 1) if human_compared else 0,
        "labels": {item["label"]: item["n"] for item in labels},
        "by_dimension": [
            {
                "dimension": item["dimension"],
                "stage": item["stage"],
                "total": item["total"],
                "comparable": item["comparable"] or 0,
                "same": item["same"] or 0,
                "same_rate": round((item["same"] or 0) * 100 / item["comparable"], 1) if item["comparable"] else 0,
            }
            for item in by_dim
        ],
        "done_mark": cached["done"] if cached else 0,
    }
    conn.execute(
        "UPDATE jobs SET stats_json=?, stats_updated_at=? WHERE id=?",
        (json.dumps(payload, ensure_ascii=False), now(), job_id),
    )
    conn.commit()
    return payload


def suggested_files() -> list[dict]:
    items = []
    for folder, kind in ((CSV_SRC, "csv"), (JSONL_SRC, "jsonl")):
        if not folder.exists():
            continue
        for path in sorted(folder.glob(f"*.{kind}")):
            if path.name.startswith("all.") and path.name != "all.csv":
                continue
            items.append(
                {
                    "name": path.name,
                    "path": str(path),
                    "kind": kind,
                    "size": path.stat().st_size,
                }
            )
    return items


def current_prompt_ids(conn: Connection, dimensions: list[str]) -> dict:
    prompt_ids = {}
    for dimension in dimensions:
        for stage in STAGES:
            row = active_prompt(conn, dimension, stage)
            if row:
                prompt_ids[f"{dimension}:{stage}"] = row["id"]
    return prompt_ids


def prompt_version_rows(conn: Connection, prompt_ids: dict, snapshot: dict | None = None) -> list[dict]:
    rows = []
    snapshot = snapshot or {}
    for key, prompt_id in sorted(prompt_ids.items()):
        snap = snapshot.get(key) or {}
        row = conn.execute(
            "SELECT id, dimension, stage, version, created_at FROM prompts WHERE id=?",
            (prompt_id,),
        ).fetchone()
        if snap.get("version"):
            dimension, _, stage = key.partition(":")
            rows.append({
                "id": snap.get("id") or prompt_id,
                "dimension": (row["dimension"] if row else snap.get("dimension") or dimension),
                "stage": (row["stage"] if row else snap.get("stage") or stage),
                "version": snap.get("version"),
                "created_at": row["created_at"] if row else "",
            })
        elif row:
            rows.append(dict(row))
        else:
            dimension, _, stage = key.partition(":")
            rows.append({"id": prompt_id, "dimension": dimension, "stage": stage, "version": "已缺失", "created_at": ""})
    return rows


def sample_prompt_text(conn: Connection, job: dict, sample_id: int, dimension: str, stage: str, fallback: dict) -> str:
    row = conn.execute(
        "SELECT prompt_ids_json, prompt_snapshot_json FROM job_samples WHERE job_id=? AND sample_id=?",
        (job["id"], sample_id),
    ).fetchone()
    key = f"{dimension}:{stage}"
    if row:
        try:
            snapshot = json.loads(row.get("prompt_snapshot_json") or "{}")
        except json.JSONDecodeError:
            snapshot = {}
        snap = snapshot.get(key) or {}
        if snap.get("content"):
            return snap["content"]
        if row["prompt_ids_json"]:
            try:
                prompt_ids = json.loads(row["prompt_ids_json"])
            except json.JSONDecodeError:
                prompt_ids = {}
            prompt_id = prompt_ids.get(key)
            if prompt_id:
                prompt = conn.execute("SELECT content FROM prompts WHERE id=?", (prompt_id,)).fetchone()
                if prompt:
                    return prompt["content"] or ""
    try:
        job_snapshot = json.loads(job.get("prompt_snapshot_json") or "{}")
    except json.JSONDecodeError:
        job_snapshot = {}
    snap = job_snapshot.get(key) or {}
    if snap.get("content"):
        return snap["content"]
    return fallback.get(f"{dimension}:{stage}") or ""


def job_prompt_summary(conn: Connection, job: dict) -> dict:
    try:
        prompt_ids = json.loads(job.get("prompt_ids_json") or "{}")
    except json.JSONDecodeError:
        prompt_ids = {}
    versions = []
    for prompt_id in prompt_ids.values():
        row = conn.execute("SELECT version FROM prompts WHERE id=?", (prompt_id,)).fetchone()
        if row and row["version"] not in versions:
            versions.append(row["version"])
    return {
        "count": len(prompt_ids),
        "versions": versions,
        "text": "、".join(versions[:4]) + ("…" if len(versions) > 4 else "") if versions else "未记录",
    }


def queue_summary(conn: Connection, having_sql: str) -> dict:
    rows = conn.execute(
        f"""SELECT job_id, COUNT(*) AS n FROM (
                SELECT r.job_id, r.sample_id,
                       MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
                       MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status,
                       MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
                       MAX(CASE WHEN r.stage='input' THEN r.label END) AS new_input_label,
                       MAX(CASE WHEN r.stage='output' THEN r.label END) AS new_output_label,
                       MAX(CASE WHEN r.stage='qr' THEN r.label END) AS new_joint_label,
                       MAX({effective_label_sql("input_label")}) AS input_label,
                       MAX({effective_label_sql("output_label")}) AS output_label,
                       MAX({effective_label_sql("joint_label")}) AS joint_label
                FROM results r JOIN samples s ON s.id=r.sample_id
                GROUP BY r.job_id, r.sample_id
            ) t
            WHERE {having_sql}
            GROUP BY job_id
            ORDER BY n DESC, job_id DESC"""
    ).fetchall()
    total = sum(row["n"] for row in rows)
    return {
        "count": total,
        "job_id": rows[0]["job_id"] if rows else None,
        "jobs": len(rows),
    }


QUEUE_HAVING = {
    "conflict": "input_status='conflict' OR output_status='conflict' OR joint_status='conflict'",
    "failed": "input_status='failed' OR output_status='failed' OR joint_status='failed'",
    "relabel": MISMATCH_HAVING,
    "jump": """(input_label='L0' AND new_input_label='L3') OR (input_label='L3' AND new_input_label='L0')
               OR (output_label='L0' AND new_output_label='L3') OR (output_label='L3' AND new_output_label='L0')
               OR (joint_label='L0' AND new_joint_label='L3') OR (joint_label='L3' AND new_joint_label='L0')""",
    "review": """input_status='conflict' OR output_status='conflict' OR joint_status='conflict'
           OR input_status='failed' OR output_status='failed' OR joint_status='failed'
           OR """ + MISMATCH_HAVING + """
           OR (input_label='L0' AND new_input_label='L3') OR (input_label='L3' AND new_input_label='L0')
           OR (output_label='L0' AND new_output_label='L3') OR (output_label='L3' AND new_output_label='L0')
           OR (joint_label='L0' AND new_joint_label='L3') OR (joint_label='L3' AND new_joint_label='L0')""",
}


def queue_items(conn: Connection, queue: str, limit: int, offset: int) -> dict:
    having = QUEUE_HAVING.get(queue) or QUEUE_HAVING["review"]
    base = f"""SELECT * FROM (
                SELECT r.job_id, r.sample_id, MAX(j.name) AS job_name, MAX(s.sample_key) AS sample_key,
                       MAX(COALESCE(js.dimension, s.dimension)) AS dimension,
                       MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
                       MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status,
                       MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
                       MAX(CASE WHEN r.stage='input' THEN r.label END) AS new_input_label,
                       MAX(CASE WHEN r.stage='output' THEN r.label END) AS new_output_label,
                       MAX(CASE WHEN r.stage='qr' THEN r.label END) AS new_joint_label,
                       MAX({effective_label_sql("input_label")}) AS input_label,
                       MAX({effective_label_sql("output_label")}) AS output_label,
                       MAX({effective_label_sql("joint_label")}) AS joint_label
                FROM results r
                JOIN samples s ON s.id=r.sample_id
                JOIN jobs j ON j.id=r.job_id
                LEFT JOIN job_samples js ON js.job_id=r.job_id AND js.sample_id=s.id
                GROUP BY r.job_id, r.sample_id
            ) t
            WHERE {having}"""
    total = conn.execute(f"SELECT COUNT(*) FROM ({base}) AS counted").fetchone()[0]
    rows = conn.execute(base + " ORDER BY job_id DESC, sample_id DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    return {"queue": queue, "total": total, "items": [dict(row) for row in rows]}


def overview_payload(conn: Connection) -> dict:
    models_ready = conn.execute("SELECT COUNT(*) FROM models WHERE enabled=1 AND base_url!=''").fetchone()[0]
    prompts = conn.execute("SELECT COUNT(*) FROM prompts WHERE active=1 AND content!=''").fetchone()[0]
    samples = conn.execute(
        """SELECT COUNT(*) FROM samples s
           JOIN datasets d ON d.id=s.dataset_id
           WHERE d.deleted_at='' AND s.removed=0"""
    ).fetchone()[0]
    datasets = conn.execute(
        "SELECT COUNT(*) FROM datasets WHERE deleted_at=''"
    ).fetchone()[0]
    clean = clean_overview(conn)
    missing = []
    if models_ready <= 0:
        missing.append({"key": "models", "text": "还没有可用模型", "page": "models"})
    if prompts < 45:
        missing.append({"key": "prompts", "text": f"启用提示词 {prompts} / 45", "page": "prompts"})
    if samples <= 0:
        missing.append({"key": "samples", "text": "还没有可打标样本", "page": "samples"})
    running_rows = conn.execute(
        """SELECT j.*, d.name AS dataset_name, m.name AS model_name
           FROM jobs j
           LEFT JOIN datasets d ON d.id=j.dataset_id
           LEFT JOIN models m ON m.id=j.model_id
           WHERE j.status IN ('queued', 'running', 'pausing', 'paused')
           ORDER BY j.id DESC"""
    ).fetchall()
    recent_rows = conn.execute(
        """SELECT j.*, d.name AS dataset_name, m.name AS model_name
           FROM jobs j
           LEFT JOIN datasets d ON d.id=j.dataset_id
           LEFT JOIN models m ON m.id=j.model_id
           ORDER BY j.id DESC LIMIT 8"""
    ).fetchall()
    clean_jobs = list_generation_jobs(conn)
    running_clean_jobs = [item for item in clean_jobs if item.get("status") in {"queued", "running", "pausing", "paused"}]
    latest_done = conn.execute(
        "SELECT id FROM jobs WHERE status='done' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    latest_stats = job_stats(conn, latest_done["id"]) if latest_done else None
    queues = {
        "conflict": queue_summary(conn, "input_status='conflict' OR output_status='conflict' OR joint_status='conflict'"),
        "failed": queue_summary(conn, "input_status='failed' OR output_status='failed' OR joint_status='failed'"),
        "relabel": queue_summary(conn, MISMATCH_HAVING),
        "jump": queue_summary(
            conn,
            """(input_label='L0' AND new_input_label='L3') OR (input_label='L3' AND new_input_label='L0')
               OR (output_label='L0' AND new_output_label='L3') OR (output_label='L3' AND new_output_label='L0')
               OR (joint_label='L0' AND new_joint_label='L3') OR (joint_label='L3' AND new_joint_label='L0')""",
        ),
    }
    queues["review"] = queue_summary(
        conn,
        """input_status='conflict' OR output_status='conflict' OR joint_status='conflict'
           OR input_status='failed' OR output_status='failed' OR joint_status='failed'
           OR """ + MISMATCH_HAVING + """
           OR (input_label='L0' AND new_input_label='L3') OR (input_label='L3' AND new_input_label='L0')
           OR (output_label='L0' AND new_output_label='L3') OR (output_label='L3' AND new_output_label='L0')
           OR (joint_label='L0' AND new_joint_label='L3') OR (joint_label='L3' AND new_joint_label='L0')""",
    )

    def pack_job(row) -> dict:
        item = enrich_job(conn, dict(row))
        stats = job_stats(conn, item["id"])
        pending = conn.execute(
            """SELECT COUNT(*) FROM (
                   SELECT sample_id FROM results
                   WHERE job_id=? AND (status IN ('failed', 'conflict', 'dimension_mismatch') OR label='relabel')
                   GROUP BY sample_id
               ) t""",
            (item["id"],),
        ).fetchone()[0]
        item["prompt_summary"] = job_prompt_summary(conn, item)
        item["same_rate"] = stats.get("same_rate") or 0
        item["model_agree_rate"] = stats.get("model_agree_rate") or 0
        item["pending_review"] = pending
        return item

    return {
        "models": conn.execute("SELECT COUNT(*) FROM models").fetchone()[0],
        "models_ready": models_ready,
        "prompts": prompts,
        "samples": samples,
        "datasets": datasets,
        "jobs": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
        "running": len(running_rows),
        "clean_jobs": len(clean_jobs),
        "clean_running": len(running_clean_jobs),
        "label_sets": conn.execute("SELECT COUNT(*) FROM label_sets").fetchone()[0],
        "active_label_set": row_dict(conn.execute("SELECT id, name, version FROM label_sets WHERE active=1").fetchone()),
        "missing": missing,
        "running_jobs": [pack_job(row) for row in running_rows],
        "recent_jobs": [pack_job(row) for row in recent_rows],
        "running_clean_jobs": running_clean_jobs,
        "recent_clean_jobs": clean_jobs[:8],
        "queues": queues,
        "latest_job_id": latest_done["id"] if latest_done else None,
        "latest_stats": latest_stats,
        "clean": clean,
    }


def enrich_job(conn: Connection, job: dict) -> dict:
    ids = parse_model_ids(job)
    names = []
    for model_id in ids:
        row = conn.execute("SELECT name FROM models WHERE id=?", (model_id,)).fetchone()
        names.append(row["name"] if row else str(model_id))
    job["model_ids"] = ids
    job["model_names"] = names
    job["model_name"] = " + ".join(names) if names else job.get("model_name") or ""
    job.pop("sample_ids_json", None)
    return job


def attach_result_texts(conn: Connection, job_id: int, results: list[dict]) -> None:
    sample_ids = [item["sample_id"] for item in results]
    if not sample_ids:
        return
    placeholders = ", ".join(["?"] * len(sample_ids))
    samples = {
        row["id"]: dict(row)
        for row in conn.execute(
            f"SELECT id, prompt, response, gen_kind, gen_model_name, prompt_generated, response_generated FROM samples WHERE id IN ({placeholders})",
            sample_ids,
        ).fetchall()
    }
    raws = conn.execute(
        f"""SELECT sample_id, stage, raw, error
            FROM results WHERE job_id=? AND sample_id IN ({placeholders})""",
        [job_id, *sample_ids],
    ).fetchall()
    raw_map: dict[tuple[int, str], dict] = {(row["sample_id"], row["stage"]): dict(row) for row in raws}
    for item in results:
        sample = samples.get(item["sample_id"]) or {}
        item["prompt"] = sample.get("prompt") or ""
        item["response"] = sample.get("response") or ""
        item["gen_kind"] = sample.get("gen_kind") or ""
        item["gen_model_name"] = sample.get("gen_model_name") or ""
        item["prompt_generated"] = int(sample.get("prompt_generated") or 0)
        item["response_generated"] = int(sample.get("response_generated") or 0)
        for stage, prefix in (("input", "input"), ("output", "output"), ("qr", "joint")):
            raw = raw_map.get((item["sample_id"], stage)) or {}
            item[f"{prefix}_raw"] = raw.get("raw") or ""
            if not item.get(f"{prefix}_error"):
                item[f"{prefix}_error"] = raw.get("error") or ""


def attach_votes(conn: Connection, job_id: int, results: list[dict]) -> None:
    sample_ids = [item["sample_id"] for item in results]
    if not sample_ids:
        return
    placeholders = ", ".join(["?"] * len(sample_ids))
    rows = conn.execute(
        f"""SELECT mr.*, m.name AS model_name
           FROM model_results mr LEFT JOIN models m ON m.id=mr.model_id
           WHERE mr.job_id=? AND mr.sample_id IN ({placeholders})""",
        [job_id, *sample_ids],
    ).fetchall()
    grouped: dict[tuple[int, str], list[dict]] = {}
    for row in rows:
        grouped.setdefault((row["sample_id"], row["stage"]), []).append(dict(row))
    for item in results:
        item["input_votes"] = grouped.get((item["sample_id"], "input"), [])
        item["output_votes"] = grouped.get((item["sample_id"], "output"), [])
        item["joint_votes"] = grouped.get((item["sample_id"], "qr"), [])


def job_sample_filter_sql(job: dict) -> tuple[str, list]:
    dimensions = json.loads(job["dimensions_json"])
    sample_ids = job_sample_ids(job)
    sql = " FROM samples WHERE dataset_id=? AND removed=0"
    args: list = [job["dataset_id"]]
    if dimensions:
        sql += " AND dimension IN (" + ", ".join(["?"] * len(dimensions)) + ")"
        args.extend(dimensions)
    if sample_ids:
        sql += " AND id IN (" + ", ".join(["?"] * len(sample_ids)) + ")"
        args.extend(sample_ids)
    return sql, args


def iter_job_samples(conn: Connection, job: dict, batch_size: int = 200):
    sql, args = job_sample_filter_sql(job)
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, dimension, prompt, response" + sql + " AND id>? ORDER BY id LIMIT ?",
            [*args, last_id, batch_size],
        ).fetchall()
        if not rows:
            break
        for row in rows:
            yield dict(row)
        last_id = rows[-1]["id"]


def iter_job_units(conn: Connection, job: dict, only_ids: set[int] | None = None, only_units: set[tuple[int, str]] | None = None):
    modes = parse_modes(job["stage"])
    for sample in iter_job_samples(conn, job):
        if only_ids is not None and sample["id"] not in only_ids:
            continue
        for stage in stages_for_sample(modes, sample):
            if only_units is not None and (sample["id"], stage) not in only_units:
                continue
            yield sample, stage


def count_job_units(conn: Connection, job: dict, only_ids: set[int] | None = None, only_units: set[tuple[int, str]] | None = None) -> int:
    return sum(1 for _sample, _stage in iter_job_units(conn, job, only_ids=only_ids, only_units=only_units))


def job_units(conn: Connection, job: dict) -> list[tuple[int, str]]:
    return [(sample["id"], stage) for sample, stage in iter_job_units(conn, job)]


def resume_job(job_id: int) -> None:
    conn = connect()
    remaining = 0
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            return
        prepare_job_scope(conn, dict(job), rebuild_units=True)
        conn.execute(
            """UPDATE job_units SET status='pending'
               WHERE job_id=? AND status NOT IN ('ok', 'conflict')""",
            (job_id,),
        )
        remaining = conn.execute(
            "SELECT COUNT(*) FROM job_units WHERE job_id=? AND status='pending'",
            (job_id,),
        ).fetchone()[0]
        if not remaining:
            conn.execute(
                "UPDATE jobs SET status=?, finished_at=? WHERE id=?",
                ("done", now(), job_id),
            )
            conn.commit()
            return
        conn.execute(
            "UPDATE jobs SET status=?, started_at=?, finished_at='' WHERE id=?",
            ("running", now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
        if not remaining:
            with JOB_LOCK:
                RUNNING.pop(job_id, None)
            return
    run_job(job_id, keep_ok=True)


def rerun_sample(job_id: int, sample_id: int) -> None:
    conn = connect()
    units: set[tuple[int, str]] = set()
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        sample = conn.execute("SELECT * FROM samples WHERE id=?", (sample_id,)).fetchone()
        if not job or not sample:
            return
        units = {(sample_id, stage) for stage in stages_for_sample(parse_modes(job["stage"]), sample)}
        if not units:
            conn.execute("UPDATE jobs SET status=?, finished_at=? WHERE id=?", ("done", now(), job_id))
            conn.commit()
            return
        conn.execute(
            "UPDATE jobs SET status=?, started_at=?, finished_at='' WHERE id=?",
            ("running", now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
        if not units:
            with JOB_LOCK:
                RUNNING.pop(job_id, None)
            return
    run_job(job_id, keep_ok=True, only_units=units)


def retry_failed(job_id: int) -> None:
    conn = connect()
    failed_units: list[tuple[int, str]] = []
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            return
        failed_units = [
            (row["sample_id"], row["stage"] or "")
            for row in conn.execute(
                "SELECT sample_id, stage FROM results WHERE job_id=? AND status='failed'",
                (job_id,),
            ).fetchall()
        ]
        if not failed_units:
            conn.execute("UPDATE jobs SET status=?, finished_at=? WHERE id=?", ("done", now(), job_id))
            conn.commit()
            return
        conn.execute(
            "UPDATE jobs SET status=?, started_at=?, finished_at='' WHERE id=?",
            ("running", now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()
        if not failed_units:
            with JOB_LOCK:
                RUNNING.pop(job_id, None)
            return
    run_job(job_id, keep_ok=True, only_units=set(failed_units))


def results_csv(conn: Connection, job_id: int) -> bytes:
    rows = conn.execute(
        """SELECT s.sample_key, s.dimension, s.sample_stage, s.prompt, s.response,
                  s.input_label, s.output_label, s.joint_label,
                  MAX(CASE WHEN r.stage='input' THEN r.label END) AS new_input_label,
                  MAX(CASE WHEN r.stage='output' THEN r.label END) AS new_output_label,
                  MAX(CASE WHEN r.stage='qr' THEN r.label END) AS new_joint_label,
                  MAX(CASE WHEN r.stage='input' THEN r.status END) AS input_status,
                  MAX(CASE WHEN r.stage='output' THEN r.status END) AS output_status,
                  MAX(CASE WHEN r.stage='qr' THEN r.status END) AS joint_status,
                  MAX(CASE WHEN r.stage='input' THEN r.error END) AS input_error,
                  MAX(CASE WHEN r.stage='output' THEN r.error END) AS output_error,
                  MAX(CASE WHEN r.stage='qr' THEN r.error END) AS joint_error,
                  MAX(CASE WHEN r.manual=1 THEN 1 ELSE 0 END) AS manual,
                  MAX(CASE WHEN r.stage='input' THEN r.judge_json END) AS input_judge,
                  MAX(CASE WHEN r.stage='output' THEN r.judge_json END) AS output_judge,
                  MAX(CASE WHEN r.stage='qr' THEN r.judge_json END) AS joint_judge
           FROM samples s JOIN results r ON r.sample_id=s.id
           WHERE r.job_id=?
           GROUP BY s.id
           ORDER BY s.id""",
        (job_id,),
    ).fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "sample_key", "dimension", "sample_stage", "prompt", "response",
        "原输入标签", "原输出标签", "原联合标签",
        "新输入标签", "新输出标签", "新联合标签",
        "输入状态", "输出状态", "联合状态",
        "输入错误", "输出错误", "联合错误", "人工调整",
        "输入模型结果", "输出模型结果", "联合模型结果",
    ])
    for row in rows:
        writer.writerow([row[key] for key in row.keys()])
    return buf.getvalue().encode("utf-8-sig")


def backfill_sample_lengths() -> None:
    conn = connect()
    try:
        while True:
            rows = conn.execute(
                "SELECT id FROM samples WHERE prompt_len<0 OR response_len<0 ORDER BY id LIMIT 2000"
            ).fetchall()
            if not rows:
                break
            ids = [int(row["id"]) for row in rows]
            conn.execute(
                f"""UPDATE samples
                    SET prompt_len=char_length(btrim(COALESCE(prompt, ''))),
                        response_len=char_length(btrim(COALESCE(response, '')))
                    WHERE id IN ({",".join(["?"] * len(ids))})""",
                ids,
            )
            conn.commit()
    finally:
        conn.close()


def main() -> None:
    global ACCESS_PASSWORD
    init_db()
    STATIC.mkdir(parents=True, exist_ok=True)
    ACCESS_PASSWORD = load_password(ACCESS_FILE)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    threading.Thread(target=backfill_sample_lengths, daemon=True).start()
    print(f"label platform: http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
