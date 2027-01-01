"""Phase B runsheets: for every section of the Prospect C buy area (Keith + Arthur), build the mineral runsheet and
the current mineral owners, and write them to deeds.runsheet_line / deeds.mineral_owner_current (migration 019).

Inputs
  deeds.tract_index_row      the tract index lines (Step 1), one per recorded document per section
  Arthur deed books 7-8      AI answers in S3 county-scans/_ai/og-books/<deed run>/documents.jsonl (og_books.py)
  Arthur O&G books 4-5       deeds.lease_document, county 005 (load_og_books.py)
  Keith online records       deeds.instrument + legal + party (+ AI summaries, migration 008) and
                             deeds.lease_document, county 101 (1988 onward, Tier 2 area only)

How
  1. Each index line is matched to the document the AI read: Arthur by book + page ("Deed 7" 103 -> deed book 7,
     book page 103; "O&G 4" 40-41 -> O&G 4/40), Keith by filing date + section (online records have no book/page).
     Matched lines take who/whom, what passed (conveys), the mineral share and any reservation from the reading.
  2. Documents that were read and name the section but are not in the index are added too (review flag).
  3. Current owners (a screen, not title opinion): people who kept minerals by a reservation, received them by a
     mineral deed / conveyance, or filed a claim of mineral interest. An
     owner who later conveyed all of the interest is dropped. A lease or assignment does not create an owner; it only
     counts as a later act of an owner already found (lessor or assignor name matches). last_filing = the owner's latest recorded mineral
     act (lease, mineral deed, claim, assignment, reservation). Dormant screen (Neb. Rev. Stat. 57-229, 23 years):
     candidate = minerals severed and nothing recorded by this owner in 23 years; active = within 23 years.
     Every owner row needs_review: names are matched loosely and shares are not added up yet.

Usage (code folder, tunnel open; loader rights to write):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python tools/title/build_runsheets_b.py \
      --index-run full-20261230 keith-sheet-20261228 --deed-run deed-20261231 --run rs-20261231 --out ..\\data_check\\Runsheets_B.xlsx
  [--dry-run]  build and write the Excel only, no database changes
"""
import argparse
import collections
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dbconn  # noqa: E402
from load_tract_index import kind  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

BUCKET = "landco-documents-123456789012"
DORMANT_YEARS = 23
MINERAL_ACT = {"mdeed", "claim", "lease", "asg"}  # index kind groups that are a mineral owner's own recorded act
FILLER = {"A", "AN", "THE", "SINGLE", "PERSON", "HUSBAND", "WIFE", "ETAL", "ET", "AL", "ETUX", "UX", "HIS", "HER",
          "AS", "OF", "TRUSTEE", "TRUSTEES", "SUCCESSOR", "PERSONAL", "REPRESENTATIVE", "ESTATE", "DECEASED", "INC",
          "LLC", "CO", "COMPANY", "CORPORATION", "CORP", "A", "MARRIED", "WIDOW", "WIDOWER", "JOINT", "TENANTS",
          "TENANT", "COMMON", "IN", "WITH", "RIGHT", "SURVIVORSHIP", "INDIVIDUALLY", "AND", "JR", "SR", "MR", "MRS"}

AREA_SQL = """
SELECT DISTINCT ON (p.county_fips, p.township, p.range, p.section)
       p.county_fips, p.township, p.range, p.section, a.prospect, a.tier
FROM gis.area_of_interest a JOIN core.parcel p ON ST_Intersects(p.geom, a.geom)
WHERE a.kind = 'prospect' AND p.county_fips IN ('101', '005') AND p.section IS NOT NULL
ORDER BY p.county_fips, p.township, p.range, p.section, a.tier"""
INDEX_SQL = """
SELECT row_id, county, township, range, section, s3_key, page_no, line_no, tract, instrument_type, book, page,
       instrument_date, filing_date, grantor, grantee, remarks, agree, flags
FROM deeds.tract_index_row WHERE run_label = ANY(%s) AND section IS NOT NULL"""


# ---------- small helpers ----------
def mkind(v, book=""):
    """kind() group, made stricter for mineral work: a quit claim deed is a deed, not a mineral claim; a
    'Conveyance' or deed recorded in an Arthur O&G book is a mineral conveyance."""
    k = kind(v)
    low = (v or "").lower()
    if k == "claim" and re.search(r"quit|\bq\.?\s?c\b|disclaim", low):
        k = "deed"
    if k == "deed" and re.match(r"\s*o\s*[&+]\s*g", (book or "").lower()):
        k = "mdeed"
    return k


