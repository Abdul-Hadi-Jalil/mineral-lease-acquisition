"""Arthur oil and gas books 4 and 5 -> one AI summary per recorded document (Message Batches API) – admin server.

The books are scans of whole courthouse books: documents follow each other page after page, so first every page
gets a quick look (does a new document start here, what kind, which recording stamp), then the pages are grouped
into documents and each document is read once with the same questions as the Keith leases (summarize_leases.py),
plus its land as clean section/township/range lines for the map.

Steps, all resumable (same batch machinery as batch_tract_index.py):
  plan-pages  every page of each book                    -> <run>/jobs_pages.jsonl
  submit      --phase pages|docs                         -> <run>/batches_<phase>.json
  collect     --phase pages|docs                         -> <run>/<book>/p<page>_pg.json, d<first page>_doc.json
  plan-docs   group pages into documents                 -> <run>/jobs_docs.jsonl
  pack        all document answers                       -> <run>/documents.jsonl (for load_og_books.py)

Usage (venv /opt/deeds/venv):
  python og_books.py plan-pages --run og-20261231 --files books.tsv     # book number, local pdf, s3_key
  python og_books.py submit --run og-20261231 --phase pages [--limit N]
  python og_books.py collect --run og-20261231 --phase pages
  python og_books.py plan-docs --run og-20261231 [--first N]             # --first: only the first N documents
  python og_books.py submit --run og-20261231 --phase docs
  python og_books.py collect --run og-20261231 --phase docs
  python og_books.py pack --run og-20261231
"""
import argparse
import base64
import copy
import datetime as dt
import json
import pathlib
import sys

import anthropic
import pymupdf

sys.path.insert(0, "/opt/title")
sys.path.insert(0, "/opt/deeds")
from read_tract_index import page_jpeg  # noqa: E402
from summarize_deeds import api_key, cost  # noqa: E402
from summarize_leases import INSTRUCTIONS as LEASE_INSTRUCTIONS, SCHEMA as LEASE_SCHEMA  # noqa: E402

OUT = pathlib.Path("/var/lib/title/og-books")
BOOKNAME = {"og": "Oil and Gas Book", "deed": "Deed Book"}
MODEL = "claude-opus-5-5"
CHUNK_BYTES = 20_000_000
BATCH_DISCOUNT = 0.5
MAX_DOC_PAGES = 12
PROMPT_VERSION = "og-book-v1"
S = {"type": "string"}

KINDS = LEASE_SCHEMA["properties"]["document_kind"]["enum"]
DEED_KINDS_PG = ["Warranty deed", "Quitclaim deed", "Mineral deed", "Royalty deed", "Personal representative / "
                 "distribution deed", "Trustee / sheriff / referee deed", "Correction deed", "Patent",
                 "Lease (surface)", "Easement / right of way", "Mortgage / deed of trust", "Release / satisfaction",
                 "Affidavit", "Court decree / probate"]
PAGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["turn_clockwise", "book_page_number", "starts_new_document", "document_kind", "heading",
                 "recording_stamp", "blank"],
    "properties": {
        "turn_clockwise": {"type": "integer", "enum": [0, 90, 180, 270]},
        "book_page_number": S,
        "starts_new_document": {"type": "boolean"},
        "document_kind": {"type": "string", "enum": KINDS + [k for k in DEED_KINDS_PG if k not in KINDS]
                          + ["Continuation", "Book index or cover"]},
        "heading": S,
        "recording_stamp": {"type": "object", "additionalProperties": False,
                            "required": ["book", "page", "filed_date"],
                            "properties": {"book": S, "page": S, "filed_date": S}},
        "blank": {"type": "boolean"},
    },
}
PAGE_INSTRUCTIONS = """You look at one page of a scanned county record book (Arthur County, Nebraska). \
Documents follow each other: a document is often 1-4 pages (form, exhibits, acknowledgment page with the \
recording stamp). Answer about THIS page only:
- turn_clockwise: degrees to turn the image so the text reads upright (0 if already upright).
- book_page_number: the page number written or stamped on the page (often top right), "" if none.
- starts_new_document: true if this page is the first page of a new recorded document (a new form or title at the \
top, e.g. "OIL AND GAS LEASE", "RELEASE", "ASSIGNMENT"); false if it continues the previous page (exhibit, \
signature or acknowledgment page, second page of the form).
- document_kind: the kind of the document this page belongs to as far as you can tell; "Continuation" if it is a \
continuation page and the kind is not visible; "Book index or cover" for index, cover or title pages of the book.
- heading: the main title on the page in a few words, "" if none.
- recording_stamp: the county filing stamp if one is on this page (book, page or pages, date filed), else "".
- blank: true if the page is empty or almost empty.
Never copy tax ID, social security or bank account numbers."""

