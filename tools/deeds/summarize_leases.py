"""AI summaries of the scanned oil & gas lease documents from the county-wide lease sweep (admin server).

Same pipeline as summarize_deeds.py (key from Secrets Manager, scan + county index sent to Claude, one answer file
per document, resumable, cost printed) but with lease questions: who leased to whom, when, primary term, royalty,
land, and - for assignments, releases, cancellations, ratifications - which lease they refer to.

    <out>/ai/<tag>/<instrument>.json

Nothing goes to the database here. Usage (venv /opt/deeds/venv):
  /opt/deeds/venv/bin/python summarize_leases.py --out /var/lib/deeds/keith_leases --tag pilot \
      --model claude-opus-5-5 --only 2004-01234,2010-00691      # chosen documents
  ... --tag full --model claude-opus-5-5                          # all oil & gas documents not yet done
"""
import argparse
import base64
import datetime as dt
import json
import pathlib
import time

import anthropic

from summarize_deeds import PRICES, api_key, cost, index_text
from sweep_leases import PDF_TYPES

PROMPT_VERSION = "lease-v2"
S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "document_kind", "lessor", "lessee", "lease_date", "primary_term", "term_end",
                 "extension_option", "royalty", "bonus_or_consideration", "land_on_document", "gross_acres",
                 "refers_to_lease", "transfer", "other_terms", "legal_matches_index", "readability",
                 "needs_review", "review_reason"],
    "properties": {
        "summary": S,
        "document_kind": {"type": "string", "enum": [
            "Oil and gas lease", "Memorandum of lease", "Ratification", "Assignment", "Release", "Cancellation",
            "Subordination", "Bill of sale", "Mineral deed / conveyance", "Other"]},
        "lessor": S,
        "lessee": S,
        "lease_date": S,
        "primary_term": S,
        "term_end": S,
        "extension_option": S,
        "royalty": S,
        "bonus_or_consideration": S,
        "land_on_document": S,
        "gross_acres": S,
        "refers_to_lease": {
            "type": "object",
            "additionalProperties": False,
            "required": ["lease_date", "lessor", "lessee", "recording", "description"],
            "properties": {"lease_date": S, "lessor": S, "lessee": S, "recording": S, "description": S},
        },
        "transfer": {
            "type": "object",
            "additionalProperties": False,
            "required": ["from", "to", "share", "depths_or_limits"],
            "properties": {"from": S, "to": S, "share": S, "depths_or_limits": S},
        },
        "other_terms": S,
        "legal_matches_index": {"type": "string", "enum": ["Yes", "Partly", "No", "Unclear"]},
        "readability": {"type": "string", "enum": ["Clear", "Partly unreadable", "Unreadable"]},
        "needs_review": {"type": "boolean"},
        "review_reason": S,
    },
}

INSTRUCTIONS = """You are reading a scanned oil and gas document recorded at a Nebraska county Register of Deeds, \
for a company that leases mineral rights. The company wants to know who leased which land to whom, on what terms, \
and what later happened to each lease (assigned, released, cancelled).

Rules:
- Use only what is written in the document. Never guess. If a part cannot be read, say "[unreadable]". Use "" when \
something is not stated or does not apply.
- document_kind: what the document really is (the county index type can be wrong). A sale or conveyance of \
mineral, royalty or oil and gas interests (not of a lease) is "Mineral deed / conveyance".
- Never copy tax ID, social security or bank account numbers into any field.
- lessor / lessee: the parties of the LEASE, names as written. For an assignment, release, cancellation or \
ratification, give the lessor and lessee of the original lease if the document states them. For State of \
Nebraska school-land leases (Board of Educational Lands and Funds), the lessor is "State of Nebraska (Board of \
Educational Lands and Funds)" and the lessee is the company named, if any.
- lease_date: date of the lease itself (for a lease) as written.
- primary_term: as written, e.g. "five (5) years". term_end: the date the primary term ends ONLY if the document \
gives it or it follows directly from the lease date and the term (then write e.g. "about 2009-06-01 (computed)"); \
otherwise "".
- extension_option: any option to extend or renew the term, as written in short; "" if none.
- royalty: as written, e.g. "3/16". bonus_or_consideration: as written, e.g. "$10.00 and other consideration".
- land_on_document: the land as written in short (section-township-range and quarters, county). gross_acres: as \
written.
- refers_to_lease: for an assignment, release, cancellation, ratification or subordination, which lease it \
concerns (date, lessor, lessee, recording book/page or instrument number, short description). All "" for a lease.
- transfer: for an assignment or bill of sale, from whom to whom, what share (e.g. "all", "75% working interest") \
and any depth or other limits. All "" otherwise.
- other_terms: other important terms in one or two short sentences (pooling, shut-in royalty, depth limits, \
surface use) - "" if nothing notable.
- legal_matches_index: compare the land in the document with the county index lines given below by section, \
township and range only. A different quarter wording is NOT a mismatch; land in other counties is expected.
- summary: 2-4 plain-English sentences: what the document is, who to whom, which land, the key terms or what \
happens to the lease.
- needs_review true (with review_reason) when the scan is hard to read, important terms are unclear, or a \
section/township/range in the document is missing from the index (or the other way round).
"""


