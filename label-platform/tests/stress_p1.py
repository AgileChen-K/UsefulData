"""Run inside the Web container with PYTHONPATH=tests:. in a disposable database."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
import resource

import data_worker
import generate
import review
from test_integrity import DatabaseCase

N = 1_000_000


def measured(name, operation):
    start = perf_counter()
    value = operation()
    print(name, round(perf_counter()-start, 3), "s, peak process RSS",
          round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1), "MiB", flush=True)
    return value


def run(case):
    sql = case.sql
    sql("UPDATE datasets SET origin='clean',clean_status='imported' WHERE id=2")
    sql("""INSERT INTO clean_records(dataset_id,sample_key,dimension,prompt,response,created_at)
        SELECT 2,n,'01-politic','Tell me about town '||mod(n,?),
        'The town is known for its historic buildings '||mod(n,?),'now'
        FROM generate_series(1,?) n""",(N-1,N-1,N))
    sql("ANALYZE clean_records")
    case.conn.commit()
    audit = measured("audit",lambda: review.run_quality_audit(
        data_worker.TaskTransaction(case.conn),2,"now",cleanup=False))
    assert audit["counts"] == {"dup_pair":1},audit["counts"]
    assert sql("SELECT record_id FROM quality_findings").fetchone()[0]==N
    case.conn.commit()
    pools = measured("generation dedup",lambda:generate.build_pools(case.conn,2))
    assert tuple(map(len,pools))==(N-1,N-1)
    del pools
    print("preparing samples",flush=True)
    sql("""INSERT INTO samples(dataset_id,dimension,sample_key,prompt,response,created_at)
         SELECT 2,dimension,sample_key,prompt,response,'now' FROM clean_records ORDER BY id""")
    sql("ANALYZE samples")
    case.conn.commit()
    offset = measured("offset 900000",lambda:case.request("samples?offset=900000"))
    anchor = offset["items"][0]["id"]+1
    uri = f"samples?view=page&before_id={anchor}"
    cursor = measured("cursor 900000",lambda:case.request(uri))
    assert cursor["items"]==offset["items"]
    assert case.request("samples?view=count&q=buildings")["total"]==N
    paths = [uri,"samples?view=page&q=buildings","samples?view=page&q=999999",
             "samples?view=page&dataset_id=2&dimension=01-politic"]
    def fetch(path):
        start = perf_counter()
        result = case.request(path)
        assert result["items"]
        return round((perf_counter()-start)*1000,1)
    with ThreadPoolExecutor(8) as clients:
        rounds = [list(clients.map(fetch,paths*2)) for _ in range(20)]
    for i,path in enumerate(paths):
        times = sorted(t for row in rounds for t in row[i::len(paths)])
        print(path,len(times),"p50/p95/max ms",times[19],times[37],times[-1],flush=True)


if __name__=="__main__":
    case=DatabaseCase()
    try:
        DatabaseCase.setUpClass()
        case.setUp()
        measured("verified",lambda:run(case))
    finally:
        case.doCleanups()
        DatabaseCase.doClassCleanups()
