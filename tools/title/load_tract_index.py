"""Compare the two AI reads of each tract index page and load the lines into deeds.tract_index_row.

Answers are streamed from S3 (county-scans/_ai/tract-index/<run>/...), never written to disk. For each page the
lines of read 1 and read 2 are matched by position; a line agrees when the key fields match after simple
normalising (case, spaces, punctuation). Flags: reads_differ:<fields>, missing_in_read2, extra_in_read2,
unreadable, partly_legible, date_unclear (a date was written but could not be turned into YYYY-MM-DD),
line_count_differs. Read 1 fills the columns; both reads are kept in read1/read2.
Safe to re-run: the rows of each (file, page, run) are replaced.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/title/load_tract_index.py \
      --run test-20261230 [--dry-run]
"""
import argparse
import datetime as dt
import difflib
import json
import pathlib
import re
import subprocess
import sys
from collections import defaultdict

from psycopg.types.json import Jsonb

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

BUCKET = "landco-documents-123456789012"
PREFIX = "county-scans/_ai/tract-index"
KEYS = ["grantor", "grantee", "instrument_type", "book", "page", "instrument_date_raw", "filing_date_raw"]


def aws(*args):
    out = subprocess.run(["aws", *args, "--profile", dbconn.PROFILE, "--region", dbconn.REGION],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode == 1 and args[:2] == ("s3", "ls"):
        return ""  # nothing at that path
    if out.returncode:
        sys.exit(out.stderr.strip()[:300])
    return out.stdout


def norm(v):
    return re.sub(r"[^a-z0-9]", "", (v or "").lower())


SYN = [(r"o\s*[&+]\s*g|oil\s*[-&+ ]*\s*(and\s*)?gas|oil-gas", "og"),
       (r"\b(rls|rlse|rel|release|released)\b", "rel"),
       (r"\b(assign|assgt|asgt|asgmt|assgn|assignment|assigmt)\b", "asg"),
       (r"\b(mtg|mortgage|mtge)\b", "mtg"),
       (r"\b(lse|lease)\b", "lease"),
       (r"\bet\s*ux\b", "etux"), (r"\bet\s*al\b", "etal"), (r"\bet\s*vir\b", "etvir")]


def canon(v):
    """Same meaning, same text: O&G = O+G = Oil Gas, Rls = Rel = Release, Assgt = Assign, ..."""
    v = (v or "").lower().replace("+", "&")
    for pat, rep_ in SYN:
        v = re.sub(pat, rep_, v)
    return norm(v)


def first_page(v):
    m = re.search(r"\d+", v or "")
    return m.group(0).lstrip("0") if m else norm(v)


KIND = [  # document kind -> one group, so different wordings of the same kind count as the same
    ("claim", r"claim|severed|dormant|aff\w* of min|disclaim"), ("reconv", r"reconv"), ("rel", r"\brel\b|cancel|terminat"),
    ("asg", r"\basg\b"), ("lease", r"\blease\b|\bog\b"), ("mtg", r"\bmtg\b|deed of trust|\bdt\b"),
    ("probate", r"decree|probate|dist|heir|estate|cert|affidavit|aff\b|will\b|death"),
    ("mdeed", r"mineral|\bmd\b|royalty"), ("deed", r"deed|\bwd\b|\bqcd?\b|patent|receipt|conv")]


def kind(v):
    v = (v or "").lower().replace("+", "&")
    for pat, rep_ in SYN:
        v = re.sub(pat, " " + rep_ + " ", v)
    v = re.sub(r"[^a-z0-9& ]+", " ", v)
    for name, pat in KIND:
        if re.search(pat, v):
            return name
    return v


def same(k, a, b):
    if k == "instrument_type":  # wording differs a lot; only a different kind of document is a disagreement
        return kind(a) == kind(b) or not norm(a) or not norm(b)
    if k == "page":
        return first_page(a) == first_page(b)
    if k.endswith("_date_raw"):
        da, db = as_date(a), as_date(b)
        return da == db if (da and db) else norm(a) == norm(b)
    return canon(a) == canon(b)


def name_close(a, b):
    return difflib.SequenceMatcher(None, canon(a), canon(b)).ratio() >= 0.85


MONTHS = {m: i for i, ms in enumerate(
    [("jan",), ("feb",), ("mar", "mch", "mrch"), ("apr", "apl"), ("may",), ("jun", "june"), ("jul", "july"),
     ("aug",), ("sep", "sept"), ("oct",), ("nov",), ("dec",)], 1) for m in ms}


def as_date(v):
    """'Jan 17 1887', 'Sept 6 1967', '3-10-52', '1952-03-10' -> date, else None (left for the raw text)."""
    v = (v or "").strip().lower().replace(",", " ").replace(".", " ")
    if not v:
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        pass
    m = re.fullmatch(r"([a-z]+)\s+(\d{1,2})\s+(\d{4})", v)
    n = re.fullmatch(r"(\d{1,2})[-/ ](\d{1,2})[-/ ](\d{2,4})", v)
    try:
        if m and m.group(1)[:4] in MONTHS or (m and m.group(1)[:3] in MONTHS):
            mon = MONTHS.get(m.group(1)[:4]) or MONTHS[m.group(1)[:3]]
            return dt.date(int(m.group(3)), mon, int(m.group(2)))
        if n:
            y = int(n.group(3))
            y = y + (1900 if y >= 30 else 2000) if y < 100 else y
            return dt.date(y, int(n.group(1)), int(n.group(2)))
    except (ValueError, KeyError):
        return None
    return None


def as_dict(line, fields):
    """v2 answers give each line as a list in a fixed order; v1 gave a dict."""
    if isinstance(line, dict):
        return line
    d = dict(zip(fields, [str(x) for x in line] + [""] * (len(fields) - len(line))))
    d["legibility"] = {"c": "clear", "p": "partly", "u": "unreadable"}.get(d.get("legibility", "").strip().lower()[:1], "partly")
    return d


def compare(l1, l2):
    """agree = both reads give the same key fields. A name that differs by a letter or two is only a
    'name_spelling' note (not a disagreement); 'partly legible' is noted only when the reads disagree."""
    flags = []
    if l2 is None:
        flags.append("missing_in_read2")
    else:
        diff = [k for k in KEYS if not same(k, l1.get(k), l2.get(k))]
        if {"grantor", "grantee"} <= set(diff) and all(
                same("grantor", l1.get(x), l2.get(y)) or name_close(l1.get(x), l2.get(y))
                for x, y in (("grantor", "grantee"), ("grantee", "grantor"))):
            diff = [k for k in diff if k not in ("grantor", "grantee")]
            flags.append("from_to_swapped")  # same two names, but the reads disagree on who is from / to
        close = [k for k in diff if k in ("grantor", "grantee") and name_close(l1.get(k), l2.get(k))]
        major = [k for k in diff if k not in close]
        if major:
            flags.append("reads_differ:" + ",".join(major))
        if close:
            flags.append("name_spelling:" + ",".join(close))
    disagree = l2 is None or any(f.startswith("reads_differ") or f == "from_to_swapped" for f in flags)
    if l1["legibility"] == "unreadable":
        flags.append("unreadable")
    elif l1["legibility"] == "partly" and disagree:
        flags.append("partly_legible")
    for raw in ("instrument_date_raw", "filing_date_raw"):
        if l1.get(raw) and not as_date(l1.get(raw)):
            flags.append("date_unclear")
            break
    return not disagree and "unreadable" not in flags, flags


def align(lines1, lines2):
    """Pair line i of read 1 with a line of read 2. Same count: by position. Different count: by content
    (book, first page, filing date), so one extra or missing line does not shift every line after it."""
    if len(lines1) == len(lines2):
        return list(range(len(lines2)))
    sig = lambda l: canon(l.get("book")) + "|" + first_page(l.get("page")) + "|" + norm(l.get("filing_date_raw"))
    sm = difflib.SequenceMatcher(None, [sig(l) for l in lines1], [sig(l) for l in lines2], autojunk=False)
    m = [None] * len(lines1)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("equal", "replace"):
            for k in range(min(i2 - i1, j2 - j1)):
                m[i1 + k] = j1 + k
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    pages = defaultdict(dict)
    # answers.jsonl = all answers of the run in one file (made on the server: one JSON record per line)
    listing = aws("s3", "ls", f"s3://{BUCKET}/{PREFIX}/{a.run}/answers.jsonl")
    if listing.strip():
        recs = [json.loads(l) for l in aws("s3", "cp", f"s3://{BUCKET}/{PREFIX}/{a.run}/answers.jsonl", "-").splitlines() if l.strip()]
    else:
        listing = aws("s3", "ls", f"s3://{BUCKET}/{PREFIX}/{a.run}/", "--recursive")
        keys = [l.split(None, 3)[3] for l in listing.splitlines() if re.search(r"/p\d+_r\d\.json$", l)]
        recs = [json.loads(aws("s3", "cp", f"s3://{BUCKET}/{k}", "-")) for k in keys]
    for rec in recs:
        pages[(rec["s3_key"], rec["page"])][rec["read"]] = rec
    rows, stats = [], defaultdict(int)
    for (s3_key, pno), reads in sorted(pages.items()):
        r1, r2 = reads.get(1), reads.get(2)
        if not r1:
            continue
        res1, res2 = r1["result"], (r2 or {}).get("result", {"lines": []})
        fields = r1.get("fields")
        res1["lines"] = [as_dict(l, fields) for l in res1["lines"]]
        lines2 = [as_dict(l, fields) for l in res2["lines"]]
        page_flags = []
        pairs = align(res1["lines"], lines2) if r2 else [None] * len(res1["lines"])
        stats["pages"] += 1
        stats["cost"] += r1["cost_usd"] + (r2 or {}).get("cost_usd", 0)
        sec = res1["section"] if res1["section"].isdigit() else ""
        for i, l1 in enumerate(res1["lines"]):
            l2 = lines2[pairs[i]] if pairs[i] is not None else None
            agree, flags = compare(l1, l2)
            flags = page_flags + flags
            stats["lines"] += 1
            stats["agree"] += agree
            stats["flagged"] += not agree
            rows.append(dict(
                s3_key=s3_key, page_no=pno, line_no=i + 1, county=r1["county"],
                township=(res1["township"] + "N") if res1["township"] else None,
                range=(res1["range"] + "W") if res1["range"] else None,
                section=int(sec) if sec and 1 <= int(sec) <= 36 else None,
                tract=l1["quarters"] or None, instrument_type=l1["instrument_type"] or None,
                book=l1["book"] or None, page=l1["page"] or None,
                instrument_date=as_date(l1["instrument_date_raw"]), instrument_date_raw=l1["instrument_date_raw"] or None,
                filing_date=as_date(l1["filing_date_raw"]), filing_date_raw=l1["filing_date_raw"] or None,
                grantor=l1["grantor"] or None, grantee=l1["grantee"] or None,
                remarks=l1["remarks"] or None,
                read1=Jsonb({**l1, "pair_page": r1.get("pair_page")}), read2=Jsonb(l2) if l2 else None,
                agree=agree, flags=flags, model=r1["model"], run_label=a.run))
        stats["extra_in_read2"] += len(lines2) - len([j for j in pairs if j is not None]) if r2 else 0
    print(f"{stats['pages']} pages, {stats['lines']} lines, {stats['agree']} agree, {stats['flagged']} flagged, "
          f"{stats['extra_in_read2']} extra lines in read 2, AI cost ${stats['cost']:.2f}")
    if a.dry_run:
        import collections
        by = collections.Counter((r["county"], r["agree"]) for r in rows)
        fl = collections.Counter(f.split(":")[0] for r in rows for f in r["flags"])
        fields = collections.Counter(x for r in rows for f in r["flags"] if f.startswith("reads_differ:")
                                     for x in f.split(":", 1)[1].split(","))
        print("by county/agree:", dict(by)); print("flags:", fl.most_common()); print("fields:", fields.most_common())
        return
    cols = list(rows[0]) if rows else []
    with dbconn.connect("landco_loader") as c:
        for s3_key, pno in pages:
            c.execute("DELETE FROM deeds.tract_index_row WHERE s3_key=%s AND page_no=%s AND run_label=%s",
                      (s3_key, pno, a.run))
        with c.cursor() as cur:  # one bulk insert (pipeline) instead of one round trip per row
            cur.executemany(f"INSERT INTO deeds.tract_index_row ({', '.join(cols)}) "
                            f"VALUES ({', '.join('%(' + k + ')s' for k in cols)})", rows)
        n = c.execute("SELECT count(*) FROM deeds.tract_index_row WHERE run_label=%s", (a.run,)).fetchone()[0]
    print("rows in table for this run:", n)


if __name__ == "__main__":
    main()
