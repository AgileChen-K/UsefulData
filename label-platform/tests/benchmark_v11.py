"""Run inside web with PYTHONPATH=tests:. python -B tests/benchmark_v11.py"""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
import json
from test_integrity import DatabaseCase

case = DatabaseCase()
try:
    DatabaseCase.setUpClass()
    case.setUp()
    case.sql("""INSERT INTO samples(dataset_id,dimension,prompt,response,input_label,created_at)
        SELECT 1,'01-politic',repeat('question',10)||n,repeat('answer',40),'L0','now'
        FROM generate_series(2,100001) n""")
    case.sql("""INSERT INTO results(job_id,sample_id,stage,label,status,created_at)
        SELECT 1,id,'input',CASE WHEN id%101=0 THEN 'L3' ELSE 'L0' END,
        CASE WHEN id%99=0 THEN 'failed' ELSE 'ok' END,'now' FROM samples WHERE id>1""".replace('%','%%'))
    case.sql("""INSERT INTO clean_jobs(dataset_id,name,status,created_at,prompt_snapshot_json)
        SELECT 1,'job-'||i,'done','now',json_build_object('text',repeat('x',8000))::text
        FROM generate_series(1,100) i""")
    case.sql("""INSERT INTO clean_items(job_id,dataset_id,record_id,kind,updated_at)
        SELECT (id-2)/1000+1,1,id,'pair','now' FROM samples WHERE id>1""")
    for table in ('samples','results','clean_jobs','clean_items'):
        case.sql('ANALYZE '+table)
    case.conn.commit()
    def fetch(path):
        start = perf_counter()
        payload = case.request(path)
        if path == "overview":
            assert payload["queues"]["failed"]["count"] == 1010
        return round(1000*(perf_counter()-start)), len(json.dumps(payload))
    for path in ('overview','clean/jobs?view=summary','samples?limit=20'):
        results = [fetch(path) for _ in range(3)]
        print(path,results,flush=True)
    with ThreadPoolExecutor(4) as pool:
        print('4 concurrent overview', list(pool.map(fetch,['overview']*4)),flush=True)
finally:
    case.doCleanups()
    DatabaseCase.doClassCleanups()
