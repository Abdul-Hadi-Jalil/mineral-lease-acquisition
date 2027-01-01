"""Full tract index run through the Message Batches API (half price, results within 24 h) – admin server.

Same prompts, images and answer files as read_tract_index.py (which is the one-request-at-a-time version used for
tests). Steps, all resumable:
  plan-classify  every page of every listed file -> <run>/jobs_classify.jsonl
  submit         send jobs of one phase in chunks (each batch kept under ~100 MB) -> <run>/batches_<phase>.json
  collect        when a batch has ended, write each answer as <run>/<file stem>/p<page>_cls.json or p<page>_r<k>.json
                 (errored / expired requests are listed in <run>/failed_<phase>.jsonl and can be submitted again)
  plan-read      from the classify answers: Arthur left half + following right half as a pair, everything else
                 alone, blank/cover pages skipped -> <run>/jobs_read.jsonl (2 reads per page)
  plan-read3     third read of the pages with disagreeing lines only (--from-run, --pages) -> read 3 jobs
  pack           all read answers -> <run>/answers.jsonl (for load_tract_index.py / resolve_read3.py)

Usage (venv /opt/deeds/venv):
  python batch_tract_index.py plan-classify --run full-20261230 --files files.tsv   # county, local pdf, s3_key
  python batch_tract_index.py submit  --run full-20261230 --phase classify
  python batch_tract_index.py collect --run full-20261230 --phase classify
  python batch_tract_index.py plan-read --run full-20261230
  python batch_tract_index.py submit  --run full-20261230 --phase read
  python batch_tract_index.py collect --run full-20261230 --phase read
  python batch_tract_index.py pack    --run full-20261230
"""
import argparse
import base64
import datetime as dt
import json
import pathlib
import sys

import anthropic
import pymupdf

sys.path.insert(0, "/opt/title")
sys.path.insert(0, "/opt/deeds")
from read_tract_index import (CLS_INSTRUCTIONS, CLS_SCHEMA, FIELDS, INSTRUCTIONS, PROMPT_VERSION,  # noqa: E402
                              SCHEMA, page_jpeg)
from summarize_deeds import api_key, cost  # noqa: E402

OUT = pathlib.Path("/var/lib/title/tract-index")
MODEL = "claude-opus-5-5"
CHUNK_BYTES = 20_000_000  # small server (about 1 GB of memory): keep each batch small
BATCH_DISCOUNT = 0.5


def jl_read(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()] if p.exists() else []


def jl_write(p, rows):
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def answer_path(run, job):
    stem = pathlib.Path(job["path"]).stem
    name = f"p{job['page']}_cls.json" if job["phase"] == "classify" else f"p{job['page']}_r{job['read']}.json"
    return OUT / run / stem / name


_DOC = {}


def open_doc(path):
    if path not in _DOC:
        _DOC.clear()  # one open PDF at a time
        _DOC[path] = pymupdf.open(path)
    return _DOC[path]


