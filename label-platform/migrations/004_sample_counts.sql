LOCK TABLE samples IN SHARE ROW EXCLUSIVE MODE;
CREATE TABLE sample_counts (
    dataset_id integer PRIMARY KEY REFERENCES datasets(id) ON DELETE CASCADE,
    active bigint NOT NULL,
    high_id integer NOT NULL
);
INSERT INTO sample_counts SELECT dataset_id,count(*),max(id) FROM samples WHERE removed=0 GROUP BY dataset_id;

CREATE FUNCTION adjust_sample_counts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='TRUNCATE' THEN
        DELETE FROM sample_counts;
    ELSIF TG_OP='INSERT' THEN
        INSERT INTO sample_counts SELECT dataset_id,count(*),max(id) FROM added WHERE removed=0 GROUP BY dataset_id ORDER BY dataset_id
        ON CONFLICT(dataset_id) DO UPDATE SET active=sample_counts.active+excluded.active,
            high_id=greatest(sample_counts.high_id,excluded.high_id);
    ELSIF TG_OP='DELETE' THEN
        UPDATE sample_counts c SET active=c.active-x.n FROM
            (SELECT dataset_id,count(*) n FROM discarded WHERE removed=0 GROUP BY dataset_id) x
            WHERE c.dataset_id=x.dataset_id;
    ELSE
        IF OLD.removed=0 THEN
            UPDATE sample_counts SET active=active-1 WHERE dataset_id=OLD.dataset_id;
        END IF;
        IF NEW.removed=0 THEN
            INSERT INTO sample_counts VALUES(NEW.dataset_id,1,NEW.id)
            ON CONFLICT(dataset_id) DO UPDATE SET active=sample_counts.active+1,
                high_id=greatest(sample_counts.high_id,excluded.high_id);
        END IF;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER count_insert AFTER INSERT ON samples REFERENCING NEW TABLE AS added
    FOR EACH STATEMENT EXECUTE FUNCTION adjust_sample_counts();
CREATE TRIGGER count_delete AFTER DELETE ON samples REFERENCING OLD TABLE AS discarded
    FOR EACH STATEMENT EXECUTE FUNCTION adjust_sample_counts();
CREATE TRIGGER count_change AFTER UPDATE OF removed,dataset_id,id ON samples FOR EACH ROW
    WHEN (OLD.id IS DISTINCT FROM NEW.id OR OLD.removed IS DISTINCT FROM NEW.removed OR OLD.dataset_id IS DISTINCT FROM NEW.dataset_id)
    EXECUTE FUNCTION adjust_sample_counts();
CREATE TRIGGER count_reset AFTER TRUNCATE ON samples FOR EACH STATEMENT EXECUTE FUNCTION adjust_sample_counts();
