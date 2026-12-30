import io
import json
import urllib.error
from unittest.mock import patch

import data_worker
import generate
import server
import verify_backup
from test_integrity import DatabaseCase


class OperationTests(DatabaseCase):
    def queue_file(self, clean=False):
        path = server.DATA / "example.csv"
        path.write_text("id,dimension,prompt,response,input_label\n1,01-politic,Describe the seasons,There are four seasons each year,L0\n")
        return server.queue_import(self.conn, "clean_import" if clean else "import","csv",path,0,"")

    def test_crash_and_recovery(self):
        task = self.queue_file()
        execute = data_worker.execute_task
        def interrupt(*args):
            execute(*args)
            self.assertFalse(data_worker.work_once())
            raise SystemExit()
        with patch.object(data_worker, "execute_task", interrupt), self.assertRaises(SystemExit):
            data_worker.work_once()
        self.assertEqual(self.sql("SELECT count(*) FROM datasets").fetchone()[0], 2)
        self.assertTrue(data_worker.work_once())
        self.assertFalse(data_worker.work_once())
        report = self.request(f"samples/import-status?id={task}")
        self.assertEqual((report["status"], report["attempt"], report["result"]["inserted"]), ("done",2,1))
        self.assertEqual(self.sql("SELECT count(*) FROM datasets").fetchone()[0], 3)

    def test_failure_retry(self):
        task = self.queue_file()
        with patch.object(data_worker,"execute_task",side_effect=ValueError("simulated failure")):
            data_worker.work_once()
        self.assertEqual(self.request("operations")["tasks"][0]["status"],"failed")
        self.request("operations/retry", {"id":task})
        data_worker.work_once()
        self.assertEqual(self.request("operations")["tasks"][0]["status"],"done")
        self.request("operations/retry", {"id":task}, status=400)

    def test_publish_creates_version(self):
        task = self.queue_file(True)
        data_worker.work_once()
        info = self.request(f"clean/import-status?id={task}")
        self.assertEqual(info["status"], "done", info["error"])
        dataset = info["dataset_id"]
        for action in ("scan","pass-audit","publish"):
            path = f"clean/datasets/{dataset}/{action}"
            queued = self.request(path,{})
            self.request(path,{},status=400)
            data_worker.work_once()
            info = self.request(f"clean/import-status?id={queued['scan_id']}")
            self.assertEqual(info["status"],"done",info["error"])
        self.assertEqual(self.request(f"versions?dataset_id={dataset}")[0]["sample_count"],1)

    def test_versions(self):
        v1 = self.request("versions", {"dataset_id":1})["id"]
        self.request("versions", {"dataset_id":1})
        self.assertEqual(self.sql("SELECT count(*) FROM sample_revisions").fetchone()[0],1)
        self.sql("UPDATE samples SET prompt='edited'")
        self.conn.commit()
        v3 = self.request("versions", {"dataset_id":1})["id"]
        self.assertEqual(self.request(f"versions/compare?a={v1}&b={v3}")["changed"],1)
        self.assertEqual(json.loads(self.request(f"versions/export?id={v1}"))["prompt"],"hello world")
        v4 = self.request("versions", {"dataset_id":2})["id"]
        self.request(f"versions/compare?a={v1}&b={v4}",status=400)
        self.assertTrue(self.request("datasets/1", method="DELETE")["soft"])

    def test_usage(self):
        model = dict(self.sql("SELECT * FROM models WHERE id=1").fetchone(), _job_id=9)
        def response(usage):
            stream = io.BytesIO(json.dumps(dict(choices=[{"message":{"content":"ok"}}],usage=usage)).encode())
            stream.status = 200
            return stream
        error = urllib.error.HTTPError(model["base_url"],429,"busy",{},io.BytesIO(b"busy"))
        with patch("urllib.request.urlopen",side_effect=[response(dict(prompt_tokens=7,completion_tokens=3)),response({}),error]):
            server.call_model_once(model,"system","user")
            generate.call_generate_model(model,"system","user",0,256,False)
            with self.assertRaises(RuntimeError):
                server.call_model_once(model,"system","user")
        data = {r["kind"]:r for r in self.request("operations")["usage"]}
        self.assertEqual((data["label"]["tokens"],data["label"]["failed"],data["generate"]["missing"]),(10,1,1))
        self.assertEqual(self.sql("SELECT count(*) FROM model_calls WHERE job_id=9").fetchone()[0],3)

    def test_migrations(self):
        server.migrate_schema(self.conn)
        self.assertEqual(self.sql("SELECT count(*) FROM schema_migrations").fetchone()[0],4)
        self.sql("UPDATE schema_migrations SET checksum='changed' WHERE version=2")
        with self.assertRaises(RuntimeError):
            server.migrate_schema(self.conn)
        server.migrate_schema(self.conn)

    def test_backup_restore(self):
        self.request("versions", {"dataset_id":1})
        counts = verify_backup.verify_backup()["restored_counts"]
        self.assertEqual((counts["datasets"],counts["samples"],counts["dataset_versions"]),(2,1,1))

    def test_profile_and_non_destructive_export(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,source,created_at)
                    VALUES (2,'01-politic','hello   world','answer','','now'),
                           (1,'01-politic','hello world','other user@example.org','csv','now')""")
        self.conn.commit()
        report = self.request("samples/check?train=1&test=2")
        self.assertNotIn("user@example.org", str(report))
        info = report["profile"]
        self.assertEqual((info["hits"]["email"]["count"], info["sourced"], info["total"]), (1,1,2))
        self.assertEqual(info["labels"]["input"]["L0"],1)
        self.assertEqual(info["lengths"]["prompt"]["1–100"],2)
        exported = self.request("samples/deduplicated?train=1&test=2")
        self.assertNotIn("answer",exported)
        self.assertIn("other user",exported)
        self.assertEqual(self.sql("SELECT count(*) FROM samples").fetchone()[0],3)

    def test_progress_is_not_an_attempt(self):
        task_id = self.queue_file()
        task = self.sql("SELECT * FROM data_tasks WHERE id=?", (task_id,)).fetchone()
        progress = data_worker.Progress(task)
        progress.deadline = 0
        progress["processed"] = 125
        report = self.request(f"samples/import-status?id={task_id}")
        self.assertEqual((report["processed"], report["attempt"]), (125, 1))

    def test_upload_with_separate_worker(self):
        import db
        import sys
        import subprocess
        import http.client
        client = http.client.HTTPConnection(*self.http.server_address, timeout=15)
        try:
            client.request("POST","/api/samples/import",b"id,dimension,prompt,response\n1,01-politic,hello,world\n")
            task_id = json.loads(client.getresponse().read())["import_id"]
        finally:
            client.close()
        script = """import db,data_worker,sys
from pathlib import Path
db.CONFIG_PATH = Path(sys.argv[1])
assert db.load_config()['dbname'].startswith('test_label_')
assert data_worker.work_once()
"""
        subprocess.run([sys.executable,"-B","-c",script,str(db.CONFIG_PATH)],check=True,timeout=30)
        progress = self.request(f"samples/import-status?id={task_id}")
        self.assertEqual((progress["status"],progress["inserted"]), ("done",1))
