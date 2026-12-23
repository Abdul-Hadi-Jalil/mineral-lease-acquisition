"""AI summaries of the scanned deeds, with special attention to mineral reservations (runs on the admin server).

Reads the scrape folder (detail/<year>/<instrument>.json + pdf/<year>/<instrument>.pdf), sends each scanned document
to Claude with the county index details, and writes one answer file per document:

    <out>/ai/<tag>/<instrument>.json     tag = run name, e.g. "pilot-sonnet" or "full"

Nothing goes to the database here: load_ai_summaries.py loads a chosen <tag> folder (after a sync to S3).
Resumable: documents that already have an answer file are skipped, so nothing is paid for twice.
The Claude API key is read from Secrets Manager (landco/anthropic-api-key) and never printed or saved.

Needs the anthropic SDK (venv: /opt/deeds/venv). Usage:
  /opt/deeds/venv/bin/python summarize_deeds.py --out /var/lib/deeds/keith --tag pilot-sonnet \
      --model claude-sonnet-5-5 --only 2025-01669,2019-00123        # chosen documents
  ... --tag full --model claude-opus-5-5 --limit 50                  # next 50 not yet done
"""
import argparse
import base64
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

import anthropic

SECRET = "landco/anthropic-api-key"
REGION = "us-east-2"
PROMPT_VERSION = "v3"
PRICES = {  # USD per million tokens (input, output), direct API, checked 21-Dec-2026
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
}

YNU = {"type": "string", "enum": ["Yes", "No", "Unclear", "Not applicable"]}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "document_kind", "surface_conveyed", "minerals_conveyed", "mineral_reservation",
                 "reservations", "general_exceptions", "lease", "consideration", "legal_description_on_document",
                 "legal_matches_index", "readability", "needs_review", "review_reason"],
    "properties": {
        "summary": {"type": "string"},
        "document_kind": {"type": "string"},
        "surface_conveyed": YNU,
        "minerals_conveyed": {"type": "string", "enum": ["All", "Part", "None", "Unclear", "Not applicable"]},
        "mineral_reservation": {"type": "string", "enum": ["Yes", "No", "Unclear"]},
        "reservations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["wording", "share", "reserved_by", "duration", "applies_to"],
                "properties": {
                    "wording": {"type": "string"},
                    "share": {"type": "string"},
                    "reserved_by": {"type": "string"},
                    "duration": {"type": "string"},
                    "applies_to": {"type": "string"},
                },
            },
        },
        "general_exceptions": {"type": "string"},
        "lease": {
            "type": "object",
            "additionalProperties": False,
            "required": ["is_lease", "lessor", "lessee", "primary_term", "royalty", "other_terms"],
            "properties": {
                "is_lease": {"type": "boolean"},
                "lessor": {"type": "string"},
                "lessee": {"type": "string"},
                "primary_term": {"type": "string"},
                "royalty": {"type": "string"},
                "other_terms": {"type": "string"},
            },
        },
        "consideration": {"type": "string"},
        "legal_description_on_document": {"type": "string"},
        "legal_matches_index": {"type": "string", "enum": ["Yes", "Partly", "No", "Unclear"]},
        "readability": {"type": "string", "enum": ["Clear", "Partly unreadable", "Unreadable"]},
        "needs_review": {"type": "boolean"},
        "review_reason": {"type": "string"},
    },
}

