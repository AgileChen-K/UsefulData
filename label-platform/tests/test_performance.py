import threading
from unittest.mock import patch

import generate
from test_integrity import DatabaseCase


class PerformanceTests(DatabaseCase):
    def seed_generation(self, n=401):
        self.sql("""INSERT INTO clean_records(dataset_id,dimension,prompt,response,created_at)
                    SELECT 1,'01-politic','question '||n,'answer '||n,'now' FROM generate_series(1,?) n""",(n,))
        self.sql("""INSERT INTO clean_jobs(dataset_id,name,status,model_ids_json,created_at,batch_size,
                     max_concurrency,workers_per_model,temperature) VALUES(1,'generation','queued','[1,2]','now',8,4,2,0.45)""")
        self.sql("""INSERT INTO clean_items(job_id,dataset_id,record_id,kind,updated_at)
                    SELECT 1,1,id,(ARRAY['prompt','response','pair'])[1+mod(id-1,3)],'now' FROM clean_records""")
        self.conn.commit()

    def test_parallel_generation(self):
        self.seed_generation()
        barrier = threading.Barrier(4,timeout=8)
        seen = []
        lock = threading.Lock()
        threads = set()

        def process(local, job, batch, kind, model, *args, **kwargs):
            tid = threading.get_ident()
            if tid not in threads:
                threads.add(tid)
                barrier.wait()
            with lock:
                seen.extend(x["item_id"] for x in batch)
            local.execute("UPDATE clean_items SET status='ok' WHERE id=ANY(?)",([x["item_id"] for x in batch],))
            local.commit()

        with patch.object(generate,"process_batch",side_effect=process):
            generate.run_generation_job(1)
        job = self.sql("SELECT * FROM clean_jobs WHERE id=1").fetchone()
        self.assertEqual(job["status"],"done",job["note"])
        self.assertEqual(job["done"],401)
        self.assertCountEqual(seen,range(1,402))
        self.assertEqual(len(threads),4)

    def test_related_task_counters_and_summary(self):
        self.seed_generation(3)
        for status in ("fail","fail","ok"):
            generate.mark_item(self.conn,1,status,{"id":1,"name":"model"},"")
        self.conn.commit()
        with patch.object(generate, "job_payload", side_effect=AssertionError("full detail requested")):
            row = self.request("clean/jobs?view=summary")[0]
        self.assertEqual((row["done"],row["failed"],row["temperature"]),(1,0,0.45))
        self.assertNotIn("prompt_snapshot_json",row)
        self.assertEqual(self.request("clean/jobs?view=progress")[0]["done"], 1)
        self.assertIn("model_stats", self.request("clean/jobs/1"))

    def test_worker_error_propagates(self):
        self.seed_generation(5)
        with patch.object(generate, "process_batch",side_effect=RuntimeError("test error")):
            generate.run_generation_job(1)
        row = self.sql("SELECT status,note FROM clean_jobs WHERE id=1").fetchone()
        self.assertEqual(row["status"],"failed")
        self.assertIn("test error",row["note"])

    def test_queue_summary_and_pagination(self):
        self.job()
        self.assertEqual(self.request("jobs?view=progress")[0]["done"],1)
        self.sql("UPDATE results SET status='failed', label='relabel'")
        self.sql("""INSERT INTO results(job_id,sample_id,stage,label,status,created_at)
                    VALUES(1,1,'output','L1','conflict','now'),(1,1,'qr','L3','ok','now')""")
        self.sql("UPDATE samples SET joint_label='L0'")
        self.conn.commit()
        queues = self.request("overview")["queues"]
        for name in ("failed","conflict","jump","review","relabel"):
            expected = int(name!="relabel")
            self.assertEqual(queues[name]["count"],expected)
            page = self.request("queues?queue="+name)
            self.assertEqual(page["total"],expected)
            self.assertEqual(len(page["items"]),expected)
        self.assertEqual(self.request("queues?offset=99")["total"],1)

    def test_counts_follow_changes_and_rollback(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,created_at,removed)
            VALUES(1,'01-politic','second','now',0),(2,'01-politic','hidden','now',1)""")
        self.sql("UPDATE samples SET dataset_id=2 WHERE id=1")
        self.sql("UPDATE samples SET removed=0 WHERE id=3")
        self.conn.commit()
        self.assertEqual(self.request("samples?dataset_id=2")["total"],2)
        self.assertEqual(self.request("samples?limit=1")["total"],3)
        self.sql("UPDATE samples SET removed=1")
        self.conn.rollback()
        self.sql("DELETE FROM samples WHERE id=3")
        self.sql("UPDATE datasets SET deleted_at='now' WHERE id=1")
        self.conn.commit()
        self.assertEqual(self.request("datasets/deleted")[0]["sample_count"],1)
        self.assertEqual(self.request("samples")["total"],1)
        self.assertEqual(self.request("samples?q=second")["total"],0)

    def test_dashboard_does_not_wait_for_aggregation(self):
        import server
        import time
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()

        def slow(conn):
            entered.set()
            release.wait(5)
            return {"queues":{"failed":{"count":17}}}

        with patch.object(server,"overview_payload",side_effect=slow) as aggregate:
            try:
                with ThreadPoolExecutor(6) as clients:
                    rows = list(clients.map(self.request,["overview?view=dashboard"]*6))
                self.assertTrue(entered.is_set())
                self.assertTrue(all(r["snapshot_pending"] and r["samples"]==1 for r in rows))
                self.assertEqual(aggregate.call_count,1)
            finally:
                release.set()
                for _ in range(100):
                    if not self.http.refreshing:
                        break
                    time.sleep(.02)
        self.assertEqual(self.request("overview?view=dashboard")["queues"]["failed"]["count"],17)
        del self.http.snapshot

    def test_streaming_upload(self):
        import io
        import server
        path = server.DATA / "large.csv"
        content = b"a"*65535 + "中文".encode() + b"x"*2100000
        class Limited(io.BytesIO):
            def read(self, size):
                assert 0 < size <= 1024*1024
                return super().read(size)
        server.save_upload(Limited(content),path,len(content))
        self.assertEqual(path.read_bytes(),content)
        self.assertEqual(server.detect_encoding(path),"utf-8-sig")
        with self.assertRaises(ValueError):
            server.save_upload(Limited(b"a"),path,5)
        self.assertFalse(path.exists())

    def test_clean_sync_multiple_pages(self):
        import clean
        self.sql("UPDATE datasets SET origin='clean',clean_status='imported' WHERE id=2")
        self.sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,response,created_at)
                 SELECT 2,n,'01-politic','question '||n,'answer '||n,'now' FROM generate_series(1,1001) n""")
        self.assertEqual(clean.sync_label_samples(self.conn,2,"now"),1001)
        self.sql("UPDATE clean_records SET prompt='updated' WHERE sample_key='501'")
        self.sql("UPDATE clean_records SET review_status='excluded' WHERE sample_key='999'")
        self.assertEqual(clean.sync_label_samples(self.conn,2,"now"),1000)
        self.assertEqual(self.request("samples?dataset_id=2")["total"],1000)
        self.assertEqual(self.sql("SELECT count(*) FROM samples WHERE dataset_id=2").fetchone()[0],1001)
        self.assertEqual(self.sql("SELECT text_version FROM samples WHERE sample_key='501'").fetchone()[0],2)

    def test_visibility_during_import_and_restore(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,created_at)
            SELECT 2,'01-politic','pending '||n,'now' FROM generate_series(1,501) n""")
        self.assertEqual(self.request("samples?limit=1")["items"][0]["id"],1)
        self.assertEqual(self.request("samples?dataset_id=2")["items"],[])
        self.conn.commit()
        self.assertEqual(self.request("samples?dataset_id=2&limit=1")["items"][0]["id"],502)
        self.sql("UPDATE samples SET removed=1 WHERE dataset_id=2")
        self.conn.commit()
        self.assertEqual(self.request("samples?limit=1")["items"][0]["id"],1)
        self.sql("UPDATE samples SET removed=0 WHERE id=500")
        self.conn.commit()
        page = self.request("samples?limit=2")
        self.assertEqual(page["total"],2)
        self.assertEqual([row["id"] for row in page["items"]],[500,1])

    def test_pool_waits_and_recovers(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        import db
        held = []
        try:
            for _ in range(db.POOL_SIZE-1):
                held.append(db.connect())
            with ThreadPoolExecutor(1) as client:
                future = client.submit(self.request,"samples?limit=1")
                try:
                    with self.assertRaises(TimeoutError):
                        future.result(timeout=.15)
                finally:
                    held.pop().close()
                self.assertEqual(future.result(timeout=5)["total"],1)
        finally:
            for conn in held:
                conn.close()
