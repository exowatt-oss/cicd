"""`mbs gc`: trim the local cache (~/.cache/mbs) to the newest recorded runs.

Run dirs live at <cache>/runs/<owner__repo>/<head12>; blobs at <cache>/cas/<sha[:2]>/<sha>. gc keeps the `keep`
newest run dirs per repo (newest file mtime in the dir: `mbs run` writes it, `mbs submit` re-seals token.json),
deletes the older ones, then deletes every CAS blob no kept run refers to. "Refers to" is conservative: any
64-hex string in a kept run's DAG (frontier-all.json.gz), raw records, summary or pipeline template. A run dir
without summary.json younger than a day is an `mbs run` in progress: it is kept and not counted, and blobs younger
than `min_age_s` are never deleted (the recorder may have just written them).
"""
import gzip
import os
import re
import shutil
import sys
import time

HEX64 = re.compile(rb"[0-9a-f]{64}")
REF_FILES = ("frontier-all.json.gz", "raw.json", "summary.json", "pipeline.json", "token.json")
IN_PROGRESS_S = 86400


def _newest_mtime(d):
    t = os.lstat(d).st_mtime
    for fn in os.listdir(d):
        try:
            t = max(t, os.lstat(os.path.join(d, fn)).st_mtime)
        except OSError:
            pass
    return t


def _du(path):
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            return os.lstat(path).st_size
        except OSError:
            return 0
    n = 0
    for dp, _dns, fns in os.walk(path):
        for fn in fns:
            try:
                n += os.lstat(os.path.join(dp, fn)).st_size
            except OSError:
                pass
    return n


def _refs(run_dir):
    out = set()
    for fn in REF_FILES:
        p = os.path.join(run_dir, fn)
        if not os.path.exists(p):
            continue
        with open(p, "rb") as f:
            b = f.read()
        if fn.endswith(".gz"):
            b = gzip.decompress(b)
        out.update(m.decode() for m in HEX64.findall(b))
    return out


def plan(cache, keep=2, min_age_s=3600.0, now=None):
    """What gc would do: {"runs_keep", "runs_delete", "blobs_delete": [(path, size)], "blobs_kept": int}."""
    now = time.time() if now is None else now
    runs_root = os.path.join(cache, "runs")
    keep_runs, del_runs = [], []
    if os.path.isdir(runs_root):
        for repo in sorted(os.listdir(runs_root)):
            rd = os.path.join(runs_root, repo)
            if not os.path.isdir(rd):
                continue
            done, busy = [], []
            for h in os.listdir(rd):
                d = os.path.join(rd, h)
                if not os.path.isdir(d) or os.path.islink(d):
                    continue
                t = _newest_mtime(d)
                if not os.path.exists(os.path.join(d, "summary.json")) and now - t < IN_PROGRESS_S:
                    busy.append(d)
                else:
                    done.append((t, d))
            done.sort(reverse=True)
            keep_runs += busy + [d for _, d in done[:keep]]
            del_runs += [d for _, d in done[keep:]]
    wanted = set()
    for d in keep_runs:
        wanted |= _refs(d)
    cas_root = os.path.join(cache, "cas")
    blobs, kept = [], 0
    if os.path.isdir(cas_root):
        for dp, _dns, fns in os.walk(cas_root):
            for fn in fns:
                p = os.path.join(dp, fn)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if fn in wanted or now - st.st_mtime < min_age_s:
                    kept += 1
                else:  # unreferenced blobs and stale `.tmp<pid>` leftovers of interrupted writes
                    blobs.append((p, st.st_size))
    return {"runs_keep": sorted(keep_runs), "runs_delete": sorted(del_runs), "blobs_delete": blobs,
            "blobs_kept": kept}


def gc(cache, keep=2, dry_run=False, min_age_s=3600.0, out=sys.stdout):
    """Apply (or with dry_run only report) plan(); returns the bytes freed (or that would be freed)."""
    p = plan(cache, keep=keep, min_age_s=min_age_s)
    run_bytes = sum(_du(d) for d in p["runs_delete"])
    blob_bytes = sum(n for _, n in p["blobs_delete"])
    verb = "would delete" if dry_run else "deleted"
    for d in p["runs_delete"]:
        out.write("mbs gc: %s run %s\n" % (verb, os.path.relpath(d, cache)))
        if not dry_run:
            shutil.rmtree(d, ignore_errors=True)
    if not dry_run:
        for path, _ in p["blobs_delete"]:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
    total = run_bytes + blob_bytes
    out.write("mbs gc: kept %d run(s) and %d blob(s); %s %d run(s) and %d blob(s); %s %d bytes (%.1f MB)\n" % (
        len(p["runs_keep"]), p["blobs_kept"], verb, len(p["runs_delete"]), len(p["blobs_delete"]),
        "would free" if dry_run else "freed", total, total / 1e6))
    return total
