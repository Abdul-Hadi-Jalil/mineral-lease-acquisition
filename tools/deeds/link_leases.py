"""Link oil & gas leases to the documents that later act on them -> deeds.lease_link (migration 012).

Runs on the laptop through the database tunnel, as landco_loader. Steps:
  1. load the recording references read by extract_lease_refs.py (S3 _ai/<refs tag>/) into
     deeds.lease_document.recording_refs;
  2. for every follow-up document (assignment, release, ratification, cancellation, subordination) find its
     lease(s), strongest rule first:
       exact    - county book/page or instrument number, the company's lease number, or the State lease number
       likely   - same land (section) + an owner's surname + the same company (or a State lease on that land)
       possible - same land + same company only, for documents covering "various leases" (Exhibit A)
  3. replace all links of the county in deeds.lease_link (re-runnable). deeds.v_lease_status shows the result.

Usage (from the code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/deeds/link_leases.py \
      --county-fips 101 --s3-prefix deeds/keith-leases --refs-tag refs [--dry-run]
"""
import argparse
import collections
import json
import pathlib
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
import dbconn  # noqa: E402

BUCKET = "landco-documents-123456789012"
LEASE_KINDS = {"Oil and gas lease", "Memorandum of lease"}
FOLLOW = {"Assignment": "assignment", "Release": "release", "Ratification": "ratification",
          "Cancellation": "cancellation", "Subordination": "subordination"}
OTHER_COUNTIES = re.compile(r"perkins|dundy|chase|deuel|garden|lincoln|colorado|\bco\.? county", re.I)
COMPANIES = ["company a", "company b", "company c", "company d", "company e", "company g", "company f", "company h", "company i", "company j",
             "company k", "company l", "company m", "company n", "company o"]
NOT_SURNAMES = {"TRUST", "FARMS", "FARM", "INC", "LLC", "STATE", "NEBRASKA", "BOARD", "RANCH", "COMPANY", "THE",
                "ESTATE", "FAMILY", "LAND", "CATTLE", "PUBLIC", "BANK", "HARMS"}


def norm_num(s):
    m = re.search(r"\d+", s or "")
    return str(int(m.group(0))) if m else None


def companies(text):
    t = re.sub(r"[^a-z ]", " ", (text or "").lower()).replace("company  b", "company b")
    t = re.sub(r"\s+", " ", t)
    return {c for c in COMPANIES if re.search(r"\b" + c + r"\b", t)}


def sections(legal):
    return {(x["section"], x["township"], x["range"]) for x in legal or []
            if x.get("section") and x.get("township") and x.get("range")}


def surnames(names):
    out = set()
    for n in names or []:
        first = re.split(r"[ ,]", n.strip().upper())[0]
        if len(first) >= 4 and first not in NOT_SURNAMES and first.isalpha():
            out.add(first)
    return out


def book_pages(text):
    """[(book, page, from_range)] for Keith references in a recording text; other counties' segments skipped."""
    out = []
    for seg in re.split(r";", text or ""):
        if OTHER_COUNTIES.search(seg) and not re.search(r"keith", seg, re.I):
            continue
        parts = re.split(r"(?i)\b(?:book|bk\.?|volume|vol\.?)\s*(?=\d)", seg)
        for p in parts[1:]:
            m = re.match(r"(\d{1,4})", p)
            if not m:
                continue
            book, rest = int(m.group(1)), p[m.end():]
            rest = re.split(r"(?i)\b(?:book|bk|volume)\b", rest)[0]
            rest = re.sub(r"(?i)recorded\s+\w+\s+\d{1,2},?\s+\d{4}", "", rest)  # drop dates
            for a, b in re.findall(r"(\d{1,4})\s*[-–]\s*(\d{1,4})", rest):
                a, b = int(a), int(b)
                if 0 < b - a <= 400:
                    out += [(book, pg, b - a > 6) for pg in range(a, b + 1)]
            rest2 = re.sub(r"\d{1,4}\s*[-–]\s*\d{1,4}", "", rest)
            for pg in re.findall(r"(?<![\d.$])(\d{1,4})(?![\d,]*\s*(?:acres|ac\b))", rest2):
                out.append((book, int(pg), False))
        for bk, pg in re.findall(r"\b(6\d|7\d|8\d)-(\d{1,3})\b", seg):  # shorthand 79-63
            out.append((int(bk), int(pg), False))
    return out


