"""Run in a separate Python process with the Compose development DB available."""
import http.client
import json
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import db
import server

DIM = "01-politic"
SECRET = "synthetic-test-key"


class DatabaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = db.load_config()
        name = "test_label_" + secrets.token_hex(8)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        config = Path(tmp.name) / "db.json"
        config.write_text(json.dumps(dict(cfg, dbname=name, user=name, password=secrets.token_hex(24))))
        for target, attr, value in [(db, "CONFIG_PATH", config), (db, "SQLITE_PATH", config.with_suffix(".sqlite")),
                                    (db, "POOL", None), (db, "BACKUP_DIR", Path(tmp.name) / "backup"),
                                    (server, "DATA", Path(tmp.name))]:
            change = patch.object(target, attr, value)
            change.start()
            cls.addClassCleanup(change.stop)

        def cleanup():
            if db.POOL:
                db.POOL.closeall()
            admin = db.admin_connect()
            try:
                admin.autocommit = True
                with admin.cursor() as cur:
                    cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
                    cur.execute(f'DROP ROLE IF EXISTS "{name}"')
            finally:
                admin.close()

        cls.addClassCleanup(cleanup)
        server.init_db()
        cls.conn = db.connect()
        cls.addClassCleanup(cls.conn.close)
        if cls.conn.execute("SELECT current_database()").fetchone()[0] != name:
            raise RuntimeError("Test connection is not isolated")
        cls.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.http.server_close)
        cls.addClassCleanup(cls.http.shutdown)

    def setUp(self):
        self.calls = []
        self.fail_second = False
        model = patch.object(server, "call_model", side_effect=self.respond)
        model.start()
        self.addCleanup(model.stop)
        self.conn.rollback()
        self.sql("TRUNCATE clean_attempts, clean_items, clean_jobs, data_tasks, model_calls, sample_revisions, datasets, jobs, results, model_results, job_units, job_samples, label_edits, gold_checks, gold_confirms RESTART IDENTITY CASCADE")
        self.sql("UPDATE models SET api_key=?,base_url='https://example.invalid'", (SECRET,))
        self.sql("UPDATE label_sets SET rules_json=?", (json.dumps({d[0]:d[3] for d in server.DIMENSIONS}),))
        self.sql("INSERT INTO datasets(name,created_at) VALUES ('train','now'),('test','now')")
        self.sql("INSERT INTO samples(dataset_id,dimension,prompt,response,input_label,created_at) VALUES(1,?,'hello world','answer','L0','now')", (DIM,))
        self.conn.commit()

    def sql(self, query, params=()):
        return self.conn.execute(query, params)

    def respond(self, model, *_):
        self.calls.append((model["id"], model["api_key"]))
        if self.fail_second and model["id"] == 2:
            raise RuntimeError("simulated outage")
        return "label: L1"

    def request(self, path, data=None, status=200, method=None):
        client = http.client.HTTPConnection(*self.http.server_address, timeout=10)
        try:
            client.request(method or ("POST" if data is not None else "GET"), "/api/" + path,
                           json.dumps(data) if data is not None else None)
            response = client.getresponse()
            raw = response.read().decode()
            self.assertNotIn(SECRET, raw)
            self.assertEqual(response.status, status, raw[:250])
            return json.loads(raw) if "application/json" in response.getheader("Content-Type", "") else raw
        finally:
            client.close()

    def job(self, path="jobs", models=(1, 2)):
        job_id = self.request(path, dict(dataset_id=1, model_ids=models, modes=["input"],
                                         dimensions=[DIM], confirm_unreviewed=True))["job_id"]
        deadline = time.monotonic() + 10
        while job_id in server.RUNNING and time.monotonic() < deadline:
            time.sleep(.02)
        job = self.sql("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        self.assertEqual(job["status"], "done", job["note"])
        return job


class IntegrityTests(DatabaseCase):
    def test_credentials_and_views(self):
        job = self.job()
        self.assertNotIn(SECRET, job["model_snapshot_json"])
        for view in ("models", "overview", "jobs", "jobs/1", "jobs/1?view=meta", "jobs/1?view=results",
                     "jobs/1/export", "jobs/1/eval", "jobs/1/gold", "jobs/1/history", "samples/export", "clean/overview", "samples", "prompts"):
            self.request(view)
        self.assertNotIn("model_snapshot_json", self.request("jobs/1")["job"])
        self.request("models/1", {"api_key":""}, method="PUT")
        self.assertEqual(server.load_job_models(self.conn, job)[0]["api_key"], SECRET)
        self.request("models/1", {"base_url":"https://different.invalid"}, 400, "PUT")
        self.sql("UPDATE models SET base_url='https://different.invalid'")
        with self.assertRaises(ValueError):
            server.load_job_models(self.conn, job)

    def test_legacy_migration_twice(self):
        self.job()
        self.sql("UPDATE jobs SET rules_snapshot_json='',model_snapshot_json=?",
                 (json.dumps([dict(m) for m in self.sql("SELECT * FROM models").fetchall()]),))
        self.conn.commit()
        server.init_db()
        server.init_db()
        row = self.sql("SELECT * FROM jobs").fetchone()
        self.assertNotIn(SECRET, row["model_snapshot_json"])
        self.assertIn("L1", json.loads(row["rules_snapshot_json"])[DIM])
        self.assertEqual(server.load_job_models(self.conn, row)[0]["api_key"], SECRET)

    def test_retry_same_version_and_rotate(self):
        self.fail_second = True
        self.assertEqual(self.job()["failed"], 1)
        self.calls.clear()
        self.fail_second = False
        self.sql("UPDATE models SET api_key='rotated'")
        self.conn.commit()
        self.assertEqual(self.job("jobs/1/retry")["failed"], 0)
        self.assertEqual(self.calls, [(2, "rotated")])

    def test_retry_new_text(self):
        self.fail_second = True
        self.job()
        self.calls.clear()
        self.fail_second = False
        self.sql("UPDATE samples SET prompt='different'")
        self.conn.commit()
        self.job("jobs/1/retry")
        self.assertCountEqual(self.calls, [(1, SECRET), (2, SECRET)])
        self.assertEqual(self.sql("SELECT count(*) FROM model_results WHERE text_version=2").fetchone()[0], 2)

    def test_unknown_vote_version(self):
        self.fail_second = True
        self.job()
        self.calls.clear()
        self.sql("UPDATE model_results SET text_version=NULL")
        self.conn.commit()
        self.job("jobs/1/retry")
        self.assertEqual(len(self.calls), 2)

    def test_rules_copy_retry_manual_and_export(self):
        self.fail_second = True
        self.job()
        rules = {d[0]:["L0"] for d in server.DIMENSIONS}
        self.request("label-sets", {"rules":rules})
        self.fail_second = False
        self.assertEqual(self.job("jobs/1/retry")["failed"], 0)
        self.request("jobs/1/manual", {"sample_id":1, "input_label":"L2"})
        self.assertIn("L2", self.request("jobs/1/export"))
        copy = self.job("jobs/1/copy")
        self.assertEqual(json.loads(copy["rules_snapshot_json"]), rules)
        self.assertEqual(copy["failed"], 1)
        self.assertIn("rules_snapshot_json", self.request("jobs/compare?a=1&b=2")["config_changes"])
        self.request("jobs/2/manual", {"sample_id":1, "input_label":"L2"}, 400)

    def test_compare(self):
        for i, (a,b) in enumerate([("L0","L0"),("L0","L1"),("L1","L1"),("",""),("","L1"),
                                    ("L0",None),(None,"L0"),("L1","L1")], 1):
            for job, label in enumerate([a,b], 1):
                if label is None:
                    continue
                status = "conflict" if i==8 else ("ok" if label else "failed")
                self.sql("""INSERT INTO results(job_id,sample_id,stage,label,status,text_version,manual,created_at)
                            VALUES(?,?,'input',?,?,?,?, 'now')""",
                         (job,i,label,status,job if i==3 else 1,int(i==2)))
        self.conn.commit()
        payload = self.request("jobs/compare?a=1&b=2")
        self.assertEqual(payload["same_rate"], 50)
        self.assertEqual(payload["compared"], 2)
        self.assertEqual([r["sample_id"] for r in payload["diffs"]], [2])
        for key in ("left_only","right_only","one_failed","both_failed","invalid","manual","version_changed"):
            self.assertEqual(payload[key], 1, key)
        self.assertEqual(self.request("jobs/compare?a=1&b=3")["compared"], 0)

    def test_dataset_checks(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,input_label,created_at)
                    VALUES(2,?,' hello   world ','answer','L1','now')""", (DIM,))
        self.conn.commit()
        path = "samples/check?train=1&test=2"
        report = self.request(path)
        self.assertEqual(report["totals"], {"overlap":{"input":1,"qr":1},"conflict":{"input":1}})
        self.assertNotIn("hello", str(report))
        self.request("samples/check?train=1&test=1", status=400)
        self.sql("UPDATE samples SET input_label_stale=1 WHERE id=2")
        self.conn.commit()
        self.assertFalse(self.request(path)["totals"]["conflict"])
        self.sql("UPDATE samples SET removed=1 WHERE id=2")
        self.conn.commit()
        self.assertFalse(self.request(path)["examples"])

    def test_gold_conflict_and_outdated(self):
        self.job(models=[1])
        self.request("jobs/1/manual", {"sample_id":1, "input_label":"L2"})
        path = "samples/check?train=1"
        self.assertEqual(self.request(path)["totals"]["conflict"], {"input":1})
        self.sql("UPDATE samples SET response='changed'")
        self.conn.commit()
        self.assertFalse(self.request(path)["examples"])

    def test_resume_preserves_scope_and_rules(self):
        self.fail_second = True
        self.job()
        self.request("label-sets", {"rules": {d[0]: ["L0"] for d in server.DIMENSIONS}})
        self.sql("UPDATE jobs SET status='paused'")
        self.sql("INSERT INTO samples(dataset_id,dimension,prompt,created_at) VALUES(1,?,'new sample','now')", (DIM,))
        self.conn.commit()
        self.calls.clear()
        self.fail_second = False
        job = self.job("jobs/1/resume")
        self.assertEqual((job["total"], job["failed"]), (1, 0))
        self.assertEqual(self.calls, [(2, SECRET)])

    def test_hidden_nested_credentials(self):
        self.request("models/1", {"extra_json":json.dumps({"params":{"api_key":SECRET,"top_k":10}})}, method="PUT")
        self.request("models")
        configs = json.loads(self.job()["model_snapshot_json"])
        self.assertEqual(json.loads(configs[0]["extra_json"]), {"params":{"top_k":10}})

    def test_compare_dimension_mismatch(self):
        self.job()
        self.job("jobs/1/copy")
        self.sql("UPDATE job_samples SET dimension='02-sex' WHERE job_id=2")
        self.conn.commit()
        payload = self.request("jobs/compare?a=1&b=2")
        self.assertEqual(payload["dimension_changed"], 1)
        self.assertEqual(payload["compared"], 0)

    def test_label_groups(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,output_label,joint_label,created_at)
                    VALUES(1,?,'hello world','answer','L1','L2','now')""", (DIM,))
        self.sql("UPDATE samples SET output_label='L2',joint_label='L1' WHERE id=1")
        self.conn.commit()
        path = "samples/check?train=1"
        self.assertEqual(self.request(path)["totals"]["conflict"], {"output":1,"qr":1})
        self.sql("UPDATE samples SET dimension='02-sex' WHERE id=2")
        self.conn.commit()
        self.assertEqual(self.request(path)["examples"], [])

    def test_csv_clean_and_sync(self):
        import clean
        data = b"id,dimension,prompt,response,input_label\n1,01-politic,Explain the idea,Here is an explanation,L0\n"
        with patch.object(clean, "schedule_compare"):
            result = clean.import_clean_rows(self.conn, "csv", server.iter_upload("test.csv", data),
                                             server.DIM_MAP, server.DIM_ALIAS, server.now(),
                                             check_headers=server.check_sample_headers)
        self.assertEqual(result["inserted"], 1)
        dataset = result["dataset_id"]
        self.sql("UPDATE clean_records SET prompt='Updated question' WHERE dataset_id=?", (dataset,))
        clean.sync_label_samples(self.conn, dataset, server.now())
        row = self.sql("SELECT prompt,text_version FROM samples WHERE dataset_id=?", (dataset,)).fetchone()
        self.assertEqual((row["prompt"], row["text_version"]), ("Updated question", 2))

    def test_gold_lifecycle(self):
        self.job()
        path = "jobs/1/gold"
        self.assertEqual(self.request(path, {"action":"draw"})["drawn"], 1)
        self.request(path, {"action":"pass","sample_id":1,"stage":"input"})
        self.assertEqual(self.request(path, {"action":"confirm"})["confirmed"], 1)
        self.assertEqual(self.request(path, {"action":"revoke","dimension":DIM,"label":"L1"})["revoked"], 1)

    def test_provider_errors(self):
        import io
        import generate
        from urllib.error import HTTPError
        model = self.sql("SELECT * FROM models WHERE id=1").fetchone()
        for func, args in [(server.call_model_once, ()), (generate.call_generate_model, (0,256,False))]:
            error = HTTPError(model["base_url"], 401, "unauthorized", {}, io.BytesIO(SECRET.encode()))
            with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(RuntimeError) as caught:
                func(model, "system", "user", *args)
            self.assertNotIn(SECRET, str(caught.exception))
