"""Idempotent baseline for both the original installation and fresh databases."""
from db import Connection
from generate import clean_model_extra
from review import mark_stale_labels, backfill_finding_hash


def apply(conn: Connection):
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
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS rules_snapshot_json TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE model_results ADD COLUMN IF NOT EXISTS text_version INTEGER",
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
             IF TG_OP='UPDATE' AND (NEW.prompt IS DISTINCT FROM OLD.prompt
                                    OR NEW.response IS DISTINCT FROM OLD.response) THEN
               NEW.text_version := OLD.text_version + 1;
             END IF;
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