def num(v):
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else None


def iso(v):
    try:
        return dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def book_key(book, page):
    """Index book/page -> ('deed'|'og'|other, volume, first page) for Arthur, e.g. ('Deed 7','103-104')."""
    m = re.match(r"\s*(DEED|O\s*[&+]\s*G|MISC|MTG|MORT)\w*\s*(\d+)", (book or "").upper())
    p = num(page)
    if not m or p is None:
        return None
    s = m.group(1)
    s = "og" if "G" in s and "O" in s and s.startswith("O") else s.lower()
    return s, int(m.group(2)), p


def names(text):
    """Split a party string into person/company names (normalised token tuples)."""
    out = []
    for part in re.split(r";|\n", text or ""):
        part = re.sub(r"&", " AND ", part.upper())
        bits = [b for b in re.split(r"\bAND\b", part) if b.strip()]
        toks = [[t for t in re.sub(r"[^A-Z0-9 ]", " ", b).split() if t not in FILLER] for b in bits]
        toks = [t for t in toks if t]
        for i, t in enumerate(toks):  # "JOHN AND MARY SMITH" -> JOHN SMITH, MARY SMITH
            if len(t) == 1 and i + 1 < len(toks) and len(toks[i + 1]) >= 2:
                t = t + [toks[i + 1][-1]]
            out.append(tuple(t))
    return [n for n in out if n]


def same(a, b):
    A, B = set(a), set(b)
    if A == B:
        return True
    k = min(len(A), len(B))
    return k >= 2 and len(A & B) / k >= 0.75


def share_num(s):
    s = (s or "").lower()
    if s.strip() in ("all", "100%", "all minerals"):
        return 1.0
    m = re.fullmatch(r"\s*(?:an?\s+)?(?:undivided\s+)?(\d+)\s*/\s*(\d+)\s*(?:interest)?\s*", s)
    if m and 0 < int(m.group(1)) <= int(m.group(2)):
        return int(m.group(1)) / int(m.group(2))
    return None


def acres(quarters):
    """Plain aliquot parts only: '' = whole section 640; 'NE 1/4' 160; 'SW 1/4 NE 1/4' 40; 'N 1/2' 320."""
    q = (quarters or "").upper().strip()
    if not q:
        return 640.0
    if "PT" in q or "LOT" in q or "EXC" in q:
        return None
    total = 0.0
    for part in re.split(r",|\bAND\b", q):
        fr = re.findall(r"1/(2|4)", part)
        if not fr:
            return None
        a = 640.0
        for f in fr:
            a /= int(f)
        total += a
    return total or None


# ---------- documents read by the AI ----------
def load_deed_books(run):
    """Arthur deed book answers from S3 -> list of dicts."""
    if not run:
        return []
    src = f"s3://{BUCKET}/county-scans/_ai/og-books/{run}/documents.jsonl"
    with tempfile.TemporaryDirectory() as tmp:
        f = pathlib.Path(tmp) / "d.jsonl"
        r = subprocess.run(["aws", "s3", "cp", src, str(f), "--profile", dbconn.PROFILE, "--region", dbconn.REGION,
                            "--only-show-errors"], capture_output=True, text=True)
        if r.returncode:
            print("WARNING: deed book answers not found:", src, r.stderr.strip()[:200])
            return []
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    docs = []
    for r in rows:
        x = r.get("result") or {}
        bp = next((p for p in r.get("book_pages", []) if re.fullmatch(r"\d+", p or "")), None)
        res = "; ".join(f"{v.get('kept_by') or 'grantors'} kept {v.get('share') or '?'} {v.get('what') or ''}".strip()
                        for v in x.get("reservations") or [])
        docs.append(dict(
            source="deed_book", set="deed", volume=int(r["book"]),
            pages=[int(p) for p in r.get("book_pages", []) if re.fullmatch(r"\d+", p or "")],
            ref=f"Deed {r['book']}/{bp or 'scan ' + str(r['pages'][0])}", kind=x.get("document_kind", ""),
            grantor=x.get("grantors", ""), grantee=x.get("grantees", ""), filing=iso(x.get("filing_date_iso")),
            signed=iso(x.get("instrument_date_iso")), conveys=x.get("conveys", ""),
            share=x.get("mineral_share_conveyed", ""), reservation=res, reservations=x.get("reservations") or [],
            land=[(num(l.get("township")), num(l.get("range")), num(l.get("section")), l.get("quarters") or "")
                  for l in x.get("legal_lines") or []],
            review=bool(x.get("needs_review")), review_reason=x.get("review_reason", ""),
            summary=x.get("summary", ""), county="005"))
    return docs


