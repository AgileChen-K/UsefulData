"""Measure scope creation and queue writes, with no inference or external service."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from unittest.mock import patch

import db
import generate
import server
from stress_p1 import N, measured
from test_integrity import DatabaseCase


def run(case):
    sql = case.sql
    sql("UPDATE datasets SET origin='clean',clean_status='scanned' WHERE id=2")
    sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,missing_kind,source_status,created_at)
        SELECT 2,n,'01-politic','Town '||n,'response','ready','now' FROM generate_series(1,?) n""",(N,))
    sql("""INSERT INTO samples(dataset_id,dimension,prompt,created_at)
        SELECT 1,'01-politic','Town '||n,'now' FROM generate_series(2,?) n""",(N,))
    sql("ANALYZE clean_records")
    sql("ANALYZE samples")
    case.conn.commit()

    def label():
        conn = db.connect()
        try:
            job = dict(id=1,dataset_id=1,dimensions_json='["01-politic"]',stage='["input"]')
            server.prepare_job_scope(conn,job,rebuild_units=True)
            conn.commit()
        finally:
            conn.close()

    def generate_scope():
        conn = db.connect()
        try:
            assert generate.generation_targets(conn,2)["output"]==N
            with patch.object(generate,"start_generation_job"):
                result=generate.create_generation_job(conn,dict(dataset_id=2,model_ids=[1],gen_mode="output"))
            assert result["total"]==N
        finally:
            conn.close()

    with ThreadPoolExecutor(2) as pool:
        jobs=[pool.submit(measured,"label",label),pool.submit(measured,"generate",generate_scope)]
        times=[]
        while not all(job.done() for job in jobs):
            start=perf_counter()
            assert case.request("samples?view=page")["total"]==N
            times.append((perf_counter()-start)*1000)
            import time
            time.sleep(.2)
        for job in jobs:
            job.result()
    print("samples",len(times),"p95/max ms",round(sorted(times)[int(.95*len(times))],1),round(max(times),1),flush=True)
    for table in ("job_samples","job_units","clean_items"):
        assert sql("SELECT count(*) FROM "+table).fetchone()[0]==N
    sql("UPDATE clean_items SET status='ok' WHERE mod(record_id,2)=0")
    sql("ANALYZE clean_items")
    case.conn.commit()
    result=measured("recount",lambda:generate.generation_targets(case.conn,2))
    assert result==dict(auto=N//2,missing=N//2,input=0,output=N//2,todo=N//2),result


if __name__=="__main__":
    case=DatabaseCase()
    try:
        DatabaseCase.setUpClass()
        case.setUp()
        measured("verified",lambda:run(case))
    finally:
        case.doCleanups()
        DatabaseCase.doClassCleanups()
