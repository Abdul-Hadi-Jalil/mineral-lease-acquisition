"""Read county tract index page images with Claude, twice per page (admin server).

Title work step 1. Each selected page is rendered from the township PDF (working copy on the server), sent to
Claude as an image and read into lines (grantor, grantee, book/page, dates, kind, quarters, remarks). Every page
is read twice, in two separate requests, so the loader can compare the reads and flag differences.

Two passes:
1. --classify: a quick look at a small copy of each page (low effort): which way up it is, and whether it is a
   full two-page spread, the left half (names, kind, quarters) or the right half (dates, book/page). Photos are
   often sideways, and page shape alone does not tell (checked 30-Dec).
2. read: each page turned upright, full size. A left half is sent together with its right half (the ruled lines
   run across both), so one request gives complete lines. Each request is made twice.

Answers: <out>/<run>/<file stem>/p<page>_r<read>.json (resumable: done answers are skipped). Copy to S3 with
  aws s3 sync <out>/<run> s3://<bucket>/county-scans/_ai/tract-index/<run>
Nothing goes to the database here (load_tract_index.py does that).

Usage (venv /opt/deeds/venv, needs pymupdf):
  /opt/deeds/venv/bin/python read_tract_index.py --out /var/lib/title/tract-index --run test-20261230 \
      --model claude-opus-5-5 --pages pages.tsv
  pages.tsv (read): county <tab> local pdf <tab> s3_key <tab> page <tab> turn <tab> [pair page <tab> pair turn]
  pages.tsv (--classify): county <tab> local pdf <tab> s3_key <tab> first page <tab> last page
  turn = degrees clockwise to make the page upright (0, 90, 180, 270), from the classify answers.
"""
import argparse
import base64
import datetime as dt
import json
import pathlib
import sys
import time

import anthropic
import pymupdf

sys.path.insert(0, "/opt/deeds")
from summarize_deeds import PRICES, api_key, cost  # noqa: E402

PROMPT_VERSION = "tract-index-v2"
LONG_SIDE = 2400  # pixels; enough for handwriting, well under the image size limit
S = {"type": "string"}
# One line = one short list of strings, always in this order (keeps the answer small: no repeated labels).
FIELDS = ["grantor", "grantee", "instrument_type", "book", "page", "instrument_date_raw", "filing_date_raw",
          "quarters", "remarks", "legibility"]
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["section", "township", "range", "lines", "notes"],
    "properties": {
        "section": S, "township": S, "range": S,
        "lines": {"type": "array", "items": {"type": "array", "items": S}},
        "notes": S,
    },
}
INSTRUCTIONS = """You read photos of a Nebraska county tract index ("Numerical Index"). Each page lists, for one \
section of one township and range, every document recorded on that land, one handwritten line per document. \
Copy what is written; do not guess.

Answer:
- section, township, range: header numbers only (e.g. "6", "13", "36"); "" if not on the page.
- lines: every filled-in line, top to bottom (skip empty ruled lines). Each line is a list of exactly 10 \
strings in this order:
  1 grantor (from), 2 grantee (to), 3 kind of instrument as written (e.g. "W.D.", "Q.C.D.", "O&G Lse", \
"Patent", "Mtg", "Rel"), 4 book, 5 page, 6 date of instrument as written, 7 date of filing/record as \
written, 8 quarters (ticked boxes or written quarters, short, e.g. "NE4 NE4, SE4 NE4" or "all"; "" if \
none), 9 remarks (short; add "ditto" if a value was a ditto mark), 10 legibility: "c" clear, "p" some \
words uncertain, "u" cannot read the line.
- Names as written (keep "& wf", "et al", "Tr."). If the book column shows a type and volume (e.g. "O+G 4", \
"Deed 6", "Misc 9"), write book as "<type> <volume>". Keep page ranges (e.g. "208-226").
- A ditto mark (" or do) means the value above: write the repeated value.
- Dates in three columns (month, day, year): write them as one string, e.g. "Sept 6 1967".
- Unreadable parts: "" and legibility "p" or "u". Never invent text. Never copy tax ID, social security or \
bank numbers.
- notes: one short sentence if something is unusual (torn, two sections on one page, a half missing); else "".
When two photos are given, they are the left half (names, kind, quarters) and the right half (dates, \
book/page, remarks) of the same two-page spread: line N on the left and line N on the right are the same \
document. Return the joined lines."""


CLS_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["turn_clockwise", "half", "section", "township", "range", "filled_lines"],
    "properties": {
        "turn_clockwise": {"type": "integer", "enum": [0, 90, 180, 270]},
        "half": {"type": "string", "enum": ["full spread", "left half", "right half", "cover or blank", "other"]},
        "section": S, "township": S, "range": S,
        "filled_lines": {"type": "integer"},
    },
}
CLS_INSTRUCTIONS = """This is a photo of a page of a Nebraska county tract index ("Numerical Index"). Answer:
- turn_clockwise: degrees to turn the photo clockwise so the printed headings read normally (0 if already upright).
- half: "full spread" if the photo shows both the name columns (grantor/grantee) and the recording columns (dates, book, page) of a two-page spread; "left half" if it shows the name columns (grantee, grantor, kind of instrument, quarter boxes) but not the dates/book/page; "right half" if it shows dates, where recorded (book, vol, page) and remarks but no names; "cover or blank" or "other" otherwise.
- section, township, range: header numbers if visible, else "".
- filled_lines: about how many handwritten lines are filled in."""


