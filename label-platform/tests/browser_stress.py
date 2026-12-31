"""Host side. Run from label-platform with Firefox and Compose installed."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import tempfile
import threading
from urllib.parse import unquote

# Keep the isolated server on container loopback. Only relay GETs for these pages.
bridge = """
import http.client, sys
for path in sys.stdin:
    c = http.client.HTTPConnection("127.0.0.1",int(sys.argv[1]),timeout=10)
    c.request("GET",path.strip())
    r=c.getresponse()
    b=r.read()
    print(r.status,len(b),r.getheader("Content-Type"),flush=True)
    sys.stdout.buffer.write(b)
    sys.stdout.flush()
    c.close()
"""
js = r"""<script>
(async () => {
  const pause = ms => new Promise(r=>setTimeout(r,ms));
  const times = {};
  async function ready(selector){
    for(let i=0;i<500;i++){
      if(document.querySelector(selector) && !rendering) return;
      await pause(10);
    }
    throw Error("timeout " + selector);
  }
  try {
    await ready("#o-import");
    const start=performance.now();
    let previous=start, worst=0, stalls=0;
    function frame(now) {
      const gap=now-previous;
      previous=now;
      worst=Math.max(worst,gap);
      if (gap>100) stalls++;
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
    for(let i=0;i<12;i++){
      for(const [page, selector] of [["samples","#s-check"],["cleanData","#c-new"],["operations","#refresh-operations"],["overview","#o-import"]]){
        const t=performance.now();
        setPage(page);
        await ready(selector);
        await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
        (times[page]??=[]).push(Math.round(performance.now()-t));
      }
    }
    times.maxFrameGap=Math.round(worst);
    times.frameGapsOver100=stalls;
    times.duration=Math.round(performance.now()-start);
    setPage("samples");
    await ready("#s-next");
    const first = () => document.querySelector("#samples [data-sample]")?.dataset.sample;
    const initial = first();
    document.querySelector("#s-next").click();
    await ready("#s-prev");
    if (!first() || initial===first()) throw Error("sample forward");
    document.querySelector("#s-prev").click();
    await ready("#s-next");
    if (initial!==first()) throw Error("sample backward");
    const search = document.querySelector("#s-q");
    search.value="question";
    search.dispatchEvent(new Event("change"));
    await ready("#sample-count");
    for(let i=0;i<500 && document.querySelector("#sample-count").textContent.includes("统计");i++) await pause(10);
    if (!/\d/.test(document.querySelector("#sample-count").textContent)) throw Error("filtered count");
    times.paging="ok";
    await fetch("/result?"+encodeURIComponent(JSON.stringify(times)));
  } catch(e) {await fetch("/result?"+encodeURIComponent(JSON.stringify({error:String(e)})))}
})();
</script>"""
lock = threading.Lock()
done = threading.Event()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/result":
            self.server.result = json.loads(unquote(query))
            done.set()
            self.send_response(204)
            self.end_headers()
            return
        if path not in ("/","/api/server-info","/api/dimensions","/api/overview","/api/datasets",
                        "/api/samples","/api/operations","/api/clean/datasets","/api/jobs","/api/clean/jobs") and not path.startswith("/static/"):
            return self.send_error(404)
        with lock:
            relay.stdin.write((self.path+"\n").encode())
            relay.stdin.flush()
            status,n,mime = relay.stdout.readline().decode().strip().split(" ",2)
            body = relay.stdout.read(int(n))
        if path=="/":
            body=body.replace(b"</body>",js.encode()+b"</body>")
        self.send_response(int(status))
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def browse(port):
    global relay
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1",0),Handler) as srv:
        relay = subprocess.Popen(compose+["python","-Bu","-c",bridge,port],
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        proc = subprocess.Popen(["firefox","--headless","--no-remote","--profile",tmp,
                                 f"http://127.0.0.1:{srv.server_port}/"],
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            assert done.wait(35),"Firefox timeout"
            print("Firefox ms",srv.result,flush=True)
            assert "error" not in srv.result
        finally:
            proc.terminate()
            proc.wait(timeout=8)
            relay.stdin.close()
            relay.wait(timeout=15)
            srv.shutdown()


if __name__=="__main__":
    compose = ["docker","compose","exec","-T","-e","PYTHONPATH=tests:.","web"]
    runner = subprocess.Popen(compose[:-1]+["-e","STRESS_ROWS="+os.getenv("STRESS_ROWS","1000000"),"web","python","-Bu","tests/stress_v11.py"],stdout=subprocess.PIPE,text=True)
    passed = False
    for line in runner.stdout:
        print(line.strip(),flush=True)
        if line.startswith("mixed started"):
            try:
                browse(line.split()[-1])
                passed = True
            except Exception as exc:
                print("Browser failed",repr(exc),flush=True)
    assert runner.wait()==0 and passed
