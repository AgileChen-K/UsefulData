from unittest.mock import patch

import data_worker
import generate
import review
from test_integrity import DatabaseCase


class LargeDataTests(DatabaseCase):
    def test_sample_cursors_and_filters(self):
        self.sql("""INSERT INTO samples(dataset_id,sample_key,dimension,prompt,response,created_at)
            SELECT 2,n,'01-politic','find me','reply','now' FROM generate_series(1,55) n""")
        self.sql("UPDATE samples SET removed=1 WHERE id IN (20,42)")
        self.conn.commit()
        base = "samples?dataset_id=2&q=find"
        first = self.request(base+"&view=page")
        self.assertIsNone(first["total"])
        self.assertEqual(self.request(base+"&view=count"),{"total":53})
        self.assertFalse(first["has_previous"])
        second = self.request(base+"&view=page&before_id="+str(first["items"][-1]["id"]))
        self.assertEqual(second["items"],self.request(base+"&offset=20")["items"])
        last = self.request(base+"&view=page&before_id="+str(second["items"][-1]["id"]))
        self.assertEqual(len(last["items"]),13)
        self.assertFalse(last["has_next"])
        back = self.request(base+"&view=page&after_id="+str(last["items"][0]["id"]))
        self.assertEqual(back,second)
        self.request(base+"&before_id=2&after_id=3",status=400)
        self.request(base+"&before_id=2&offset=1",status=400)

    def test_audit_across_batches_and_kept(self):
        self.sql("UPDATE datasets SET origin='clean' WHERE id=2")
        self.sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,response,created_at)
            SELECT 2,n,'01-politic','question '||n,'reply to the customer '||n,'now'
            FROM generate_series(1,1006) n""")
        self.sql("UPDATE clean_records SET prompt='QUESTION 1!', response='reply to the customer 1' WHERE id=1001")
        self.sql("UPDATE clean_records SET prompt='question 1' WHERE id=1002")
        self.sql("UPDATE clean_records SET response='reply to the customer 1' WHERE id=1003")
        self.sql("UPDATE clean_records SET response='question 1' WHERE id=1004")
        self.sql("UPDATE clean_records SET prompt='',response='' WHERE id=1005")
        self.sql("UPDATE clean_records SET review_status='excluded',prompt='' WHERE id=1006")
        tx = data_worker.TaskTransaction(self.conn)
        original = review.count_original_findings(tx,2)
        self.assertEqual((original["dup_prompt"],original["dup_response"],original["cross_role"]),(2,2,1))
        counts = review.run_quality_audit(tx,2,"now",cleanup=False)["counts"]
        self.assertEqual(counts,dict(dup_pair=1,dup_prompt=1,dup_response=1,cross_role=1,blank=1))
        self.assertEqual(self.sql("SELECT record_id FROM quality_findings WHERE finding_type='cross_role'").fetchone()[0],1)
        self.sql("UPDATE quality_findings SET status='kept'")
        self.sql("UPDATE clean_records SET prompt=? WHERE id=1002",("Question 1?",))
        self.assertEqual(review.run_quality_audit(tx,2,"now",cleanup=False)["counts"],{"dup_prompt":1})

    def test_generation_plan_and_enqueue(self):
        self.sql("UPDATE datasets SET origin='clean',clean_status='scanned' WHERE id=2")
        self.sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,response,missing_kind,source_status,created_at)
            SELECT 2,n,'01-politic','example question','example answer',
                (ARRAY['response','prompt','pair','','','prompt'])[n],'ready','now'
            FROM generate_series(1,6) n""")
        self.sql("UPDATE clean_records SET repair_kind='response' WHERE id=5")
        self.sql("""INSERT INTO clean_items(job_id,dataset_id,record_id,kind,status,updated_at)
                   VALUES(99,2,5,'response','ok','now'),(99,2,6,'prompt','ok','now')""")
        self.sql("""INSERT INTO quality_findings(dataset_id,record_id,finding_type,side,created_at)
            VALUES(2,4,'short','prompt','now'),(2,4,'short','response','now'),
                  (2,5,'short','response','now'),(2,6,'dup_prompt','prompt','now')""")
        self.conn.commit()
        self.assertEqual(generate.generation_targets(self.conn,2),
                         dict(auto=5,missing=3,input=1,output=1,todo=3))
        with patch.object(generate,"start_generation_job"):
            result = generate.create_generation_job(self.conn,dict(dataset_id=2,model_ids=[1],item_limit=4))
        self.assertEqual(result["total"],4)
        rows = self.sql("SELECT record_id FROM clean_items WHERE job_id=? ORDER BY id",(result["job_id"],)).fetchall()
        self.assertEqual([r[0] for r in rows],[2,4,1,5])
        self.assertEqual(self.sql("SELECT status FROM clean_items WHERE record_id=5 AND job_id=99").fetchone()[0],"superseded")

    def test_generation_dedup(self):
        self.sql("""INSERT INTO clean_records(dataset_id,prompt,response,created_at)
            VALUES(1,'One example','First answer','now')""")
        pools = generate.build_pools(self.conn,1)
        self.assertEqual(generate.accept_candidate("prompt","one-example!","",*pools),"duplicate text")
        self.assertEqual(generate.accept_candidate("response","","FIRST ANSWER",*pools),"duplicate text")
        self.assertFalse(generate.accept_candidate("pair","second example","second answer",*pools))
        self.assertTrue(generate.accept_candidate("pair","second example","third answer",*pools))