def page_jpeg(doc, pno, turn, long_side=LONG_SIDE):
    p = doc[pno - 1]
    if turn:
        p.set_rotation((p.rotation + turn) % 360)
    w, h = p.rect.width, p.rect.height
    zoom = long_side / max(w, h)
    pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
    return pix.tobytes("jpeg", jpg_quality=85), (pix.width, pix.height)


def ask(client, model, effort, images, label, system, schema, max_tokens):
    content = [{"type": "text", "text": label}]
    for b in images:
        content.append({"type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg",
                                   "data": base64.standard_b64encode(b).decode()}})
    with client.beta.messages.stream(
        model=model,
        max_tokens=max_tokens,
        system=system,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # on a safety decline the API retries on a fallback model
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": content}],
    ) as s:
        r = s.get_final_message()
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"stop_reason={r.stop_reason}")
    result = json.loads(next(b.text for b in r.content if b.type == "text"))
    return r, result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--pages", required=True)
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh"])
    ap.add_argument("--reads", type=int, default=2)
    ap.add_argument("--classify", action="store_true")
    a = ap.parse_args()
    jobs = [l.rstrip("\n").split("\t") for l in open(a.pages, encoding="utf-8") if l.strip()]
    client = anthropic.Anthropic(api_key=api_key(), max_retries=4)
    total = 0.0
    if a.classify:
        for county, path, key, first, last in jobs:
            dest = pathlib.Path(a.out) / a.run / pathlib.Path(path).stem
            dest.mkdir(parents=True, exist_ok=True)
            doc = pymupdf.open(path)
            for pno in range(int(first), min(int(last), doc.page_count) + 1):
                f = dest / f"p{pno}_cls.json"
                if f.exists():
                    continue
                b, size = page_jpeg(doc, pno, 0, long_side=1200)
                r, result = ask(client, a.model, "low", [b], f"Page {pno} of {pathlib.Path(path).name}.",
                                CLS_INSTRUCTIONS, CLS_SCHEMA, 4000)
                c = cost(a.model, r.usage)
                total += c
                f.write_text(json.dumps({"county": county, "s3_key": key, "page": pno, "cost_usd": c,
                                         "model": a.model, "result": result}, ensure_ascii=False), encoding="utf-8")
                print(f"{pathlib.Path(path).name} p{pno}: {result['half']}, turn {result['turn_clockwise']}, "
                      f"S{result['section']} T{result['township']} R{result['range']}, ~{result['filled_lines']} lines, ${c:.4f}",
                      flush=True)
        print(f"total ${total:.4f}")
        return
    for job in jobs:
        county, path, key, pno, turn0 = job[0], job[1], job[2], int(job[3]), int(job[4])
        pair = int(job[5]) if len(job) > 5 and job[5] else None
        turns = {pno: turn0, **({pair: int(job[6])} if pair else {})}
        dest = pathlib.Path(a.out) / a.run / pathlib.Path(path).stem
        dest.mkdir(parents=True, exist_ok=True)
        doc = pymupdf.open(path)
        imgs, sizes = [], []
        for n in [pno] + ([pair] if pair else []):
            turn = turns[n]
            b, size = page_jpeg(doc, n, turn)
            imgs.append(b)
            sizes.append({"page": n, "turned": turn, "pixels": size})
        label = (f"{county.title()} County tract index, file {pathlib.Path(path).name}, page {pno}"
                 + (f" (left half) and page {pair} (right half)" if pair else "") + ".")
        for k in range(1, a.reads + 1):
            f = dest / f"p{pno}_r{k}.json"
            if f.exists():
                continue
            t0 = time.time()
            r, result = ask(client, a.model, a.effort, imgs, label, INSTRUCTIONS, SCHEMA, 24000)
            c = cost(a.model, r.usage)
            total += c
            rec = {"county": county, "s3_key": key, "page": pno, "pair_page": pair, "read": k,
                   "model": a.model, "served_by": r.model, "effort": a.effort, "prompt": PROMPT_VERSION,
                   "fields": FIELDS, "images": sizes, "usage": {"in": r.usage.input_tokens, "out": r.usage.output_tokens},
                   "cost_usd": c, "seconds": round(time.time() - t0, 1),
                   "read_at": dt.datetime.now(dt.timezone.utc).isoformat(), "result": result}
            f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{pathlib.Path(path).name} p{pno}{'+' + str(pair) if pair else ''} read {k}: "
                  f"{len(result['lines'])} lines, ${c:.4f}, {rec['seconds']}s", flush=True)
    print(f"total ${total:.4f}")


if __name__ == "__main__":
    main()
