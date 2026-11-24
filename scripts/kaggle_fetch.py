"""Fetch the output files of a Kaggle kernel that match a pattern, one at a time, each with a time limit.

    <kaggle venv python> scripts/kaggle_fetch.py <owner/kernel> <target dir> <regex> [max minutes]

The stock `kaggle kernels output` hangs for good when one file stalls. This lists the files, then streams
each one with a 60 s read timeout and up to 3 tries; a file already complete on disk is skipped, so the
command can be re-run. Stops by itself after <max minutes> (default 30).
"""
import os, re, sys, time

import requests
from kaggle.api.kaggle_api_extended import ApiListKernelSessionOutputRequest, KaggleApi

kernel, target, pattern = sys.argv[1], sys.argv[2], re.compile(sys.argv[3])
end = time.time() + 60 * float(sys.argv[4] if len(sys.argv) > 4 else 30)
owner, slug = kernel.split("/")
api = KaggleApi()
api.authenticate()

items, token = [], None
while True:
    with api.build_kaggle_client() as kaggle:
        req = ApiListKernelSessionOutputRequest()
        req.user_name, req.kernel_slug = owner, slug
        api._set_paging(req, 200, token)
        resp = kaggle.kernels.kernels_api_client.list_kernel_session_output(req)
    items += [f for f in (resp.files or []) if pattern.search(f.file_name)]
    token = resp.next_page_token
    if not token:
        break
print(f"{len(items)} files match", flush=True)

root = os.path.realpath(target)
done = failed = skipped = 0
for it in items:
    out = os.path.realpath(os.path.join(root, it.file_name))
    if not out.startswith(root + os.sep):
        print("skip (outside target):", it.file_name)
        continue
    if time.time() > end:
        print("time limit reached; re-run to continue")
        break
    os.makedirs(os.path.dirname(out), exist_ok=True)
    for attempt in range(3):
        try:
            r = requests.get(it.url, stream=True, timeout=(20, 60))
            r.raise_for_status()
            size = int(r.headers.get("Content-Length") or -1)
            if size >= 0 and os.path.exists(out) and os.path.getsize(out) == size:
                skipped += 1
                r.close()
                break
            tmp = out + ".part"
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            if size >= 0 and os.path.getsize(tmp) != size:
                raise IOError(f"short read {os.path.getsize(tmp)} of {size}")
            os.replace(tmp, out)
            done += 1
            break
        except Exception as e:
            print(f"try {attempt + 1} failed for {it.file_name}: {e}", flush=True)
            time.sleep(5)
    else:
        failed += 1
    time.sleep(0.5)
print(f"downloaded {done}, already there {skipped}, failed {failed}, of {len(items)}")
