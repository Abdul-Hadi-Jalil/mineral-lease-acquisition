"""Read the recording reference of each oil & gas lease scan (admin server, Claude API) - input for link_leases.py.

The follow-up documents (assignments, releases, ratifications, cancellations) name their lease by county book/page,
by the company's lease number or by the State lease number. The lease summaries (summarize_leases.py) do not hold
those numbers for the lease itself, so this small pass reads only them from each lease / ratification / memorandum:

    <out>/ai/<tag>/<instrument>.json      {"result": {recordings: [...], company_lease_numbers, state_lease_numbers, ...}}

Which documents: those whose summary (ai/<summary tag>/) says Oil and gas lease, Memorandum of lease or Ratification.
Resumable, cost printed, key from Secrets Manager. Nothing goes to the database here (load_lease_refs.py does that).
Usage (venv /opt/deeds/venv):
  /opt/deeds/venv/bin/python extract_lease_refs.py --out /var/lib/deeds/keith_leases --tag refs --summary-tag full \
      --model claude-opus-5-5 [--only 2003-30214] [--limit 5]
"""
import argparse
import base64
import datetime as dt
import json
import pathlib
import time

import anthropic

from summarize_deeds import PRICES, api_key, cost, index_text

PROMPT_VERSION = "refs-v1"
KINDS = {"Oil and gas lease", "Memorandum of lease", "Ratification"}
S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["recordings", "company_lease_numbers", "state_lease_numbers", "readability", "note"],
    "properties": {
        "recordings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["county", "book", "page", "instrument_no", "filed_date"],
                "properties": {"county": S, "book": S, "page": S, "instrument_no": S, "filed_date": S},
            },
        },
        "company_lease_numbers": {"type": "array", "items": S},
        "state_lease_numbers": {"type": "array", "items": S},
        "readability": {"type": "string", "enum": ["Clear", "Partly unreadable", "Unreadable"]},
        "note": S,
    },
}

INSTRUCTIONS = """You are reading a scanned oil and gas document recorded at a Nebraska county Register of Deeds. \
Read ONLY these reference numbers; do not summarize the document.

- recordings: every county clerk recording stamp or note on the document ("Filed ... and recorded in Book 79 Misc, \
Page 63", "recorded as Instrument No. 2006-01485"). One item per stamp: county (as written, "" if not shown), book, \
page, instrument_no, filed_date - each exactly as written, "" when not shown. Include stamps of other counties too. \
Do NOT list book/page references in the text that point to OTHER documents (e.g. "recorded in Book 71, Page 172" \
describing an earlier lease) - only the stamps that record THIS document.
- company_lease_numbers: the lessee's own lease numbers printed on the document (e.g. "Company A Lease No. 10001", \
"Lease # 44977000.000"), as written; [] if none.
- state_lease_numbers: State of Nebraska / Board of Educational Lands and Funds lease numbers (e.g. "7291"); [] if none.
- Never copy tax ID, social security or bank account numbers.
- readability: how well the stamps could be read. note: anything unclear about the numbers, "" otherwise.
Never guess a digit you cannot read: write "?" for it.
"""


def extract(client, model, effort, d, pdf):
    content = [
        {"type": "document",
         "source": {"type": "base64", "media_type": "application/pdf",
                    "data": base64.standard_b64encode(pdf.read_bytes()).decode()}},
        {"type": "text", "text": "County index details for this document:\n" + index_text(d)},
    ]
    r = client.beta.messages.create(
        model=model,
        max_tokens=8000,
        system=INSTRUCTIONS,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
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
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--summary-tag", required=True, help="summary answers used to pick the documents")
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--only")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    dest = out / "ai" / a.tag
    dest.mkdir(parents=True, exist_ok=True)
    only = set(a.only.split(",")) if a.only else None
    todo = []
    for s in sorted((out / "ai" / a.summary_tag).glob("*.json")):
        inst = s.stem
        if json.loads(s.read_text())["result"]["document_kind"] not in KINDS:
            continue
        if (only and inst not in only) or (dest / f"{inst}.json").exists():
            continue
        d = json.loads((out / "detail" / inst[:4] / f"{inst}.json").read_text())
        pdf = out / "pdf" / inst[:4] / f"{inst}.pdf"
        if pdf.exists():
            todo.append((d, pdf))
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(todo)} documents with {a.model} (effort {a.effort}) -> {dest}", flush=True)
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    total, failed = 0.0, []
    for n, (d, pdf) in enumerate(todo, 1):
        inst = d["instrument_no"]
        t0 = time.time()
        try:
            r, result = extract(client, a.model, a.effort, d, pdf)
        except Exception as e:
            failed.append(inst)
            print(f"[{n}/{len(todo)}] {inst} FAILED: {type(e).__name__}: {str(e)[:200]}", flush=True)
            continue
        c = cost(a.model, r.usage)
        total += c
        rec = {"instrument_no": inst, "model": a.model, "served_by": r.model, "effort": a.effort,
               "prompt_version": PROMPT_VERSION, "date": dt.datetime.now(dt.timezone.utc).isoformat(),
               "cost_usd": c, "result": result}
        tmp = dest / f"{inst}.json.part"
        tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
        tmp.rename(dest / f"{inst}.json")
        rec_s = "; ".join(f"B{x['book']} P{x['page']} {x['instrument_no']}".strip() for x in result["recordings"])
        print(f"[{n}/{len(todo)}] {inst}: {rec_s or '-'} | co {result['company_lease_numbers']} "
              f"| st {result['state_lease_numbers']} ${c:.4f} {time.time() - t0:.0f}s", flush=True)
    print(f"done: {len(todo) - len(failed)} ok, {len(failed)} failed, cost ${total:.2f}"
          + (f"; failed: {','.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()
