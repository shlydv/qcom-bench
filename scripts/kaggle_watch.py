"""Poll a Kaggle kernel until a marker appears in its live log or it stops running.

    python scripts/kaggle_watch.py <owner/kernel> <log file> <max minutes> [marker ...]

Every 2 minutes: read the status, stream the live log for up to 40 s into <log file>, and exit when
the status is no longer RUNNING/QUEUED or any marker is in the log. Stops by itself after <max minutes>.
"""
import os, signal, subprocess, sys, time

K = os.path.expanduser("~/claude-work/career/repo-ideas/stateful-decisions/.venv/bin/kaggle")
kernel, log_path, max_min, markers = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4:]
end = time.time() + 60 * max_min


def status():
    try:
        p = subprocess.run([K, "kernels", "status", kernel], capture_output=True, text=True, timeout=60)
        return (p.stdout or p.stderr).strip().splitlines()[-1]
    except Exception as e:
        return f"status failed: {e}"


def grab_log():
    with open(log_path, "wb") as f:
        p = subprocess.Popen([K, "kernels", "logs", "-f", kernel], stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
        try:
            p.wait(timeout=40)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=10)
    return open(log_path, errors="replace").read()


def tail(text):
    keep = [l for l in text.splitlines() if any(k in l for k in ("===", "SMOKE", "HALT", "STAGE FAILED", "SKIPPED"))]
    return "\n".join(l[:220] for l in keep[-14:])


s = "?"
while time.time() < end:
    s = status()
    text = grab_log()
    hit = [m for m in markers if m in text]
    # only a final status ends the watch; a failed status call (network drop) is retried next round
    if hit or any(f"KernelWorkerStatus.{k}" in s for k in ("COMPLETE", "ERROR", "CANCEL")):
        print(time.strftime("%H:%M"), "STOP:", "marker " + str(hit) if hit else s)
        print(tail(text))
        sys.exit(0)
    time.sleep(120)
print(time.strftime("%H:%M"), f"gave up after {max_min:.0f} min; status: {s}")
print(tail(open(log_path, errors="replace").read()) if os.path.exists(log_path) else "")
