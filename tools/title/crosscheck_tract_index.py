"""Cross-checks of the AI-read tract index (deeds.tract_index_row, Step 1) – internal review file, no DB changes.

  1. client spreadsheets      the client had AI read the same index photos (Arthur "Arthur County Tract Index.xlsx", Keith
                           "Keith County Tract Index Master.xlsx", in S3 county-scans/<county>/received-*/). Lines
                           are matched per section by filing date, then book page / names. For each matched line:
                           do the two agree? For our flagged lines: does the client's value side with read 1 or read 2?
  2. Keith online records  every Keith document we downloaded (deeds.instrument, deeds.lease_document county 101,
                           1988 onward) that names a section we have index pages for should be on the index for that
                           section with the same filing date.
  3. Missing pages         sections of the townships we read with no index lines at all; sections whose index ends
                           long before its neighbours (a continuation page may be missing); Arthur half pages that
                           had no partner page (from the run's read jobs in S3).

Usage (code folder, tunnel open; the client's files downloaded to a temp folder):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python tools/title/crosscheck_tract_index.py \
      --run full-20261230 --arthur <arthur.xlsx> --keith <keith.xlsx> --out <review.xlsx>
"""
import argparse
import collections
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dbconn  # noqa: E402
from load_tract_index import first_page, kind, name_close  # noqa: E402
from openpyxl import Workbook, load_workbook  # noqa: E402
from openpyxl.styles import Font  # noqa: E402

BUCKET = "landco-documents-123456789012"