LEGAL = {"type": "array", "items": {
    "type": "object", "additionalProperties": False,
    "required": ["section", "township", "range", "quarters", "county", "raw_line"],
    "properties": {"section": S, "township": S, "range": S, "quarters": S, "county": S, "raw_line": S}}}
DOC_SCHEMA = copy.deepcopy(LEASE_SCHEMA)
DOC_SCHEMA["properties"].pop("legal_matches_index")
DOC_SCHEMA["required"].remove("legal_matches_index")
DOC_SCHEMA["properties"]["legal_lines"] = LEGAL
DOC_SCHEMA["properties"]["recording"] = PAGE_SCHEMA["properties"]["recording_stamp"]
DOC_SCHEMA["properties"]["filing_date_iso"] = S
DOC_SCHEMA["properties"]["lease_date_iso"] = S
DOC_SCHEMA["properties"]["document_complete"] = {"type": "string", "enum": ["Yes", "Starts later", "Continues after",
                                                                            "Two or more documents", "Unclear"]}
DOC_SCHEMA["required"] += ["legal_lines", "recording", "filing_date_iso", "lease_date_iso", "document_complete"]

DOC_INSTRUCTIONS = LEASE_INSTRUCTIONS.split("- legal_matches_index:")[0] + """\
- summary: 2-4 plain-English sentences: what the document is, who to whom, which land, the key terms or what \
happens to the lease.
- needs_review true (with review_reason) when the scan is hard to read, important terms are unclear, or the pages \
do not look like exactly one complete document.

This document comes from a scanned Arthur County, Nebraska oil and gas record BOOK, so there is no county index to \
compare with. Extra answers:
- legal_lines: one entry per section of land in the document. section as a number ("19"), township and range as \
numbers only ("17" for T17N, "38" for R38W; all Arthur County land is north and west), quarters in the form \
"NE 1/4", "SW 1/4 NE 1/4", "N 1/2" ("" for the whole section; write "PT" + the description when only part of a \
quarter), county as written, raw_line the land as written.
- recording: the county filing stamp (book, page or pages, date filed) as written.
- filing_date_iso and lease_date_iso: those dates as YYYY-MM-DD when they can be read, else "".
- document_complete: "Yes" if the pages are exactly one document; "Starts later" if the first page belongs to the \
previous document; "Continues after" if the document is cut off; "Two or more documents" if more than one \
document is in the pages; else "Unclear"."""


DEED_KINDS = ["Warranty deed", "Quitclaim deed", "Mineral deed", "Royalty deed", "Personal representative / "
              "distribution deed", "Trustee / sheriff / referee deed", "Correction deed", "Patent", "Lease (surface)",
              "Easement / right of way", "Mortgage / deed of trust", "Release / satisfaction", "Affidavit",
              "Court decree / probate", "Other"]
RES = {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["kept_by", "share", "what", "raw_text"],
    "properties": {"kept_by": S, "share": S, "what": S, "raw_text": S}}}
