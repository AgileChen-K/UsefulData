"""Race and response regressions for hot V1.1 GET paths."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import threading
import time
from unittest.mock import patch

import db
import server
import model_usage
from test_integrity import DatabaseCase, DIM


class LatencyTests(DatabaseCase):
    def test_keyword_page_falls_back_and_preserves_cursors(self):
        self.sql("""INSERT INTO samples(dataset_id,dimension,prompt,created_at)
                    SELECT 1,?, 'common ' || i, 'now' FROM generate_series(1,300) i""", (DIM,))
        self.conn.commit()
        path = "samples?view=page&dataset_id=1&limit=2&q="
        rare = self.request(path+"hello")
        self.assertEqual([item["id"] for item in rare["items"]], [1])
        self.assertFalse(rare["has_next"])
        self.assertEqual(self.request("samples?view=count&q=common")["total"], 300)
        page = self.request(path+"comm_n&before_id=300")
        self.assertEqual([item["id"] for item in page["items"]], [299,298])
        self.assertTrue(page["has_next"])
        newer = self.request(path+"comm_n&after_id=298")
        self.assertEqual([item["id"] for item in newer["items"]], [300,299])
        self.assertTrue(newer["has_previous"])

    def test_cache_write_skips_locked_job(self):
        self.job(models=(1,))
        self.sql("UPDATE jobs SET stats_json='', gold_json=''")
        self.conn.commit()
        self.sql("SELECT id FROM jobs WHERE id=1 FOR UPDATE")
        reader = db.connect()
        try:
            for load in (server.job_stats, server.cached_gold_overview):
                reader.execute("SET LOCAL lock_timeout='500ms'")
                self.assertIsInstance(load(reader,1), dict)
            self.assertEqual(self.sql("SELECT stats_json || gold_json FROM jobs WHERE id=1").fetchone()[0], "")
        finally:
            self.conn.rollback()
            reader.close()

    def test_parallel_reads_share_only_while_pending(self):
        started, release = threading.Event(), threading.Event()

        def block(conn, http):
            started.set()
            self.assertTrue(release.wait(5))
            return {"shared": True}

        path = "overview?view=dashboard"
        with patch.object(server, "dashboard", side_effect=block) as load:
            with ThreadPoolExecutor(8) as pool:
                clients = [pool.submit(self.request, path) for _ in range(8)]
                try:
                    self.assertTrue(started.wait(2))
                    time.sleep(.15)
                    self.assertEqual(load.call_count, 1)
                    self.assertEqual(self.request("samples?view=page")["total"], 1)
                finally:
                    release.set()
                self.assertTrue(all(f.result() == {"shared": True} for f in clients))
            self.assertEqual(load.call_count, 1)
            self.request(path)
            self.assertEqual(load.call_count, 2)
            self.assertFalse(self.http.pending_reads)

    def test_saturated_request_pool_does_not_queue_interactive_read(self):
        slots = self.http.request_slots
        held = 0
        try:
            while slots.acquire(blocking=False):
                held += 1
            self.assertEqual(self.request("samples?view=page")["total"],1)
        finally:
            for _ in range(held):
                slots.release()

    def test_interrupted_read_clears_pending(self):
        with patch.object(server,"connect",side_effect=TimeoutError()):
            self.request("samples?view=page",status=503)
        self.assertFalse(self.http.pending_reads)
        self.assertEqual(self.request("samples?view=page")["total"],1)

    def test_usage_does_not_block_status(self):
        started, release = threading.Event(), threading.Event()
        self.job(models=(1,))
        self.sql("""INSERT INTO model_calls(kind,job_id,model_id,model_name,success,elapsed_ms,total_tokens)
                    VALUES('label',1,1,'test',true,105,19)""")
        self.conn.commit()
        original = model_usage.summary

        def slow(conn):
            started.set()
            release.wait(5)
            return original(conn)

        with patch.object(model_usage,"summary",side_effect=slow) as summary:
            try:
                with ThreadPoolExecutor(8) as clients:
                    pages = list(clients.map(self.request,["operations?view=live"]*8))
                self.assertTrue(started.wait(2))
                self.assertEqual(summary.call_count,1)
                for page in pages:
                    self.assertTrue(page["refreshing"])
                    self.assertIsNone(page["usage_age"])
                    self.assertEqual(page["tasks"][0]["done"],1)
            finally:
                release.set()
                for _ in range(250):
                    if not self.http.usage_refreshing:
                        break
                    time.sleep(.02)
        page = self.request("operations?view=live")
        self.assertFalse(page["refreshing"])
        self.assertFalse(page["usage_failed"])
        self.assertEqual(page["usage"], self.request("operations")["usage"])
        self.assertEqual(page["tasks"][0]["tokens"],19)
        del self.http.usage_snapshot

    def test_single_refresh_and_version_change(self):
        self.sql("UPDATE datasets SET origin='clean' WHERE id=2")
        self.conn.commit()
        def slow(conn):
            time.sleep(.12)
            return [{"id":2}]
        with patch.object(server,"list_clean_datasets",side_effect=slow) as load:
            with ThreadPoolExecutor(8) as clients:
                pages = list(clients.map(self.request,["clean/datasets?view=summary"]*8))
            self.assertEqual(load.call_count,1)
            self.assertTrue(all(page == [{"id":2}] for page in pages))
            self.sql("UPDATE datasets SET name='renamed' WHERE id=2")
            self.conn.commit()
            self.request("clean/datasets?view=summary")
            self.assertEqual(load.call_count,2)

    def test_clean_summary_can_serve_unchanged_snapshot_during_refresh(self):
        path = "clean/datasets?view=summary"
        self.sql("UPDATE datasets SET origin='clean' WHERE id=2")
        self.conn.commit()
        started, release = threading.Event(), threading.Event()

        def refresh(conn):
            started.set()
            release.wait(5)
            return [{"id":2, "remaining":3}]

        with patch.object(server,"list_clean_datasets",return_value=[{"id":2, "remaining":4}]):
            self.request(path)
        _, versions, rows = self.http.clean_list_cache
        self.http.clean_list_cache = time.monotonic()-4, versions, rows
        with patch.object(server,"list_clean_datasets", side_effect=refresh):
            with ThreadPoolExecutor(2) as clients:
                leader = clients.submit(self.request,path)
                try:
                    self.assertTrue(started.wait(2))
                    follower = clients.submit(self.request,path)
                    self.assertEqual(follower.result(timeout=1),rows)
                finally:
                    release.set()
                self.assertEqual(leader.result()[0]["remaining"],3)
        self.assertEqual(self.request(path)[0]["remaining"],3)

    def test_pool_timeout_and_timing(self):
        with patch.object(server,"connect",side_effect=TimeoutError()):
            self.request("samples",status=503)
        client = http.client.HTTPConnection(*self.http.server_address,timeout=5)
        try:
            client.request("GET","/api/samples?view=page")
            response = client.getresponse()
            self.assertEqual(response.status,200)
            self.assertRegex(response.getheader("Server-Timing"),r"pool;dur=[0-9.]+, app;dur=[0-9.]+")
            response.read()
        finally:
            client.close()

    def test_dashboard_caps_generation_history(self):
        self.sql("""INSERT INTO clean_jobs(dataset_id,name,status,created_at)
                    SELECT 2,'test',CASE WHEN i=1 THEN 'running' ELSE 'done' END,'now'
                    FROM generate_series(1,30) i""")
        self.conn.commit()
        self.http.snapshot = (time.monotonic(), {"queues":{}})
        try:
            with patch.object(server,"list_generation_jobs",side_effect=AssertionError("full list")):
                page = self.request("overview?view=dashboard")
            self.assertEqual((page["clean_jobs"],page["clean_running"]),(30,1))
            self.assertEqual(len(page["recent_clean_jobs"]),8)
            self.assertEqual(page["recent_clean_jobs"][0]["id"],1)
        finally:
            del self.http.snapshot