def params(job):
    doc = open_doc(job["path"])
    if job["phase"] == "classify":
        b, _ = page_jpeg(doc, job["page"], 0, long_side=1200)
        content = [{"type": "text", "text": f"Page {job['page']} of {pathlib.Path(job['path']).name}."},
                   {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                "data": base64.standard_b64encode(b).decode()}}]
        return {"model": MODEL, "max_tokens": 4000, "system": CLS_INSTRUCTIONS,
                "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": CLS_SCHEMA}},
                "messages": [{"role": "user", "content": content}]}, []
    pages = [(job["page"], job["turn"])] + ([(job["pair"], job["pair_turn"])] if job.get("pair") else [])
    label = (f"{job['county'].title()} County tract index, file {pathlib.Path(job['path']).name}, page {job['page']}"
             + (f" (left half) and page {job['pair']} (right half)" if job.get("pair") else "") + ".")
    content, sizes = [{"type": "text", "text": label}], []
    for n, turn in pages:
        b, size = page_jpeg(doc, n, turn)
        sizes.append({"page": n, "turned": turn, "pixels": size})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.standard_b64encode(b).decode()}})
    return {"model": MODEL, "max_tokens": 24000, "system": INSTRUCTIONS,
            "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            "messages": [{"role": "user", "content": content}]}, sizes


def plan_classify(a):
    jobs = []
    for line in open(a.files, encoding="utf-8"):
        if not line.strip():
            continue
        county, path, key = line.rstrip("\n").split("\t")
        for p in range(1, pymupdf.open(path).page_count + 1):
            jobs.append({"phase": "classify", "county": county, "path": path, "s3_key": key, "page": p})
    for i, j in enumerate(jobs):
        j["id"] = f"c{i}"
    (OUT / a.run).mkdir(parents=True, exist_ok=True)
    jl_write(OUT / a.run / "jobs_classify.jsonl", jobs)
    print(len(jobs), "classify jobs")


def plan_read(a):
    run = OUT / a.run
    cls = {}
    for j in jl_read(run / "jobs_classify.jsonl"):
        f = answer_path(a.run, j)
        if f.exists():
            cls[(j["path"], j["page"])] = (j, json.loads(f.read_text(encoding="utf-8"))["result"])
    missing = len(jl_read(run / "jobs_classify.jsonl")) - len(cls)
    jobs, used, skipped = [], set(), 0
    for (path, p), (j, r) in sorted(cls.items(), key=lambda x: (x[0][0], x[0][1])):
        if (path, p) in used:
            continue
        if r["half"] in ("cover or blank",) or (r["half"] == "other" and r["filled_lines"] == 0):
            skipped += 1
            continue
        job = {"phase": "read", "county": j["county"], "path": path, "s3_key": j["s3_key"], "page": p,
               "turn": r["turn_clockwise"]}
        nxt = cls.get((path, p + 1))
        if r["half"] == "left half" and nxt and nxt[1]["half"] == "right half":
            job.update(pair=p + 1, pair_turn=nxt[1]["turn_clockwise"])
            used.add((path, p + 1))
        elif r["half"] in ("left half", "right half"):
            job["note"] = f"unpaired {r['half']}"
        for k in (1, 2):
            jobs.append({**job, "read": k})
    for i, j in enumerate(jobs):
        j["id"] = f"r{i}"
    jl_write(run / "jobs_read.jsonl", jobs)
    pairs = sum(1 for j in jobs if j.get("pair")) // 2
    unpaired = sum(1 for j in jobs if j.get("note")) // 2
    print(f"{len(jobs)} read jobs ({len(jobs) // 2} pages/pairs: {pairs} Arthur pairs, {unpaired} unpaired halves); "
          f"{skipped} blank/cover pages skipped; {missing} pages without a classify answer")


def submit(a):
    run = OUT / a.run
    jobs = jl_read(run / (f"jobs_{a.phase}.jsonl" if not a.retry else f"failed_{a.phase}.jsonl"))
    bfile = run / f"batches_{a.phase}.json"
    batches = json.loads(bfile.read_text()) if bfile.exists() else []
    sent = {i for b in batches for i in b["ids"]} if not a.retry else set()
    todo = [j for j in jobs if j["id"] not in sent and not answer_path(a.run, j).exists()]
    if a.limit:
        todo = todo[:a.limit]
    print(len(todo), "requests to send", flush=True)
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    chunk, size = [], 0

    def flush():
        nonlocal chunk, size
        if not chunk:
            return
        b = client.messages.batches.create(requests=[{"custom_id": cid, "params": p} for cid, p in chunk])
        batches.append({"batch_id": b.id, "ids": [cid for cid, _ in chunk],
                        "sent_at": dt.datetime.now(dt.timezone.utc).isoformat()})
        bfile.write_text(json.dumps(batches, indent=1))
        print(f"batch {b.id}: {len(chunk)} requests, {size / 1e6:.0f} MB", flush=True)
        chunk, size = [], 0

    for j in todo:
        p, _ = params(j)
        n = sum(len(c["source"]["data"]) for c in p["messages"][0]["content"] if c["type"] == "image") + 20_000
        if size + n > CHUNK_BYTES:
            flush()
        chunk.append((j["id"], p))
        size += n
    flush()


def collect(a):
    run = OUT / a.run
    jobs = {j["id"]: j for j in jl_read(run / f"jobs_{a.phase}.jsonl")}
    batches = json.loads((run / f"batches_{a.phase}.json").read_text())
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    failed, wrote, waiting, spent = [], 0, 0, 0.0
    for b in batches:
        st = client.messages.batches.retrieve(b["batch_id"])
        if st.processing_status != "ended":
            waiting += 1
            print(f"{b['batch_id']}: {st.processing_status} {st.request_counts}", flush=True)
            continue
        for e in client.messages.batches.results(b["batch_id"]):
            j = jobs[e.custom_id]
            f = answer_path(a.run, j)
            if f.exists():
                continue
            if e.result.type != "succeeded" or e.result.message.stop_reason != "end_turn":
                failed.append({**j, "error": e.result.type if e.result.type != "succeeded"
                               else e.result.message.stop_reason})
                continue
            m = e.result.message
            result = json.loads(next(x.text for x in m.content if x.type == "text"))
            c = round(cost(MODEL, m.usage) * BATCH_DISCOUNT, 5)
            spent += c
            f.parent.mkdir(parents=True, exist_ok=True)
            rec = {"county": j["county"], "s3_key": j["s3_key"], "page": j["page"], "model": MODEL,
                   "served_by": m.model, "cost_usd": c, "batch_id": b["batch_id"], "result": result}
            if a.phase == "read":
                rec.update(pair_page=j.get("pair"), read=j["read"], effort="medium", prompt=PROMPT_VERSION,
                           fields=FIELDS, usage={"in": m.usage.input_tokens, "out": m.usage.output_tokens},
                           note=j.get("note"), read_at=dt.datetime.now(dt.timezone.utc).isoformat())
            f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            wrote += 1
    if failed:
        jl_write(run / f"failed_{a.phase}.jsonl", failed)
    done = sum(1 for j in jobs.values() if answer_path(a.run, j).exists())
    print(f"wrote {wrote} answers (${spent:.2f} this pass); {done}/{len(jobs)} done; "
          f"{len(failed)} failed; {waiting} batches still running")


def plan_read3(a):
    """Third read of only the pages that have lines where reads 1 and 2 disagree (list from the database:
    s3_key <tab> page). Same images and prompt as the full run; answers go to <run>/<file>/p<page>_r3.json."""
    want = {tuple(l.rstrip("\n").split("\t")) for l in open(a.pages, encoding="utf-8") if l.strip()}
    want = {(k, int(p)) for k, p in want}
    jobs = [{**j, "read": 3} for j in jl_read(OUT / a.from_run / "jobs_read.jsonl")
            if j["read"] == 1 and (j["s3_key"], j["page"]) in want]
    for i, j in enumerate(jobs):
        j["id"] = f"t{i}"
    (OUT / a.run).mkdir(parents=True, exist_ok=True)
    jl_write(OUT / a.run / "jobs_read.jsonl", jobs)
    print(f"{len(jobs)} third-read jobs of {len(want)} pages asked")


def pack(a):
    run = OUT / a.run
    rows = [json.loads(answer_path(a.run, j).read_text(encoding="utf-8"))
            for j in jl_read(run / "jobs_read.jsonl") if answer_path(a.run, j).exists()]
    jl_write(run / "answers.jsonl", rows)
    print(len(rows), "answers packed, total cost $%.2f" % sum(r["cost_usd"] for r in rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["plan-classify", "plan-read", "plan-read3", "submit", "collect", "pack"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--phase", choices=["classify", "read"])
    ap.add_argument("--files")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--retry", action="store_true")
    ap.add_argument("--from-run", help="plan-read3: the full run whose read jobs are repeated")
    ap.add_argument("--pages", help="plan-read3: file of s3_key <tab> page to read a third time")
    a = ap.parse_args()
    {"plan-classify": plan_classify, "plan-read": plan_read, "plan-read3": plan_read3, "submit": submit,
     "collect": collect, "pack": pack}[a.step](a)


if __name__ == "__main__":
    main()