def summarize(client, model, effort, d, pdf):
    content = [
        {"type": "document",
         "source": {"type": "base64", "media_type": "application/pdf",
                    "data": base64.standard_b64encode(pdf.read_bytes()).decode()}},
        {"type": "text", "text": "County index details for this document:\n" + index_text(d)},
    ]
    r = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        system=INSTRUCTIONS,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # on a safety decline the API retries on a fallback model
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"stop_reason={r.stop_reason}")
    result = json.loads(next(b.text for b in r.content if b.type == "text"))
    missing = [k for k in SCHEMA["required"] if k not in result]
    if missing:
        raise RuntimeError(f"answer missing fields: {missing}")
    return r, result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="sweep folder, e.g. /var/lib/deeds/keith_leases")
    ap.add_argument("--tag", required=True, help="answer folder name under <out>/ai/")
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--only", help="comma-separated instrument numbers")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()

    out = pathlib.Path(a.out)
    dest = out / "ai" / a.tag
    dest.mkdir(parents=True, exist_ok=True)
    only = set(a.only.split(",")) if a.only else None
    todo = []
    for j in sorted(out.glob("detail/*/*.json")):
        d = json.loads(j.read_text())
        inst = d["instrument_no"]
        pdf = out / "pdf" / inst[:4] / f"{inst}.pdf"
        if (d["type_code"].upper() not in PDF_TYPES or (only and inst not in only) or not pdf.exists()
                or (dest / f"{inst}.json").exists()):
            continue
        todo.append((d, pdf))
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(todo)} documents to summarize with {a.model} (effort {a.effort}) -> {dest}", flush=True)

    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    total, failed = 0.0, []
    for n, (d, pdf) in enumerate(todo, 1):
        inst = d["instrument_no"]
        t0 = time.time()
        try:
            r, result = summarize(client, a.model, a.effort, d, pdf)
        except Exception as e:  # keep going; the document is retried on the next run
            failed.append(inst)
            print(f"[{n}/{len(todo)}] {inst} FAILED: {type(e).__name__}: {str(e)[:200]}", flush=True)
            continue
        c = cost(a.model, r.usage)
        total += c
        rec = {"instrument_no": inst, "model": a.model, "served_by": r.model, "effort": a.effort,
               "prompt_version": PROMPT_VERSION, "date": dt.datetime.now(dt.timezone.utc).isoformat(),
               "pdf_bytes": pdf.stat().st_size, "input_tokens": r.usage.input_tokens,
               "output_tokens": r.usage.output_tokens, "cost_usd": c, "result": result}
        tmp = dest / f"{inst}.json.part"
        tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
        tmp.rename(dest / f"{inst}.json")
        print(f"[{n}/{len(todo)}] {inst} {d['type_code']}: {result['document_kind']} "
              f"review={result['needs_review']} ${c:.4f} {time.time() - t0:.0f}s", flush=True)
    print(f"done: {len(todo) - len(failed)} ok, {len(failed)} failed, cost ${total:.2f}"
          + (f"; failed: {','.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()
