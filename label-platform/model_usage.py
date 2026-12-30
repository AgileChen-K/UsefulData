"""Track physical inference requests, including retries. Do not persist bodies or headers."""
import json
import logging
import time
import urllib.request

from db import connect


def request_json(req, timeout, model, kind):
    start = time.monotonic()
    status = None
    usage = {}
    success = False
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            result = json.loads(resp.read().decode("utf-8"))
        usage = result.get("usage") or {}
        success = bool(result.get("choices"))
        return result
    except Exception as exc:
        status = getattr(exc, "code", status)
        raise
    finally:
        elapsed = round((time.monotonic() - start) * 1000)
        try:
            inputs = usage.get("prompt_tokens", usage.get("input_tokens"))
            outputs = usage.get("completion_tokens", usage.get("output_tokens"))
            total = usage.get("total_tokens")
            if total is None and inputs is not None and outputs is not None:
                total = int(inputs) + int(outputs)
            conn = connect()
            try:
                conn.execute("""INSERT INTO model_calls(kind,job_id,model_id,model_name,success,
                                http_status,elapsed_ms,input_tokens,output_tokens,total_tokens)
                                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                             (kind, model.get("_job_id"), model.get("id"), model["name"], success,
                              status, elapsed, inputs, outputs, total))
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logging.warning("模型调用计量写入失败，模型 ID %s", model.get("id"))


def summary(conn):
    return conn.execute("""SELECT kind,model_id,model_name,count(*) calls,
        count(*) FILTER(WHERE NOT success) failed,count(*) FILTER(WHERE total_tokens IS NULL) missing,
        sum(input_tokens)::bigint inputs,sum(output_tokens)::bigint outputs,sum(total_tokens)::bigint tokens,
        round(avg(elapsed_ms))::int mean_ms,
        percentile_disc(0.95) WITHIN GROUP(ORDER BY elapsed_ms) p95_ms
        FROM model_calls WHERE created_at>=now()-interval '24 hours'
        GROUP BY kind,model_id,model_name ORDER BY calls DESC""").fetchall()