def load_db_docs(c):
    docs = []
    # Arthur O&G books and Keith leases (deeds.lease_document)
    for (fips, no, filing, grantors, grantees, legal, dkind, review, det) in c.execute(
            "SELECT county_fips, instrument_no, filing_date, grantors, grantees, legal, document_kind, needs_review,"
            " ai_details FROM deeds.lease_document WHERE county_fips IN ('005', '101')"):
        det = det or {}
        tr = det.get("transfer") or {}
        is_lease = (dkind or "").lower().startswith("oil and gas lease")
        conveys = "Oil and gas lease" if is_lease else ("Minerals only" if "mineral deed" in (dkind or "").lower()
                                                         else (dkind or ""))
        pages = [int(p) for p in det.get("book_pages") or [] if re.fullmatch(r"\d+", str(p or ""))]
        if fips == "005" and not pages:
            pages = [num(no.split("/")[-1])] if num(no.split("/")[-1]) else []
        docs.append(dict(
            source="og_book" if fips == "005" else "keith_online", set="og", volume=num(det.get("book")),
            pages=pages, ref=no, kind=dkind or "", grantor="; ".join(grantors or []) or tr.get("from", ""),
            grantee="; ".join(grantees or []) or tr.get("to", ""), filing=filing,
            signed=iso(det.get("lease_date_iso")), conveys=conveys, share=tr.get("share", ""), reservation="",
            reservations=[], land=[(num(l.get("township")), num(l.get("range")), num(l.get("section")),
                                    l.get("quarters") or "") for l in legal or []],
            review=bool(review), review_reason=det.get("review_reason", ""), summary="", county=fips,
            lease=is_lease))
    # Keith online deeds (deeds.instrument + legal + party)
    legal = collections.defaultdict(list)
    for no, t, r, s, q in c.execute("SELECT instrument_no, township, range, section, quarters FROM deeds.legal "
                                    "WHERE county_fips = '101'"):
        legal[no].append((t, r, s, q or ""))
    party = collections.defaultdict(lambda: {"grantor": [], "grantee": []})
    for no, role, name in c.execute("SELECT instrument_no, role, name FROM deeds.party WHERE county_fips = '101' "
                                    "ORDER BY instrument_no, role, position"):
        party[no][role].append(name)
    have = {d["ref"] for d in docs}
    for no, filing, signed, tname, summ, det in c.execute(
            "SELECT instrument_no, filing_date, instrument_date, type_name, ai_summary, ai_details "
            "FROM deeds.instrument WHERE county_fips = '101'"):
        if no in have:
            continue
        det = det or {}
        mc, sc = det.get("minerals_conveyed", ""), det.get("surface_conveyed", "")
        res = det.get("reservations") or []
        conveys = ("Surface only (minerals kept or excepted)" if sc == "Yes" and mc == "None" else
                   "Part of the minerals" if sc == "Yes" and mc == "Part" else
                   "Surface and minerals" if sc == "Yes" and mc == "All" else
                   "Minerals only" if sc != "Yes" and mc in ("All", "Part") else (det and "Not a conveyance") or "")
        docs.append(dict(
            source="keith_online", set="", volume=None, pages=[], ref=no, kind=det.get("document_kind") or tname,
            grantor="; ".join(party[no]["grantor"]), grantee="; ".join(party[no]["grantee"]), filing=filing,
            signed=signed, conveys=conveys, share=mc if mc not in ("Not applicable",) else "",
            reservation="; ".join(f"{v.get('reserved_by') or 'grantors'} kept {v.get('share') or '?'}" for v in res),
            reservations=[{"kept_by": v.get("reserved_by", ""), "share": v.get("share", ""),
                           "what": v.get("duration", "")} for v in res],
            land=legal[no], review=bool(det.get("review_reason")), review_reason=det.get("review_reason", ""),
            summary=summ or "", county="101"))
    return docs


