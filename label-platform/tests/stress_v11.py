"""Opt-in. Run inside web with PYTHONPATH=tests:. and a disposable DatabaseCase."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
import os
from pathlib import Path
import re
import time
from unittest.mock import patch

import subprocess
import sys
import db
import data_worker
import generate
import server
from test_integrity import DatabaseCase, DIM

N = int(os.getenv("STRESS_ROWS", "1000000"))
case = DatabaseCase()
clock = time.monotonic


def upload(n):
    path = server.DATA / "load.csv"
    with path.open("w") as f:
        f.write("id,dimension,prompt,response,input_label\n")
        for i in range(n):
            f.write(f"{i},{DIM},Describe the seasons {i},There are four seasons each year {i},L0\n")
    client = http.client.HTTPConnection(*case.http.server_address, timeout=60)
    try:
        with path.open("rb") as f:
            client.request("POST", "/api/samples/import", f, {"Content-Length": str(path.stat().st_size)})
            return json.load(client.getresponse())["import_id"]
    finally:
        client.close()


def generate_response(model, system, user, *args):
    time.sleep(.22)
    return json.dumps([dict(id=i, text="The weather changes over the course of the year in region "+i)
                       for i in re.findall(r"^ID: (.+)$", user, re.M)]), {}


def label_response(*args):
    time.sleep(.09)
    return "label: L1"


def seed():
    sql = case.sql
    sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,input_label,created_at)
           SELECT 1,'01-politic',repeat('question',10)||n,repeat('answer',40),'L0','now'
           FROM generate_series(2,?) n""",(N,))
    sql("""INSERT INTO results(job_id,sample_id,stage,label,status,created_at)
           SELECT 999,id,'input','L0',CASE WHEN mod(id,99)=0 THEN 'failed' ELSE 'ok' END,'now'
           FROM samples""")
    sql("UPDATE datasets SET origin='clean',clean_status='imported' WHERE id=2")
    sql("""INSERT INTO datasets(name,created_at,origin) VALUES('generate','now','clean'),('label','now','label')""")
    sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,response,created_at)
           SELECT 2,n,'01-politic','Tell me about the weather in town '||n,
           'It is sunny in the afternoon in this region '||n,'now' FROM generate_series(1,30000) n""")
    sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,created_at)
           SELECT 3,n,'01-politic','Weather '||n,'now' FROM generate_series(1,2400) n""")
    sql("""INSERT INTO clean_jobs(dataset_id,name,status,model_ids_json,created_at,batch_size,
           max_concurrency,workers_per_model,schedule_mode) VALUES(3,'generate','queued','[1,2]','now',8,4,2,'parallel')""")
    sql("""INSERT INTO clean_items(job_id,dataset_id,record_id,sample_key,kind,updated_at)
           SELECT 1,3,id,sample_key,'response','now' FROM clean_records WHERE dataset_id=3""")
    sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,created_at)
           SELECT 4,'01-politic','question '||n,'answer','now' FROM generate_series(1,1200) n""")
    for table in ('samples','results','clean_records','clean_items'):
        sql('ANALYZE '+table)
    case.conn.commit()


def workers():
    script = """import db,sys,data_worker
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
db.CONFIG_PATH = Path(sys.argv[1])
assert db.load_config()['dbname'].startswith('test_label_')
with ThreadPoolExecutor(2) as pool:
    assert all(pool.map(lambda _: data_worker.work_once(), range(2)))
"""
    subprocess.run([sys.executable,"-B","-c",script,str(db.CONFIG_PATH)],check=True,timeout=600)


def run():
    start = clock()
    seed()
    print("seed", N, round(clock()-start), flush=True)
    imp = upload(N)
    scan = data_worker.enqueue(case.conn,"scan","scan",2,rejected=0)
    paths = ["overview?view=dashboard","samples?limit=20","datasets","jobs?view=progress",
             "clean/jobs?view=summary","operations","clean/datasets?view=summary"]
    times = defaultdict(list)

    def fetch(path):
        t = clock()
        case.request(path)
        return (clock()-t)*1000

    with patch.object(generate,"call_generate_model",generate_response), patch.object(server,"call_model",label_response), ThreadPoolExecutor(12) as pool:
        job = case.request("jobs",dict(dataset_id=4,dimensions=[DIM],modes=["input"],model_ids=[1],workers=6))["job_id"]
        start = clock()
        tasks = [pool.submit(workers)]
        tasks.append(pool.submit(generate.run_generation_job,1))
        print("mixed started",case.http.server_port,flush=True)
        while not any(t.done() for t in tasks) and job in server.RUNNING:
            result = list(pool.map(fetch,paths))
            active = case.sql("""SELECT (SELECT count(*) FROM task_progress p JOIN data_tasks t ON t.id=p.task_id WHERE attempt=1 AND status='queued')=2
                      AND (SELECT status='running' FROM clean_jobs WHERE id=1)
                      AND (SELECT status='running' FROM jobs WHERE id=?)""",(job,)).fetchone()[0]
            case.conn.commit()
            if times and not active:
                break
            if active and not any(t.done() for t in tasks):
                for path, ms in zip(paths,result):
                    times[path].append(ms)
            time.sleep(.075)
        print("overlap seconds",round(clock()-start,2),flush=True)
        for path, values in times.items():
            print(path,len(values),"p50/p95/p99/max ms",*[round(sorted(values)[math.ceil(q*len(values))-1],1)
                  for q in (.5,.95,.99,1)],flush=True)
        tail = []
        while not tasks[0].done():
            tail.append(fetch("samples?limit=20"))
            time.sleep(.35)
        if tail:
            print("remaining import sample page",len(tail),"p95/max ms",round(sorted(tail)[math.ceil(.95*len(tail))-1],1),round(max(tail),1),flush=True)
        for t in tasks:
            t.result(timeout=600)
        while job in server.RUNNING:
            if clock()-start>600:
                raise TimeoutError("label")
            time.sleep(.2)
    for table in ("jobs","clean_jobs","data_tasks"):
        print(table,case.sql("SELECT id,status,"+("error,attempt" if table=="data_tasks" else "total,done,failed,note")+
              " FROM "+table+(" JOIN task_progress ON id=task_id" if table=="data_tasks" else "")).fetchall(),flush=True)
    assert case.sql("SELECT count(*) FROM clean_attempts WHERE status='ok'").fetchone()[0]==2400
    assert case.sql("SELECT count(*) FROM data_tasks t JOIN task_progress p ON t.id=p.task_id WHERE p.attempt=1").fetchone()[0]==2
    assert len(times)==len(paths) and min(map(len,times.values()))>=10
    assert case.sql("SELECT count(*) FROM data_tasks WHERE status='done'").fetchone()[0]==2
    assert case.sql("SELECT count(*) FROM clean_items WHERE status='ok' AND attempts=1").fetchone()[0]==2400
    assert case.sql("SELECT count(DISTINCT sample_id) FROM results WHERE job_id=? AND status='ok'",(job,)).fetchone()[0]==1200
    assert case.sql("SELECT count(*) FROM samples WHERE dataset_id=2").fetchone()[0]==30000
    assert case.sql("SELECT count(DISTINCT sample_key) FROM samples WHERE dataset_id=(SELECT (result->>'dataset_id')::int FROM data_tasks WHERE id=?)",(imp,)).fetchone()[0]==N
    assert case.request("samples?limit=1")["total"]==2*N+31200
    print("verified",round(clock()-start,2),flush=True)


if __name__ == "__main__":
    try:
        DatabaseCase.setUpClass()
        case.setUp()
        run()
    finally:
        case.doCleanups()
        DatabaseCase.doClassCleanups()