DEED_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "document_kind", "grantors", "grantees", "consideration", "instrument_date_iso",
                 "filing_date_iso", "recording", "legal_lines", "conveys", "mineral_share_conveyed",
                 "reservations", "subject_to", "refers_to", "document_complete", "readability", "needs_review",
                 "review_reason"],
    "properties": {
        "summary": S, "document_kind": {"type": "string", "enum": DEED_KINDS}, "grantors": S, "grantees": S,
        "consideration": S, "instrument_date_iso": S, "filing_date_iso": S,
        "recording": PAGE_SCHEMA["properties"]["recording_stamp"], "legal_lines": LEGAL,
        "conveys": {"type": "string", "enum": ["Surface and minerals", "Surface only (minerals kept or excepted)",
                                               "Minerals only", "Royalty only", "Part of the minerals",
                                               "Not a conveyance", "Unclear"]},
        "mineral_share_conveyed": S, "reservations": RES, "subject_to": S, "refers_to": S,
        "document_complete": DOC_SCHEMA["properties"]["document_complete"],
        "readability": {"type": "string", "enum": ["Clear", "Partly unreadable", "Unreadable"]},
        "needs_review": {"type": "boolean"}, "review_reason": S}}
DEED_INSTRUCTIONS = """You are reading one scanned document from an Arthur County, Nebraska DEED record book, for a \
company that builds mineral title runsheets: who owned the MINERALS under each section, and how each owner's share \
passed on.
Rules:
- Use only what is written. Never guess. Unreadable parts: "[unreadable]". "" when not stated or not applicable.
- Never copy tax ID, social security or bank account numbers.
- grantors / grantees: names as written, all of them, separated by "; " (include "husband and wife", "a single \
person", trustee or personal representative capacity as written).
- instrument_date_iso / filing_date_iso: YYYY-MM-DD when readable, else "". recording: the county filing stamp.
- legal_lines: one entry per section: section as a number, township and range numbers only ("17" for T17N, "38" \
for R38W), quarters as "NE 1/4", "SW 1/4 NE 1/4", "N 1/2", "Lots 1, 2" ("" for the whole section; "PT " + the \
description when only part of a quarter), county as written, raw_line as written.
- conveys: what the grantee receives. "Surface only (minerals kept or excepted)" when the deed reserves or \
excepts all minerals; "Part of the minerals" when only a share of the minerals is reserved/excepted and the rest \
passes; "Minerals only" for a mineral deed of the whole mineral interest held; "Not a conveyance" for mortgages, \
releases, affidavits, easements and similar.
- mineral_share_conveyed: the share of the minerals the grantee receives as written (e.g. "all", "1/2", \
"1/2 of grantor's 1/4"), "" if not a conveyance.
- reservations: every mineral, oil and gas or royalty reservation or exception made BY THIS DOCUMENT: kept_by \
(normally the grantors), share, what (minerals / oil, gas and other minerals / royalty / term of years), raw_text \
(the clause, shortened). Earlier reservations this deed only mentions go to subject_to.
- subject_to: earlier reservations, leases or easements the deed says the land is subject to, in short.
- refers_to: for corrections, releases or decrees: which earlier document (book/page, date, parties).
- document_complete: "Yes" if the pages are exactly one document; "Starts later" if the first page belongs to the \
previous document; "Continues after" if cut off; "Two or more documents"; else "Unclear".
- summary: 2-4 plain sentences: kind, who to whom, which land, what happened to the minerals.
- needs_review true (with review_reason) when hard to read, the mineral wording is unclear, or the pages are not \
exactly one document."""


def jl_read(p):
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def jl_write(p, rows):
    with open(p, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def answer_path(run, j):
    stem = f"book{j['book']}"
    name = f"p{j['page']}_pg.json" if j["phase"] == "pages" else f"d{j['pages'][0]}_doc.json"
    return OUT / run / stem / name


_DOC = {}


def open_doc(path):
    if path not in _DOC:
        _DOC.clear()
        _DOC[path] = pymupdf.open(path)
    return _DOC[path]


def img(b):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(b).decode()}}


