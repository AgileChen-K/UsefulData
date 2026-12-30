CREATE TABLE dataset_versions (
 id bigserial PRIMARY KEY, dataset_id integer NOT NULL REFERENCES datasets(id),
 version integer NOT NULL, note text NOT NULL, sample_count integer NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(dataset_id,version)
);
CREATE TABLE sample_revisions (
 id bigserial PRIMARY KEY, sample_id integer NOT NULL, payload jsonb NOT NULL
);
CREATE TABLE dataset_version_items (
 version_id bigint NOT NULL REFERENCES dataset_versions(id),
 sample_id integer NOT NULL, revision_id bigint NOT NULL REFERENCES sample_revisions(id),
 PRIMARY KEY(version_id,sample_id)
);
