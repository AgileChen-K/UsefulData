CREATE TABLE data_tasks (
 id bigserial PRIMARY KEY,
 kind text NOT NULL CHECK(kind IN ('import','clean_import','scan','pass','publish')),
 dataset_id integer,
 name text NOT NULL,
 params jsonb NOT NULL DEFAULT '{}',
 status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','done','failed')),
 result jsonb,
 error text NOT NULL DEFAULT '',
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz
);
CREATE INDEX data_tasks_pending ON data_tasks(id) WHERE status='queued';
CREATE UNIQUE INDEX data_tasks_dataset ON data_tasks(dataset_id) WHERE status='queued';
CREATE TABLE task_progress (
 task_id bigint PRIMARY KEY REFERENCES data_tasks(id) ON DELETE CASCADE,
 attempt integer NOT NULL DEFAULT 1,
 progress jsonb NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE model_calls (
 id bigserial PRIMARY KEY,
 kind text NOT NULL, job_id integer, model_id integer,
 model_name text NOT NULL, success boolean NOT NULL,
 http_status integer, elapsed_ms integer NOT NULL,
 input_tokens bigint, output_tokens bigint, total_tokens bigint,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX model_calls_task ON model_calls(kind,job_id,model_id);
CREATE INDEX model_calls_created ON model_calls(created_at);