def params(j):
    doc = open_doc(j["path"])
    if j["phase"] == "pages":
        b, _ = page_jpeg(doc, j["page"], 0, long_side=1400)
        return {"model": MODEL, "max_tokens": 4000, "system": PAGE_INSTRUCTIONS,
                "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": PAGE_SCHEMA}},
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": f"{BOOKNAME[j.get('set', 'og')]} {j['book']}, scan page {j['page']}."}, img(b)]}]}
    deed = j.get("set") == "deed"
    content = [{"type": "text", "text": f"Arthur County {BOOKNAME[j.get('set', 'og')]} {j['book']}, scan pages "
                                        f"{j['pages'][0]}-{j['pages'][-1]} ({len(j['pages'])} pages), one recorded "
                                        f"document as far as the page check could tell."}]
    for p, turn in zip(j["pages"], j["turns"]):
        b, _ = page_jpeg(doc, p, turn, long_side=2000)
        content.append(img(b))
    return {"model": MODEL, "max_tokens": 16000, "system": DEED_INSTRUCTIONS if deed else DOC_INSTRUCTIONS,
            "output_config": {"effort": "medium", "format": {"type": "json_schema",
                                                            "schema": DEED_SCHEMA if deed else DOC_SCHEMA}},
            "messages": [{"role": "user", "content": content}]}


def plan_pages(a):
    jobs = []
    for line in open(a.files, encoding="utf-8"):
        if line.strip():
            book, path, key = line.rstrip("\n").split("\t")
            for p in range(1, pymupdf.open(path).page_count + 1):
                jobs.append({"phase": "pages", "set": a.set, "book": book, "path": path, "s3_key": key, "page": p})
    for i, j in enumerate(jobs):
        j["id"] = f"g{i}"
    (OUT / a.run).mkdir(parents=True, exist_ok=True)
    jl_write(OUT / a.run / "jobs_pages.jsonl", jobs)
    print(len(jobs), "page jobs")


def plan_docs(a):
    run = OUT / a.run
    pages = jl_read(run / "jobs_pages.jsonl")
    docs, cur, missing = [], None, 0
    for j in pages:
        f = answer_path(a.run, j)
        if not f.exists():
            missing += 1
            continue
        r = json.loads(f.read_text(encoding="utf-8"))["result"]
        if r["blank"] or r["document_kind"] == "Book index or cover":
            cur = None
            continue
        same = cur and cur["book"] == j["book"] and cur["pages"][-1] == j["page"] - 1
        if r["starts_new_document"] or not same or len(cur["pages"]) >= MAX_DOC_PAGES:
            cur = {"phase": "docs", "set": j.get("set", "og"), "book": j["book"], "path": j["path"], "s3_key": j["s3_key"], "pages": [],
                   "turns": [], "book_pages": [], "kind_guess": r["document_kind"]}
            docs.append(cur)
        cur["pages"].append(j["page"])
        cur["turns"].append(r["turn_clockwise"])
        cur["book_pages"].append(r["book_page_number"])
    if a.first:
        docs = docs[:a.first]
    for d in docs:
        d["id"] = f"d{d['book']}_{d['pages'][0]}"  # stable across re-plans (batches_docs.json keeps sent ids)
    jl_write(run / "jobs_docs.jsonl", docs)
    sizes = [len(d["pages"]) for d in docs]
    print(f"{len(docs)} documents from {sum(sizes)} pages (1 page: {sizes.count(1)}, longest {max(sizes)}); "
          f"{missing} pages without a page answer")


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
        if chunk:
            b = client.messages.batches.create(requests=[{"custom_id": c, "params": p} for c, p in chunk])
            batches.append({"batch_id": b.id, "ids": [c for c, _ in chunk],
                            "sent_at": dt.datetime.now(dt.timezone.utc).isoformat()})
            bfile.write_text(json.dumps(batches, indent=1))
            print(f"batch {b.id}: {len(chunk)} requests, {size / 1e6:.0f} MB", flush=True)
        chunk, size = [], 0

    for j in todo:
        p = params(j)
        n = sum(len(c["source"]["data"]) for c in p["messages"][0]["content"] if c["type"] == "image") + 20_000
        if size + n > CHUNK_BYTES:
            flush()
        chunk.append((j["id"], p))
        size += n
    flush()