def d(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def n(v):
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else None


def booktype(v):
    v = (v or "").upper().replace("+", "&")
    for k, pat in (("og", r"O\s*&\s*G"), ("deed", r"DEED"), ("mtg", r"MTG|MORT"), ("misc", r"MISC")):
        if re.search(pat, v):
            return k
    return v.strip().lower()


def toks(v):
    return {t for t in re.sub(r"[^A-Z ]", " ", (v or "").upper()).split() if len(t) > 2}


def names_match(a, b):
    A, B = toks(a), toks(b)
    return bool(A and B and len(A & B) / min(len(A), len(B)) >= 0.5) or name_close(a or "", b or "")


# ---------- inputs ----------
def ours(c, run):
    cur = c.execute("SELECT row_id, county, township, range, section, s3_key, page_no, line_no, instrument_type, book,"
                    " page, filing_date, filing_date_raw, grantor, grantee, agree, flags, read1, read2 "
                    "FROM deeds.tract_index_row WHERE run_label = %s", (run,))
    cols = [x.name for x in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def client_arthur(path):
    ws = load_workbook(path, read_only=True)["All index entries"]
    out = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not r[0]:
            continue
        out.append(dict(county="arthur", township=str(r[1]), range=str(r[2]), section=n(r[3]), grantee=r[5],
                        grantor=r[6], instrument_type=r[7], filing_date=d(r[9]), btype=booktype(r[10]), vol=n(r[11]),
                        page=str(r[12] or ""), raw=r))
    return out


def client_keith(path):
    ws = load_workbook(path, read_only=True)["Master Index"]
    out = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not r[0]:
            continue
        out.append(dict(county="keith", township=str(r[0]), range=str(r[1]), section=n(r[2]), filing_date=d(r[3]),
                        instrument_type=r[5], grantor=r[6], grantee=r[7], btype="", vol=n(r[11]),
                        page=str(r[12] or ""), instrument=r[13], raw=r))
    return out


def s3_json_lines(key):
    r = subprocess.run(["aws", "s3", "cp", f"s3://{BUCKET}/{key}", "-", "--profile", dbconn.PROFILE, "--region",
                        dbconn.REGION], capture_output=True, text=True, encoding="utf-8")
    return [json.loads(l) for l in r.stdout.splitlines() if l.strip()] if r.returncode == 0 else []


# ---------- 1. the client's sheets ----------
def our_btype_vol(x):
    if x["county"] == "keith":
        return "", n(x["book"])
    m = re.match(r"\s*([A-Za-z&+ ]+?)\s*(\d+)", x["book"] or "")
    return (booktype(m.group(1)), int(m.group(2))) if m else (booktype(x["book"]), None)


def match_client(rows, client):
    # only sections the client's sheet covers (per county + township + range + section)
    cover = {(m["county"], m["township"], m["range"], m["section"]) for m in client}
    mine = [x for x in rows if (x["county"], x["township"], x["range"], x["section"]) in cover]
    g1, g2 = collections.defaultdict(list), collections.defaultdict(list)
    for x in mine:
        g1[(x["county"], x["township"], x["range"], x["section"], x["filing_date"])].append(x)
    for m in client:
        g2[(m["county"], m["township"], m["range"], m["section"], m["filing_date"])].append(m)
    pairs, only_ours, only_client = [], [], []
    for k in set(g1) | set(g2):
        A, B = list(g1.get(k, [])), list(g2.get(k, []))
        for score in ("page", "name", "any"):
            for x in list(A):
                for m in B:
                    if score == "page":
                        ok = first_page(x["page"]) != "" and first_page(x["page"]) == first_page(m["page"])
                    elif score == "name":
                        ok = names_match(x["grantor"], m["grantor"]) or names_match(x["grantee"], m["grantee"])
                    else:  # the only line left on both sides for that section and date
                        ok = k[4] is not None and len(A) == 1 and len(B) == 1
                    if ok:
                        pairs.append((x, m))
                        A.remove(x)
                        B.remove(m)
                        break
        only_ours += A
        only_client += B
    return mine, pairs, only_ours, only_client


def field_votes(x, m):
    """For our flagged line: which read does the client's value side with, per disagreeing field."""
    r1, r2 = x["read1"] or {}, x["read2"] or {}
    votes = {}
    for f, mv in (("grantor", m["grantor"]), ("grantee", m["grantee"]), ("page", m["page"])):
        a, b = r1.get(f), r2.get(f)
        if f == "page":
            sa, sb = first_page(a) == first_page(mv), first_page(b) == first_page(mv)
        else:
            sa, sb = names_match(a, mv), names_match(b, mv)
        if (a or "") != (b or ""):
            votes[f] = "read 1" if sa and not sb else "read 2" if sb and not sa else "both" if sa else "neither"
    return votes


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--arthur", required=True)
    ap.add_argument("--keith", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    with dbconn.connect("landco_readonly") as c:
        rows = ours(c, a.run)
        online = c.execute("""
            SELECT 'deed' src, i.instrument_no, i.filing_date, i.type_name, l.township, l.range, l.section
            FROM deeds.instrument i JOIN deeds.legal l USING (county_fips, instrument_no) WHERE i.county_fips = '101'
            UNION ALL
            SELECT 'lease', d.instrument_no, d.filing_date, d.document_kind, (x->>'township')::int,
                   (x->>'range')::int, (x->>'section')::int
            FROM deeds.lease_document d, jsonb_array_elements(d.legal) x
            WHERE d.county_fips = '101' AND x->>'section' ~ '^[0-9]+$' AND x->>'township' ~ '^[0-9]+$'
              AND x->>'range' ~ '^[0-9]+$'""").fetchall()
    for x in rows:
        x["btype"], x["vol"] = our_btype_vol(x)
    client = client_arthur(a.arthur) + client_keith(a.keith)
    wb = Workbook()
    summ = wb.active
    summ.title = "Summary"
    summ.append(["Check", "County", "Result", "Count", "Note"])

    # 1. Client
    sh = wb.create_sheet("Client vs ours")
    sh.append(["County", "Section", "Township", "Range", "Filed", "Side", "Kind", "Book", "Page", "From", "To",
               "Our flags", "Index file", "Index page", "Line"])
    vote_sheet = wb.create_sheet("Client decides")
    vote_sheet.append(["County", "Section", "Township", "Range", "Filed", "Field", "Read 1", "Read 2", "Client",
                       "Client sides with", "Index file", "Index page", "Line", "Row id"])
    for cty in ("arthur", "keith"):
        M = [m for m in client if m["county"] == cty]
        O = [x for x in rows if x["county"] == cty]
        # compare only the years both sources cover (Keith: the handwritten index ends about 2005, the client's
        # Keith sheet is the county computer index from about 1985)
        def pct(L, q):  # ignore a few stray misread dates at the ends
            L = sorted(v["filing_date"] for v in L if v["filing_date"])
            return L[min(len(L) - 1, int(len(L) * q))]
        lo, hi = max(pct(O, 0.01), pct(M, 0.01)), min(pct(O, 0.99), pct(M, 0.99))
        M = [m for m in M if m["filing_date"] and lo <= m["filing_date"] <= hi]
        O = [x for x in O if x["filing_date"] and lo <= x["filing_date"] <= hi]
        summ.append(["the client's sheet", cty.title(), "years compared", f"{lo} to {hi}", "years both sources cover"])
        mine, pairs, oo, om = match_client(O, M)
        agree_all = sum(1 for x, m in pairs if first_page(x["page"]) == first_page(m["page"])
                        and names_match(x["grantor"], m["grantor"]) and names_match(x["grantee"], m["grantee"]))
        vc = collections.Counter()
        for x, m in pairs:
            if x["agree"]:
                continue
            for f, v in field_votes(x, m).items():
                vc[v] += 1
                r1, r2 = (x["read1"] or {}).get(f), (x["read2"] or {}).get(f)
                vote_sheet.append([cty.title(), x["section"], x["township"], x["range"], x["filing_date"], f, r1, r2,
                                   m[f], v, x["s3_key"].rsplit("/", 1)[-1], x["page_no"], x["line_no"], x["row_id"]])
        C = cty.title()
        summ.append(["the client's sheet", C, "his lines in the sections he covers", len(M), ""])
        summ.append(["the client's sheet", C, "our lines in the same sections", len(mine), ""])
        summ.append(["the client's sheet", C, "matched (same section + filing date)", len(pairs),
                     f"{round(100 * len(pairs) / max(1, len(M)))}% of his lines"])
        summ.append(["the client's sheet", C, "matched and same page + both names", agree_all, ""])
        summ.append(["the client's sheet", C, "only in ours", len(oo), "lines we read that his sheet does not have"])
        summ.append(["the client's sheet", C, "only in his", len(om), "lines his sheet has that we did not read"])
        for v in ("read 1", "read 2", "both", "neither"):
            summ.append(["the client's sheet", C, f"our flagged fields: Client sides with {v}", vc[v], ""])
        for x in oo:
            sh.append([C, x["section"], x["township"], x["range"], x["filing_date"], "only ours", x["instrument_type"],
                       x["book"], x["page"], x["grantor"], x["grantee"], ", ".join(x["flags"] or []),
                       x["s3_key"].rsplit("/", 1)[-1], x["page_no"], x["line_no"]])
        for m in om:
            sh.append([C, m["section"], m["township"], m["range"], m["filing_date"], "only the client's",
                       m["instrument_type"], f"{m['btype']} {m['vol'] or ''}".strip(), m["page"], m["grantor"],
                       m["grantee"], "", "", "", ""])
        print(C, "Client", len(M), "ours", len(mine), "matched", len(pairs), "same", agree_all, "only ours", len(oo),
              "only his", len(om), dict(vc))

    # 2. Keith online vs index
    kidx = collections.defaultdict(set)
    have_sec = set()
    for x in rows:
        if x["county"] == "keith":
            k = (n(x["township"]), n(x["range"]), x["section"])
            have_sec.add(k)
            if x["filing_date"]:
                kidx[k].add(x["filing_date"])
    on = wb.create_sheet("Keith online vs index")
    on.append(["Source", "Instrument", "Filed", "Kind", "Section", "Township", "Range", "On the index?"])
    cnt = collections.Counter()
    seen = set()
    for src, no, filed, kname, t, r, s in online:
        k = (t, r, s)
        if k not in have_sec or (no, k) in seen or not filed or not kidx[k] or filed > max(kidx[k]):
            continue  # only documents filed while the handwritten index for that section was still kept
        seen.add((no, k))
        hit = filed in kidx[k]
        near = not hit and any(abs((filed - f).days) <= 3 for f in kidx[k]) if filed else False
        res = "yes" if hit else "date within 3 days" if near else "no"
        cnt[(src, res)] += 1
        if res != "yes":
            on.append([src, no, filed, kname, s, f"{t}N", f"{r}W", res])
    for (src, res), v in sorted(cnt.items()):
        summ.append(["Keith online records", "Keith", f"{src}: on the index = {res}", v,
                     "sections we have index pages for, filed before the index ends"])
    print("Keith online:", dict(cnt))

    # 3. Missing pages
    ms = wb.create_sheet("Missing pages")
    ms.append(["County", "Township", "Range", "Section", "Problem", "Detail"])
    by_twp = collections.defaultdict(lambda: collections.defaultdict(list))
    for x in rows:
        by_twp[(x["county"], x["township"], x["range"])][x["section"]].append(x)
    mcount = collections.Counter()
    for (cty, t, r), secs in sorted(by_twp.items(), key=lambda kv: tuple(str(v or "") for v in kv[0])):
        if not t or not r:
            continue
        secs = {s: L for s, L in secs.items() if s}
        last = {s: max((x["filing_date"] for x in L if x["filing_date"]), default=None) for s, L in secs.items()}
        lasts = sorted(v for v in last.values() if v)
        median = lasts[len(lasts) // 2] if lasts else None
        for s in range(1, 37):
            if s not in secs:
                ms.append([cty.title(), t, r, s, "no index lines", "page not received, not read, or a section with "
                           "no recorded documents"])
                mcount[(cty, "no lines")] += 1
            elif median and last[s] and (median - last[s]).days > 15 * 365:
                ms.append([cty.title(), t, r, s, "index ends early",
                           f"last filing {last[s]}, township median {median}: a later page may be missing"])
                mcount[(cty, "ends early")] += 1
    jobs = s3_json_lines(f"county-scans/_ai/tract-index/{a.run}/jobs_read.jsonl")
    for j in jobs:
        if j.get("read") == 1 and j.get("note"):
            ms.append([j["county"].title(), "", "", "", j["note"], f"{pathlib.Path(j['path']).name} page {j['page']}"])
            mcount[(j["county"], "unpaired half")] += 1
    for (cty, what), v in sorted(mcount.items()):
        summ.append(["Missing pages", cty.title(), what, v, "townships we have index pages for"])
    print("Missing:", dict(mcount))

    for ws in wb.worksheets:
        for cell in ws[1]:
            cell.font = Font(name="Arial", bold=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(45, max(9, len(str(col[0].value)) + 3))
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, dt.date):
                    cell.number_format = "yyyy-mm-dd"
    wb.save(a.out)
    print("->", a.out)


if __name__ == "__main__":
    main()
