"""County-wide sweep for oil & gas lease documents, month by month, all document types.

Why a full sweep: the deeds website cannot search by the types whose code contains "&" ("O&G" = oil & gas lease,
"RATO&G" = ratification) - it returns 0 or a server error. So we list every document recorded in each month
(Advanced search, date range, all types), read the Type column of the results list, and open only the rows
whose type is in OPEN_TYPES. Scans are downloaded only for PDF_TYPES (oil & gas). Every list row is kept in
result.json, so other types can be looked at later without searching again.

Same folder layout as scrape_deeds.py (search/<label>/, detail/<year>/, pdf/<year>/, runs/), so build_index.py
and load_deeds.py work on the output unchanged. Resumable: a month whose result.json is complete is skipped,
saved detail pages and PDFs are not fetched again.

Runs on the admin server (Python 3.9 standard library). Usage:
  python3 sweep_leases.py --county 68 --out /var/lib/deeds/keith_leases [--from 1988-01] [--to 2026-12]
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import sys

import scrape_deeds as sd

# Oil & gas documents: open the record and download the scan.
PDF_TYPES = {"O&G", "RATO&G", "AOGL", "ROGL", "COGL", "OGBOS", "SOG"}
# General lease documents: open the record (details only) - some oil & gas leases are indexed this way.
DETAIL_ONLY_TYPES = {"LEAS", "MOL", "FAMOL", "LAGREE", "NOLA", "OTL", "ALA", "ASSLSE", "MTOL", "LSETRM",
                     "ROL", "CANCEL", "RLQL"}
OPEN_TYPES = PDF_TYPES | DETAIL_ONLY_TYPES


def months(start, end):
    y, m = start
    while (y, m) <= end:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def last_day(y, m):
    return ((dt.date(y + (m == 12), m % 12 + 1, 1)) - dt.timedelta(days=1)).day


def search_month(site, y, m):
    """Advanced search, all document types, one month. Returns (results_url, first page)."""
    url = f"{sd.BASE}search.aspx?county={site.county}"
    _, page = site.text(url)
    form = sd.hidden_fields(page)
    form.update(__EVENTTARGET="btnAdvanced2", __EVENTARGUMENT="")
    _, page = site.text(url, form)
    form = sd.hidden_fields(page)
    form.update(rdoType="rdoDocumentType", cmbMonth1=f"{m:02d}", cmbDay1="01", cmbYear1=str(y),
                cmbMonth2=f"{m:02d}", cmbDay2=f"{last_day(y, m):02d}", cmbYear2=str(y), btnSubmit3="Submit")
    return site.text(url, form)


def open_document(site, row, out, want_pdf, log):
    """Detail page (+ scan) for one listed document. Returns (new_detail, new_pdf)."""
    inst, year = row["instrument_no"], row["instrument_no"][:4]
    ddir, pdir = out / "detail" / year, out / "pdf" / year
    ddir.mkdir(exist_ok=True)
    pdir.mkdir(exist_ok=True)
    jpath, hpath, ppath = ddir / f"{inst}.json", ddir / f"{inst}.html", pdir / f"{inst}.pdf"
    new_d = new_p = 0
    page = None
    if jpath.exists():
        info = json.loads(jpath.read_text())
    else:
        url, page = site.text(sd.BASE + row["detail_link"])
        info = sd.parse_detail(page)
        if info.get("instrument_no") != inst:
            log(f"  WARN detail page for {inst} shows {info.get('instrument_no')!r}; skipped")
            return 0, 0
        info.update(type_code=row["type_code"], list_filing_date=row["filing_date"], detail_url=url,
                    fetched_at=dt.datetime.now(dt.timezone.utc).isoformat())
        sd.write_atomic(hpath, page)
        sd.write_atomic(jpath, json.dumps(info, indent=1))
        new_d = 1
    if (want_pdf and not sd.pdf_complete(ppath) and info.get("has_document_button")
            and info.get("pdf_status") != "unavailable"):
        url = info["detail_url"]
        if page is None:
            url, page = site.text(url)
        form = sd.hidden_fields(page)
        form["btnDocument"] = ""
        _, ctype, data = site.fetch(url, form)
        if data[:4] == b"%PDF":
            sd.write_atomic(ppath, data)
            info.update(pdf_status="saved", pdf_sha256=hashlib.sha256(data).hexdigest(), pdf_bytes=len(data))
            new_p = 1
        else:
            info["pdf_status"] = "unavailable"
            log(f"  no scan for {inst}: site returned {ctype or 'unknown'} ({len(data)} bytes)")
        sd.write_atomic(jpath, json.dumps(info, indent=1))
    return new_d, new_p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county", required=True, help="deeds-site county number (Keith = 68)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--from", dest="start", default="1988-01")
    ap.add_argument("--to", dest="end", default=f"{dt.date.today():%Y-%m}")
    ap.add_argument("--delay", type=float, default=1.5)
    a = ap.parse_args()
    start = tuple(int(x) for x in a.start.split("-"))
    end = tuple(int(x) for x in a.end.split("-"))
    out = pathlib.Path(a.out)
    for d in ("search", "detail", "pdf", "runs"):
        (out / d).mkdir(parents=True, exist_ok=True)
    started = dt.datetime.now(dt.timezone.utc)
    logf = open(out / "runs" / f"{started:%Y%m%dT%H%M%SZ}.log", "a", encoding="utf-8")

    def log(msg):
        line = f"{dt.datetime.now(dt.timezone.utc):%H:%M:%S} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    site = sd.Site(a.county, a.delay, log)
    bad, total_rows, total_open = [], 0, 0
    for y, m in months(start, end):
        label = f"M{y}-{m:02d}"
        sdir = out / "search" / label
        res_path = sdir / "result.json"
        if res_path.exists():
            r = json.loads(res_path.read_text())
            if r["records_found"] == r["records_saved"]:
                continue
        sdir.mkdir(exist_ok=True)
        site.new_session()
        results_url, page = search_month(site, y, m)
        found = sd.records_found(page) or 0
        rows, pno, opened, pdfs = [], 1, 0, 0
        while True:
            (sdir / f"p{pno:03d}.html").write_text(page, encoding="utf-8")
            page_rows = sd.parse_results(page)
            rows.extend(page_rows)
            for row in page_rows:
                code = row["type_code"].upper()
                if code in OPEN_TYPES:
                    d, p = open_document(site, row, out, code in PDF_TYPES, log)
                    opened += 1
                    pdfs += p
            arg = sd.next_page_arg(page, pno)
            if not arg or found == 0:
                break
            pno += 1
            results_url, page = site.page(results_url, page, arg)
        result = {"search": {"from": f"{y}-{m:02d}-01", "to": f"{y}-{m:02d}-{last_day(y, m):02d}",
                             "types": "all"},
                  "label": label, "searched_at": started.isoformat(), "records_found": found,
                  "records_saved": len(rows), "pages": pno, "rows": rows}
        sd.write_atomic(res_path, json.dumps(result, indent=1))
        ok = "OK" if found == len(rows) else "MISMATCH"
        if ok != "OK":
            bad.append(label)
        total_rows += len(rows)
        total_open += opened
        log(f"{label}: found {found}, saved {len(rows)} [{ok}], pages {pno}, lease-type {opened}, "
            f"new pdfs {pdfs}, requests {site.requests}")
    log(f"done: {total_rows} rows listed, {total_open} lease-type documents opened; "
        f"mismatched months: {', '.join(bad) or 'none'}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
