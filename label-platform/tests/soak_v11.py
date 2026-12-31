"""Loopback HTTP soak. Uses the disposable DB and fake models from stress_v11."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from latency_histogram import Timings
import os
import random
import resource
import shutil
import threading
import time
from unittest.mock import patch

import db
import generate
import server
import stress_v11 as fixture
from test_integrity import DatabaseCase, DIM

case = fixture.case
clock = time.monotonic
USERS = int(os.getenv("SOAK_USERS","24"))
SECONDS = int(os.getenv("SOAK_SECONDS","600"))
STEP = int(os.getenv("SOAK_STEP_SECONDS", "0"))
if STEP and not (0 < STEP < SECONDS and USERS > 64):
    raise ValueError("阶梯负载需要超过 64 个客户端，且第一阶段短于总时长")
PATHS = ("overview?view=dashboard","samples?view=page","datasets","jobs?view=progress",
         "clean/jobs?view=summary","operations?view=live","clean/datasets?view=summary",
         "samples?view=page&before_id="+str(fixture.N//5))
LONG = SECONDS >= 300
if LONG:
    PATHS += ("samples?view=page&dataset_id=1&q=question",)
routes = {path: Timings() for path in PATHS}
stages = {users: Timings() for users in ([64,USERS] if STEP else [USERS])}
window = Timings()
total = Timings()
waits = Timings()
errors = Counter()
shared = Counter()
lock = threading.Lock()


def client(uid, gate):
    rng = random.Random(uid)
    gate.wait()
    if STEP and uid >= 64:
        time.sleep(max(0, deadline-SECONDS+STEP-clock()))
    burst = deadline-SECONDS+30
    if STEP and uid >= 64:
        burst += (STEP//30)*30
    seq = uid
    while clock() < deadline:
        path = PATHS[seq % len(PATHS)]
        start = clock()
        connection = http.client.HTTPConnection(*case.http.server_address, timeout=10)
        timing = None
        try:
            connection.request("GET","/api/"+path)
            response = connection.getresponse()
            timing = response.getheader("Server-Timing")
            result = json.load(response)
            assert response.status == 200 and timing
            if path.startswith("samples"):
                assert len(result["items"]) == 20
            if path.startswith("overview"):
                assert result["samples"] >= fixture.N and not result["snapshot_error"]
        except Exception as exc:
            with lock:
                errors[type(exc).__name__] += 1
                if sum(errors.values()) < 4:
                    print("failure",path,str(exc)[:160],flush=True)
        finally:
            connection.close()
        elapsed = (clock()-start)*1000
        stage = 64 if STEP and start < deadline-SECONDS+STEP else USERS
        with lock:
            if timing and timing.startswith("shared;"):
                shared[path] += 1
            for hist in (window, total, stages[stage], routes[path]):
                hist.add(elapsed)
            if elapsed > 250:
                print("slow",round(start-deadline+SECONDS,1),path,round(elapsed,1),timing,flush=True)
        seq += 1
        delay = rng.uniform(.25,.65)
        if LONG and clock()+delay >= burst:
            delay = max(0,burst-clock())
            burst += 30
        time.sleep(delay)


def load(repeat):
    global deadline, window
    gate = threading.Barrier(USERS+1)
    original = db.POOL.getconn
    def instrument(*args,**kwargs):
        start = clock()
        try:
            return original(*args,**kwargs)
        finally:
            elapsed = (clock()-start)*1000
            with lock:
                waits.add(elapsed)
    with patch.object(db.POOL,"getconn",instrument), ThreadPoolExecutor(USERS) as pool:
        futures = [pool.submit(client,i,gate) for i in range(USERS)]
        start = clock()
        deadline = start+SECONDS
        gate.wait()
        print("mixed started",case.http.server_port,flush=True)
        next_wave = 240
        for tick in range(60, SECONDS+60, 60):
            time.sleep(max(0,min(start+tick,deadline)-clock()))
            if tick >= SECONDS:
                for future in futures:
                    future.result()
            with lock:
                completed, window = window, Timings()
                print("window",min(tick,SECONDS),completed.stats(),
                      "rss MiB",round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),
                      "errors",dict(errors),flush=True)
            if LONG and tick >= next_wave and deadline-clock()>60:
                repeat()
                next_wave += 180
    if STEP:
        for stage,hist in stages.items():
            print("stage",stage,hist.stats(),flush=True)
    print("shared responses",sum(shared.values()),dict(shared),flush=True)
    print("n p50 p95 p99 p99.9 max over250 over500 ms",flush=True)
    for path in PATHS:
        print(path,routes[path].stats(),flush=True)
    print("all",total.stats(),"getconn",waits.stats(),"errors",dict(errors),flush=True)


def run():
    fixture.seed()
    print("seed",fixture.N,"users",USERS,"seconds",SECONDS,flush=True)
    if LONG:
        case.sql("""INSERT INTO model_calls(kind,job_id,model_id,model_name,success,elapsed_ms,total_tokens)
                    SELECT 'label',1,1,'mock',true,mod(n,3000),128 FROM generate_series(1,200000) n""")
        case.sql("ANALYZE model_calls")
        case.conn.commit()
    fixture.upload(fixture.N)
    fixture.data_worker.enqueue(case.conn,"scan","scan",2,rejected=0)
    def generate_reply(*args):
        if LONG:
            time.sleep(SECONDS*.85/75)
        return fixture.generate_response(*args)

    def label_reply(*args):
        if LONG:
            time.sleep(SECONDS*.85/200)
        return fixture.label_response(*args)

    with patch.object(generate,"call_generate_model",generate_reply), patch.object(server,"call_model",label_reply), ThreadPoolExecutor(2) as pool:
        job = case.request("jobs",dict(dataset_id=4,dimensions=[DIM],modes=["input"],model_ids=[1],workers=6))["job_id"]
        worker = pool.submit(fixture.workers)
        gen = pool.submit(generate.run_generation_job,1)
        waves = []
        def repeat():
            nonlocal worker
            if not worker.done():
                return
            worker.result()
            if shutil.disk_usage(__file__).free < 20 * 1024**3:
                print("skipping additional import: low disk",flush=True)
                return
            fixture.upload(100000)
            fixture.data_worker.enqueue(case.conn,"scan","scan",2,rejected=0)
            waves.append(100000)
            worker = pool.submit(fixture.workers)
            print("additional import/scan",len(waves),flush=True)
        load(repeat)
        worker.result(timeout=600)
        gen.result(timeout=600)
        limit = clock()+120
        while job in server.RUNNING and clock()<limit:
            time.sleep(.2)
    assert case.sql("SELECT count(*) FROM data_tasks WHERE status='done'").fetchone()[0]==2*(1+len(waves))
    assert case.sql("SELECT count(*) FROM clean_items WHERE status='ok' AND attempts=1").fetchone()[0]==2400
    assert case.sql("SELECT count(*) FROM results WHERE job_id=? AND status='ok'",(job,)).fetchone()[0]==1200
    visible = case.request("samples?limit=1")["total"]
    assert visible==2*fixture.N+31200+sum(waves)
    print("visible samples",visible,"additional waves",len(waves),flush=True)
    if LONG:
        assert case.request("operations?view=live")["usage"][0]["calls"]==200000
    assert not errors,errors
    print("verified",flush=True)


if __name__=="__main__":
    try:
        DatabaseCase.setUpClass()
        case.setUp()
        run()
    finally:
        while getattr(case,"http",None) and (getattr(case.http,"refreshing",False) or getattr(case.http,"usage_refreshing",False)):
            time.sleep(.1)
        case.doCleanups()
        DatabaseCase.doClassCleanups()