INSTRUCTIONS = """You are reading a scanned document recorded at a Nebraska county Register of Deeds, for a company \
that leases land for water/mineral rights. Your most important job is to find any MINERAL RESERVATION or EXCEPTION \
(the grantor keeping all or part of the oil, gas or other minerals, or an earlier reservation being carried forward).

Rules:
- Use only what is written in the document. Never guess. If a part cannot be read, say so.
- mineral_reservation = "Yes" ONLY when the document itself
    (a) reserves or excepts oil, gas or other minerals for the grantor or someone else ("reserving unto grantor 1/2 \
of the minerals"), or
    (b) names a SPECIFIC earlier mineral reservation or conveyance that the land is taken subject to (who, what share, \
or which recorded instrument), or
    (c) is a claim, notice or statement of a severed mineral interest (e.g. a statement of claim of mineral interest).
  mineral_reservation = "No" when none of these is there. Standard wording such as "subject to easements, \
reservations and restrictions of record", "subject to existing oil and gas leases", or the grantor keeping \
bonuses/rents/royalties that accrued BEFORE the sale is NOT a reservation: answer "No" and copy that wording \
into "general_exceptions". A document that only mentions how someone got an interest (e.g. a change-of-address \
affidavit) is "No".
  "Unclear" only when the scan does not let you tell.
- "reservations": one item per case (a), (b) or (c), empty when the answer is "No". "wording": copy the sentence(s) \
EXACTLY as written (keep spelling); "[unreadable]" if it cannot be read. "share" (e.g. "1/2", "all"), "reserved_by" \
(name as written), "duration" (e.g. "perpetual", "20 years and as long as production", "not stated"), \
"applies_to" (which land). Use "" when not stated.
- "general_exceptions": the standard "subject to" wording, copied as written, "" if none.
- lease: fill it only for oil, gas, mineral or water leases (is_lease true); otherwise is_lease false and "" elsewhere.
- consideration: the price as written (e.g. "$10.00 and other valuable consideration"), "" if none.
- legal_matches_index: compare the land in the document with the county index lines given below by section, township and range only. The index writes quarters in a short, generic way (e.g. "NE NW SW SE" for a whole section, "PT" for part), so a different quarter wording is NOT a mismatch. The index covers only this county: land in other counties is expected and is not a mismatch.
- summary: 2-4 plain-English sentences: what kind of document, who to whom, which land, and what happens to the \
minerals. No legal jargon beyond what is needed.
- needs_review true (with review_reason) when the scan is hard to read, the reservation is ambiguous, the document \
is not in English or handwritten parts matter, or a section/township/range in the document is missing from the index (or the other way round). A partial interest, or a sale "subject to" unnamed existing leases, is not by itself a reason for review.
"""


def api_key():
    out = subprocess.run(["aws", "secretsmanager", "get-secret-value", "--secret-id", SECRET, "--region", REGION,
                          "--query", "SecretString", "--output", "text"], capture_output=True, text=True)
    if out.returncode:
        sys.exit(f"could not read the API key secret: {out.stderr.strip()[:200]}")
    s = out.stdout.strip()
    try:  # plain string, or JSON with one value
        v = json.loads(s)
        if isinstance(v, dict):
            s = next(iter(v.values()))
    except json.JSONDecodeError:
        pass
    return s


def index_text(d):
    lines = [f"Instrument {d['instrument_no']}, {d.get('type_name') or d['type_code']}, "
             f"signed {d.get('instrument_date') or '?'}, filed {d.get('filing_date') or '?'}",
             "Grantors: " + "; ".join(d.get("grantors") or []),
             "Grantees: " + "; ".join(d.get("grantees") or []),
             "Index land lines:"]
    lines += ["  " + (x.get("raw_line") or "") for x in d.get("legal") or []]
    if d.get("remarks"):
        lines.append("Clerk remarks: " + d["remarks"])
    return "\n".join(lines)


def cost(model, usage):
    pin, pout = PRICES.get(model, (0, 0))
    inp = usage.input_tokens + (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    return round((inp * pin + usage.output_tokens * pout) / 1e6, 5)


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
    text = next(b.text for b in r.content if b.type == "text")
    result = json.loads(text)
    missing = [k for k in SCHEMA["required"] if k not in result]
    if missing:
        raise RuntimeError(f"answer missing fields: {missing}")
    return r, result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="scrape folder, e.g. /var/lib/deeds/keith")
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
        if (only and inst not in only) or not pdf.exists() or (dest / f"{inst}.json").exists():
            continue
        todo.append((d, pdf))
    if only:
        found = {d["instrument_no"] for d, _ in todo} | {p.stem for p in dest.glob("*.json")}
        if only - found:
            print(f"WARNING: no scan for {sorted(only - found)}")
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
        print(f"[{n}/{len(todo)}] {inst} {d['type_code']}: reservation={result['mineral_reservation']} "
              f"review={result['needs_review']} ${c:.4f} {time.time() - t0:.0f}s", flush=True)
    print(f"done: {len(todo) - len(failed)} ok, {len(failed)} failed, cost ${total:.2f}"
          + (f"; failed: {','.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()