def instruments(text):
    out = set(re.findall(r"\b((?:19|20)\d{2})-(\d{5})\b", text or ""))
    out |= {(y, p.zfill(5)) for y, p in re.findall(r"(?i)book\s+((?:19|20)\d{2}),?\s+page\s+(\d{1,5})", text or "")}
    return {f"{y}-{p}" for y, p in out}


def read_refs(prefix, tag):
    src = f"s3://{BUCKET}/{prefix}/_ai/{tag}/"
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run(["aws", "s3", "cp", src, tmp, "--recursive", "--exclude", "*", "--include", "*.json",
                            "--profile", dbconn.PROFILE, "--region", dbconn.REGION, "--only-show-errors"],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"could not read {src}: {r.stderr.strip()}")
        return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in pathlib.Path(tmp).glob("*.json")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county-fips", required=True)
    ap.add_argument("--s3-prefix", required=True)
    ap.add_argument("--refs-tag", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cf = a.county_fips
    refs = read_refs(a.s3_prefix.rstrip("/"), a.refs_tag)
    print(f"{len(refs)} reference files; cost ${sum(x['cost_usd'] for x in refs.values()):.2f}")

    with dbconn.connect("landco_loader") as c:
        docs = c.execute("""SELECT instrument_no, document_kind, filing_date, grantors, grantees, legal, ai_details
                            FROM deeds.lease_document WHERE county_fips=%s AND ai_summary IS NOT NULL""",
                         (cf,)).fetchall()
        D = {d[0]: dict(zip(("no", "kind", "date", "grantors", "grantees", "legal", "ai"), d)) for d in docs}

        # ---- lease keys
        leases = {k: v for k, v in D.items() if v["kind"] in LEASE_KINDS}
        by_bp, by_co, by_st = collections.defaultdict(set), collections.defaultdict(set), collections.defaultdict(set)
        for no, v in leases.items():
            rr = (refs.get(no) or {}).get("result") or {}
            for x in rr.get("recordings", []):
                if x.get("county") and not re.search(r"keith", x["county"], re.I):
                    continue
                b, p = norm_num(x.get("book")), norm_num(x.get("page"))
                if b and p and "?" not in (x.get("book", "") + x.get("page", "")):
                    by_bp[(int(b), int(p))].add(no)
            for n in rr.get("company_lease_numbers", []):
                d = re.sub(r"\D", "", n.split(".")[0])
                if len(d) >= 4:
                    by_co[d].add(no)
            for n in rr.get("state_lease_numbers", []):
                d = norm_num(n)
                if d:
                    by_st[d].add(no)
            v["secs"] = sections(v["legal"])
            v["cos"] = companies(" ".join(v["grantees"]) + " " + (v["ai"].get("lessee") or ""))
            v["surn"] = surnames(v["grantors"])
            v["state"] = bool(re.search(r"state of nebraska|educational lands", " ".join(v["grantors"]) + " " +
                                        (v["ai"].get("lessor") or ""), re.I))

        # ---- links
        links = {}

        def add(lease, rel, typ, method, conf, detail):
            key = (lease, rel)
            rank = {"exact": 3, "likely": 2, "possible": 1}
            if key not in links or rank[conf] > rank[links[key][2]]:
                links[key] = (typ, method, conf, detail)

        unlinked = []
        for no, f in D.items():
            if f["kind"] not in FOLLOW:
                continue
            typ = FOLLOW[f["kind"]]
            ref = f["ai"].get("refers_to_lease") or {}
            text = " ".join([ref.get("recording", ""), ref.get("description", "")])
            n_before = len([k for k in links if k[1] == no])
            ranged = []
            for b, p, from_range in book_pages(ref.get("recording", "")):
                for lease in by_bp.get((b, p), ()):
                    if lease == no:
                        continue
                    if from_range:
                        ranged.append((lease, f"Book {b} Page {p} (range)"))
                    else:
                        add(lease, no, typ, "book_page", "exact", f"Book {b} Page {p}")
            for inst in instruments(text):
                if inst in leases and inst != no:
                    add(inst, no, typ, "book_page", "exact", f"Instrument {inst}")
            for n in re.findall(r"(?i)(?:lease\s*(?:no\.?|#)\s*|#)(\d{4,6})", text):
                for lease in by_co.get(n, ()):
                    add(lease, no, typ, "company_lease_no", "exact", f"Lease no. {n}")
            if re.search(r"state|educational", ref.get("lessor", "") + text, re.I) or typ == "cancellation":
                for n in re.findall(r"#?\b(7\d{3})\b", text):
                    for lease in by_st.get(n, ()):
                        add(lease, no, typ, "state_lease_no", "exact", f"State lease #{n}")
            f_secs = sections(f["legal"])
            f_cos = companies(" ".join([ref.get("lessee", ""), " ".join(f["grantors"]), " ".join(f["grantees"])]))
            f_text = " ".join([ref.get("lessor", ""), ref.get("description", ""), " ".join(f["grantors"]),
                               " ".join(f["grantees"])]).upper()
            if len([k for k in links if k[1] == no]) == n_before:
                for lease, v in leases.items():
                    if not (v["secs"] & f_secs) or (v["date"] and f["date"] and v["date"] > f["date"]):
                        continue
                    if typ == "cancellation" and v["state"]:
                        add(lease, no, typ, "owner_land_company", "likely", "State lease on the same section")
                    elif v["surn"] and any(s in f_text for s in v["surn"]) and (not f_cos or v["cos"] & f_cos):
                        add(lease, no, typ, "owner_land_company", "likely",
                            "owner " + "/".join(sorted(s for s in v["surn"] if s in f_text)) + " + same land")
            if len([k for k in links if k[1] == no]) == n_before:
                for lease, detail in ranged:
                    if leases[lease]["cos"] & f_cos:
                        add(lease, no, typ, "company_land", "possible", detail)
                multi = (typ == "subordination"  # "any leases of <company> on this land", no lease named
                         or re.search(r"various|exhibit", ref.get("lessor", "") + ref.get("description", ""), re.I))
                if multi and f_cos:
                    for lease, v in leases.items():
                        if v["secs"] & f_secs and v["cos"] & f_cos and (not v["date"] or not f["date"] or v["date"] <= f["date"]):
                            add(lease, no, typ, "company_land", "possible", "same company + same section")
            if len([k for k in links if k[1] == no]) == n_before:
                unlinked.append(f"{no} {f['kind']}")

    rows = [(cf, lease, rel, *v) for (lease, rel), v in sorted(links.items())]
    cnt = collections.Counter((v[0], v[2]) for v in links.values())
    print(f"leases {len(leases)}, follow-up documents {sum(1 for f in D.values() if f['kind'] in FOLLOW)}, "
          f"links {len(rows)}: " + ", ".join(f"{t}/{c} {n}" for (t, c), n in sorted(cnt.items())))
    print(f"leases with at least one link: {len({r[1] for r in rows})}")
    print(f"follow-up documents with no lease found ({len(unlinked)}): {', '.join(unlinked)}")
    if a.dry_run:
        for r in rows[:40]:
            print("  ", r[1:])
        return
    with dbconn.connect("landco_loader") as c, c.cursor() as cur:
        cur.executemany("UPDATE deeds.lease_document SET recording_refs=%s::jsonb WHERE county_fips=%s AND instrument_no=%s",
                        [(json.dumps(x["result"]), cf, no) for no, x in refs.items()])
        cur.execute("DELETE FROM deeds.lease_link WHERE county_fips=%s", (cf,))
        cur.executemany("""INSERT INTO deeds.lease_link (county_fips, lease_instrument_no, related_instrument_no,
                               link_type, match_method, confidence, detail) VALUES (%s,%s,%s,%s,%s,%s,%s)""", rows)
        c.commit()
        n = c.execute("SELECT status LIKE 'Term ended%%', count(*) FROM deeds.v_lease_status WHERE county_fips=%s GROUP BY 1",
                      (cf,)).fetchall()
        print("loaded. v_lease_status (term ended only / other):", n)


if __name__ == "__main__":
    main()