# ---------- build ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index-run", nargs="+", required=True,
                    help="one or more index runs, e.g. full-20261230 keith-sheet-20261228")
    ap.add_argument("--deed-run", default="")
    ap.add_argument("--run", required=True, help="run_label written to the 019 tables")
    ap.add_argument("--out", required=True, help="Excel review file")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    today = dt.date.today()

    with dbconn.connect("landco_readonly") as c:
        area = {(f, t, r, s): (p, tier) for f, t, r, s, p, tier in c.execute(AREA_SQL)}
        cur = c.execute(INDEX_SQL, (list(a.index_run),))
        cols = [d.name for d in cur.description]
        idx = [dict(zip(cols, r)) for r in cur.fetchall()]
        docs = load_db_docs(c)
    docs += load_deed_books(a.deed_run)

    # lookups: Arthur by (set, volume, page); everything by (fips, t, r, s) for the section and Keith date match
    by_page, by_sec = {}, collections.defaultdict(list)
    for d in docs:
        if d["county"] == "005" and d["volume"]:
            for p in d["pages"]:
                by_page.setdefault((d["set"], d["volume"], p), d)
        for (t, r, s, q) in d["land"]:
            if t and r and s:
                by_sec[(d["county"], t, r, s)].append((d, q))

    lines = collections.defaultdict(list)
    for x in idx:
        fips = "101" if x["county"] == "keith" else "005"
        k = (fips, num(x["township"]), num(x["range"]), x["section"])
        if k not in area:
            continue
        d = q = None
        if fips == "005":
            bk = book_key(x["book"], x["page"])
            if bk:
                d = by_page.get(bk)
        elif x["filing_date"]:
            cands = [(dd, qq) for dd, qq in by_sec.get(k, []) if dd["filing"] == x["filing_date"]]
            if cands:
                ki = mkind(x["instrument_type"])
                d, q = next(((dd, qq) for dd, qq in cands if mkind(dd["kind"]) == ki), (None, None))
        if d and q is None:
            q = next((qq for dd, qq in by_sec.get(k, []) if dd is d), "")
        lines[k].append(dict(x=x, d=d, quarters=q or ""))

    used = {id(l["d"]) for L in lines.values() for l in L if l["d"]}
    extra = 0
    for k, lst in by_sec.items():
        if k not in area:
            continue
        for d, q in lst:
            if id(d) not in used and d["source"] in ("deed_book", "og_book", "keith_online"):
                lines[k].append(dict(x=None, d=d, quarters=q))
                extra += 1

    # rows for deeds.runsheet_line
    out_lines, owners = [], {}
    stats = collections.Counter()
    for k in sorted(area):
        fips, t, r, s = k
        L = sorted(lines.get(k, []), key=lambda l: ((l["x"] or {}).get("filing_date") or (l["d"] or {}).get("filing")
                                                     or dt.date(9999, 1, 1)))
        stats["sections"] += 1
        stats["no_index" if not any(l["x"] for l in L) else "with_index"] += 1
        sec_owners = {}   # name tuple -> owner record
        severed = False
        for seq, l in enumerate(L, 1):
            x, d = l["x"] or {}, l["d"]
            filing = x.get("filing_date") or (d and d["filing"])
            g_from = (d and d["grantor"]) or x.get("grantor") or ""
            g_to = (d and d["grantee"]) or x.get("grantee") or ""
            kg = mkind(x.get("instrument_type") or (d and d["kind"]), x.get("book") or "")
            reasons = []
            if x and not x.get("agree"):
                reasons.append("index reads differ")
            if d and d["review"]:
                reasons.append("document: " + (d["review_reason"] or "flagged by the reading")[:120])
            if not x:
                reasons.append("read document not found in the tract index")
            if x and not d and kg in MINERAL_ACT | {"deed"}:
                reasons.append("document not read")
            src = d["source"] if d else "index"
            stats["line_" + src] += 1
            out_lines.append(dict(
                run_label=a.run, county_fips=fips, township=t, range=r, section=s, seq=seq, filing_date=filing,
                instrument_date=x.get("instrument_date") or (d and d["signed"]), book=x.get("book"),
                page=x.get("page"), kind=x.get("instrument_type") or (d and d["kind"]), grantor=g_from[:2000],
                grantee=g_to[:2000], tract=x.get("tract") or l["quarters"], conveys=d and d["conveys"],
                mineral_share=d and d["share"], reservation=d and d["reservation"], source=src,
                index_row_id=x.get("row_id"), document_ref=d and d["ref"],
                details=Jsonb({"summary": d["summary"], "kind_group": kg, "flags": x.get("flags") or []} if d else
                              {"kind_group": kg, "flags": x.get("flags") or []}),
                needs_review=bool(reasons), review_reason="; ".join(reasons) or None))

            # ---- mineral owners ----
            conv = (d and d["conveys"]) or ""
            acts = []  # (name, role) that count as the owner's own mineral act
            if d and d["reservations"]:
                severed = True
                for v in d["reservations"]:
                    who = v.get("kept_by") or g_from
                    for n in names(who):
                        acts.append((n, "reserved", v.get("share", ""), d["ref"]))
            if conv in ("Minerals only", "Royalty only") or (not d and kg == "mdeed"):
                severed = True
                share = (d and d["share"]) or ""
                for n in names(g_from):  # grantor gives up the share (drop if all / unknown)
                    for key in list(sec_owners):
                        if same(key, n) and (share_num(share) in (None, 1.0)):
                            sec_owners[key]["gone"] = filing
                for n in names(g_to):
                    acts.append((n, "received", share, (d and d["ref"]) or f"{x.get('book')}/{x.get('page')}"))
            if kg == "claim":
                severed = True
                for n in names(g_from or g_to):
                    acts.append((n, "claim", "", (d and d["ref"]) or f"{x.get('book')}/{x.get('page')}"))
            if kg == "lease" or (d and d.get("lease")):
                for n in names(g_from):
                    acts.append((n, "lessor", "", (d and d["ref"]) or f"{x.get('book')}/{x.get('page')}"))
            if kg == "asg":
                for n in names(g_from):  # assignor of a mineral/royalty interest also acts on it
                    acts.append((n, "assignor", "", (d and d["ref"]) or f"{x.get('book')}/{x.get('page')}"))
            for n, role, share, ref in acts:
                key = next((kk for kk in sec_owners if same(kk, n)), None)
                if key is None and role in ("lessor", "assignor"):
                    continue  # a lease only extends a known owner's last filing; it does not create an owner
                key = key or n
                o = sec_owners.setdefault(key, dict(owner=" ".join(n).title(), roles=[], share=[], ref=ref,
                                                    first=filing, last=None, gone=None, quarters=l["quarters"]))
                o["roles"].append(role)
                if share:
                    o["share"].append(share)
                if filing and (o["last"] is None or filing > o["last"]):
                    o["last"] = filing
                if role in ("reserved", "received"):
                    o["gone"] = None if (o["gone"] and filing and filing > o["gone"]) else o["gone"]
        for key, o in sec_owners.items():
            if o["gone"]:
                stats["owners_conveyed_away"] += 1
                continue
            sev = True
            years = round((today - o["last"]).days / 365.25, 1) if o["last"] else None
            if o["last"] is None:
                screen, why = "unknown", "no filing date read"
            elif years > DORMANT_YEARS:
                screen, why = "candidate", f"last recorded mineral act {o['last']} ({years} years ago)"
            else:
                screen, why = "active", f"last recorded mineral act {o['last']} ({years} years ago)"
            why += "; how: " + ", ".join(sorted(set(o["roles"])))
            sh = o["share"][0] if o["share"] else ""
            shn = share_num(sh)
            ac = acres(o["quarters"])
            stats["owner_" + screen.replace(" ", "_")] += 1
            owners[(fips, t, r, s, o["quarters"][:200], o["owner"][:300])] = dict(
                run_label=a.run, county_fips=fips, township=t, range=r, section=s, tract=o["quarters"][:200],
                owner=o["owner"][:300], share_text=" | ".join(dict.fromkeys(o["share"]))[:500] or None,
                share=round(shn, 6) if shn else None,
                net_mineral_acres=round(shn * ac, 2) if shn and ac else None, severed=sev, from_ref=o["ref"],
                last_filing=o["last"], dormant_screen=screen, reason=why, needs_review=True)
    stats["extra_read_docs"] = extra

    print(dict(stats))
    print(f"runsheet lines: {len(out_lines)}, current owner rows: {len(owners)}")
    write_excel(a.out, area, out_lines, list(owners.values()))
    if a.dry_run:
        print("dry run: database not changed")
        return
    cols_l = list(out_lines[0].keys())
    cols_o = list(next(iter(owners.values())).keys())
    with dbconn.connect("landco_loader") as c:
        with c.cursor() as cur:
            cur.execute("DELETE FROM deeds.runsheet_line WHERE run_label = %s", (a.run,))
            cur.execute("DELETE FROM deeds.mineral_owner_current WHERE run_label = %s", (a.run,))
            cur.executemany(f"INSERT INTO deeds.runsheet_line ({', '.join(cols_l)}) VALUES "
                            f"({', '.join(['%s'] * len(cols_l))})", [tuple(r[k] for k in cols_l) for r in out_lines])
            cur.executemany(f"INSERT INTO deeds.mineral_owner_current ({', '.join(cols_o)}) VALUES "
                            f"({', '.join(['%s'] * len(cols_o))})",
                            [tuple(r[k] for k in cols_o) for r in owners.values()])
        c.commit()
    print("written to deeds.runsheet_line and deeds.mineral_owner_current, run", a.run)


