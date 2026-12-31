"""Run from label-platform on the Compose host with Firefox."""
import os
import subprocess
import browser_stress as browser

seconds = int(os.getenv("SOAK_SECONDS","600"))
users = int(os.getenv("SOAK_USERS","24"))
browser.compose = ["docker","compose","exec","-T","-e","PYTHONPATH=tests:.","web"]
cmd = browser.compose[:-1]+["-e",f"SOAK_USERS={users}","-e",f"SOAK_SECONDS={seconds}",
                            "-e","SOAK_STEP_SECONDS="+os.getenv("SOAK_STEP_SECONDS","0"),
                            "web","python","-Bu","tests/soak_v11.py"]
runner = subprocess.Popen(cmd,stdout=subprocess.PIPE,text=True)
checks = 0
failures = []
for line in runner.stdout:
    print(line.strip(),flush=True)
    if line.startswith("mixed started"):
        port = line.split()[-1]
    elif not (line.startswith("window ") and int(line.split()[1]) < seconds-30):
        continue
    browser.done.clear()
    try:
        browser.browse(port)
        checks += 1
    except Exception as exc:
        failures.append(str(exc))
        print("Browser failure",repr(exc),flush=True)
assert runner.wait()==0 and checks and not failures,failures
print("browser checks",checks,flush=True)