def collect(a):
    run = OUT / a.run
    jobs = {j["id"]: j for j in jl_read(run / f"jobs_{a.phase}.jsonl")}
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    failed, wrote, waiting, spent = [], 0, 0, 0.0
    for b in json.loads((run / f"batches_{a.phase}.json").read_text()):
        st = client.messages.batches.retrieve(b["batch_id"])
        if st.processing_status != "ended":
            waiting += 1
            continue
        for e in client.messages.batches.results(b["batch_id"]):
            j = jobs.get(e.custom_id)
            if not j:
                continue
            f = answer_path(a.run, j)
            if f.exists():
                continue
            if e.result.type != "succeeded" or e.result.message.stop_reason != "end_turn":
                failed.append({**j, "error": e.result.type if e.result.type != "succeeded"
                               else e.result.message.stop_reason})
                continue
            m = e.result.message
            c = round(cost(MODEL, m.usage) * BATCH_DISCOUNT, 5)
            spent += c
            f.parent.mkdir(parents=True, exist_ok=True)
            rec = {k: j[k] for k in j if k not in ("path", "phase", "id")}
            rec.update(model=MODEL, served_by=m.model, cost_usd=c, batch_id=b["batch_id"], prompt=PROMPT_VERSION,
                       usage={"in": m.usage.input_tokens, "out": m.usage.output_tokens},
                       read_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                       result=json.loads(next(x.text for x in m.content if x.type == "text")))
            f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            wrote += 1
    jl_write(run / f"failed_{a.phase}.jsonl", failed)
    done = sum(1 for j in jobs.values() if answer_path(a.run, j).exists())
    print(f"{a.phase}: wrote {wrote} answers (${spent:.2f} this pass); {done}/{len(jobs)} done; "
          f"{len(failed)} failed; {waiting} batches still running", flush=True)


def direct(a):
    """Test route: send planned jobs one at a time (normal price, server-side fallback on refusals)."""
    run = OUT / a.run
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    todo = [j for j in jl_read(run / f"jobs_{a.phase}.jsonl") if not answer_path(a.run, j).exists()]
    if a.limit:
        todo = todo[:a.limit]
    spent = 0.0
    for j in todo:
        p = params(j)
        with client.beta.messages.stream(**p, betas=["server-side-fallback-2026-07-01"],
                                         fallbacks="default") as st:
            m = st.get_final_message()
        if m.stop_reason != "end_turn":
            print(j["id"], "stopped:", m.stop_reason, flush=True)
            continue
        c = round(cost(MODEL, m.usage), 5)
        spent += c
        f = answer_path(a.run, j)
        f.parent.mkdir(parents=True, exist_ok=True)
        rec = {k: j[k] for k in j if k not in ("path", "phase", "id")}
        rec.update(model=MODEL, served_by=m.model, cost_usd=c, batch_id=None, prompt=PROMPT_VERSION,
                   usage={"in": m.usage.input_tokens, "out": m.usage.output_tokens},
                   read_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                   result=json.loads(next(x.text for x in m.content if x.type == "text")))
        f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        print(j["id"], f"${c:.3f}", flush=True)
    print(f"direct {a.phase}: {len(todo)} sent, ${spent:.2f}")


def pack(a):
    run = OUT / a.run
    rows = [json.loads(answer_path(a.run, j).read_text(encoding="utf-8"))
            for j in jl_read(run / "jobs_docs.jsonl") if answer_path(a.run, j).exists()]
    jl_write(run / "documents.jsonl", rows)
    pg = sum(json.loads(answer_path(a.run, j).read_text())["cost_usd"]
             for j in jl_read(run / "jobs_pages.jsonl") if answer_path(a.run, j).exists())
    print(f"{len(rows)} documents packed; cost pages ${pg:.2f} + documents ${sum(r['cost_usd'] for r in rows):.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["plan-pages", "plan-docs", "submit", "collect", "direct", "pack"])
    ap.add_argument("--run", required=True)
    ap.add_argument("--phase", choices=["pages", "docs"])
    ap.add_argument("--files")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--retry", action="store_true")
    ap.add_argument("--set", choices=["og", "deed"], default="og", help="plan-pages: which kind of book")
    a = ap.parse_args()
    {"plan-pages": plan_pages, "plan-docs": plan_docs, "submit": submit, "collect": collect,
     "direct": direct, "pack": pack}[a.step](a)


if __name__ == "__main__":
    main()