def write_excel(path, area, out_lines, owners):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    sm = wb.active
    sm.title = "Sections"
    sm.append(["County", "Section", "Township", "Range", "Prospect", "Tier", "Runsheet lines", "Documents read",
               "Lines to review", "Mineral owners found", "Dormant candidates", "Active owners"])
    by = collections.defaultdict(list)
    for l in out_lines:
        by[(l["county_fips"], l["township"], l["range"], l["section"])].append(l)
    ob = collections.defaultdict(list)
    for o in owners:
        ob[(o["county_fips"], o["township"], o["range"], o["section"])].append(o)
    for k in sorted(area):
        L, O = by.get(k, []), ob.get(k, [])
        sm.append(["Keith" if k[0] == "101" else "Arthur", k[3], f"{k[1]}N", f"{k[2]}W", area[k][0], area[k][1],
                   len(L), sum(1 for l in L if l["source"] != "index"), sum(1 for l in L if l["needs_review"]),
                   len(O), sum(1 for o in O if o["dormant_screen"] == "candidate"),
                   sum(1 for o in O if o["dormant_screen"] == "active")])
        if any(o["dormant_screen"] == "candidate" for o in O):
            for cell in sm[sm.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    rs = wb.create_sheet("Runsheet")
    rs.append(["County", "Section", "Township", "Range", "#", "Filed", "Signed", "Kind", "Book", "Page", "From", "To",
               "Land", "What passed", "Mineral share", "Reservation", "Source", "Document", "Review", "Why review"])
    for l in out_lines:
        rs.append(["Keith" if l["county_fips"] == "101" else "Arthur", l["section"], f"{l['township']}N",
                   f"{l['range']}W", l["seq"], l["filing_date"], l["instrument_date"], l["kind"], l["book"], l["page"],
                   l["grantor"], l["grantee"], l["tract"], l["conveys"], l["mineral_share"], l["reservation"],
                   l["source"], l["document_ref"], "Yes" if l["needs_review"] else "", l["review_reason"]])
    ow = wb.create_sheet("Owners")
    ow.append(["County", "Section", "Township", "Range", "Land", "Owner", "Share (as written)", "Share", "Net mineral acres",
               "Severed", "From document", "Last filing", "Dormant screen", "Why"])
    for o in owners:
        ow.append(["Keith" if o["county_fips"] == "101" else "Arthur", o["section"], f"{o['township']}N",
                   f"{o['range']}W", o["tract"], o["owner"], o["share_text"], o["share"], o["net_mineral_acres"],
                   {True: "Yes", False: "No"}.get(o["severed"], ""), o["from_ref"], o["last_filing"],
                   o["dormant_screen"], o["reason"]])
        if o["dormant_screen"] == "candidate":
            for cell in ow[ow.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    for ws in (sm, rs, ow):
        for cell in ws[1]:
            cell.font = Font(name="Arial", bold=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(40, max(9, len(str(col[0].value)) + 3))
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, dt.date):
                    cell.number_format = "yyyy-mm-dd"
    wb.save(path)
    print("Excel:", path)


if __name__ == "__main__":
    main()
