"""Collect Register of Deeds records from the state deeds website for a list of township/section searches.

Runs on the admin server (the site only answers US addresses). Python 3.9 standard library only.

For each search in the plan:
  1. open the search page, post the Sec-Twn-Rng form, page through every results page (raw HTML saved);
  2. for each listed document whose legal lines touch a section in the plan, open its detail page once
     (raw HTML + parsed JSON saved);
  3. if the document type is in --pdf-types, download the scanned PDF once.
Everything is written under --out; already-saved detail pages and PDFs are skipped, so a stopped run
can simply be started again. Upload to S3 afterwards with `aws s3 sync` (see README.md).

Usage:
  python3 scrape_deeds.py --plan plan.json --out /var/lib/deeds/keith [--only T15N-R39W-S01] [--no-pdf] [--skip-pdf-types TD,DOT,...]
"""
import argparse
import datetime as dt
import hashlib
import html
import http.cookiejar
import json
import pathlib
import random
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://www.nebraskadeedsonline.us/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) records-research"

# Types whose scanned document we do NOT keep: loans (trust deeds, mortgages, reconveyances), liens, easements.
# Everything else (deeds, mineral deeds, leases, assignments, inheritance papers, unknown codes) is kept,
# so a type code we have not seen before is never silently missed.
DEFAULT_SKIP_PDF_TYPES = "TD,DOT,MOR,MTG,AMOR,DOR,PDOR,SUB,CL,ML,TL,FTL,STL,LIEN,UCC,EAS"


# ---------------------------------------------------------------- parsing (pure functions)

def clean(s):
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", html.unescape(s).replace("\xa0", " ")).strip()


def hidden_fields(page):
    return {n: html.unescape(v) for n, v in
            re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', page)}


def records_found(page):
    m = re.search(r"(\d[\d,]*)\s*Records Found", page)
    return int(m.group(1).replace(",", "")) if m else None


def parse_str(text):
    """'01-15-39  NE 1/4 ...' or 'S-T-R: 1-15-39 NE 1/4' -> (section, township, range, rest)."""
    m = re.match(r"\s*(?:S-T-R:\s*)?(\d{1,2})-(\d{1,3})-(\d{1,3})\b\s*(.*)$", text)
    if not m:
        return None, None, None, text.strip()
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4).strip()


def parse_results(page):
    """Rows of a results page: instrument, filing date, legal lines, grantors, grantees, type, detail link."""
    rows = []
    table = page[page.find('id="gvResults"'):]
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(tds) != 5:
            continue
        m = re.search(r"<a href=(document\.aspx\?[^>\s]+)>(\d{4}-\d+)</a>(?:<br\s*/?>)?\s*([\d/]+)?", tds[0])
        if not m:
            continue
        split = lambda cell: [clean(x) for x in re.split(r"<br\s*/?>", cell) if clean(x)]
        rows.append({
            "instrument_no": m.group(2),
            "filing_date": m.group(3),
            "detail_link": html.unescape(m.group(1)),
            "legal": split(tds[1]),
            "grantors": split(tds[2]),
            "grantees": split(tds[3]),
            "type_code": clean(tds[4]),
        })
    return rows


def next_page_arg(page, current):
    """The pager postback argument for page current+1 (numbers or '...'), or None on the last page."""
    want = f"Page${current + 1}"
    return want if f"&#39;{want}&#39;" in page or f"'{want}'" in page else None


def parse_detail(page):
    out = {}
    for label, key in [("Instrument", "instrument_no"), ("Instrument Date", "instrument_date"),
                       ("Instrument Type", "type_name"), ("Filing Date", "filing_date"),
                       ("Filing Time", "filing_time"), ("Instrument Remarks", "remarks")]:
        m = re.search(r"<label>" + re.escape(label) + r"</label>(.*?)</li>", page, re.S)
        out[key] = clean(m.group(1)) if m else None
    legal = []
    m = re.search(r"Legal Description<br\s*/?>\s*</div>(.*?)<div class=\"spacer\"", page, re.S)
    if m:
        for part in re.split(r"<br\s*/?>", m.group(1)):
            line = clean(part)
            if not line:
                continue
            if line.startswith("REMARKS:") and legal:
                legal[-1]["remarks"] = line[len("REMARKS:"):].strip()
                continue
            s, t, r, rest = parse_str(line)
            legal.append({"raw_line": line, "section": s, "township": t, "range": r,
                          "quarters": rest if s is not None else None, "remarks": None})
    out["legal"] = legal
    for role in ("Grantor", "Grantee"):
        m = re.search(r"<div class=\"text-label\">\s*" + role + r"<br\s*/?>\s*</div>(.*?)</div>", page, re.S)
        names = [clean(x) for x in re.split(r"<br\s*/?>", m.group(1))] if m else []
        out[role.lower() + "s"] = [n for n in names if n]
    out["has_document_button"] = 'name="btnDocument"' in page
    return out


def write_atomic(path, data):
    """Write to a temp file and rename, so a stopped run never leaves a half-written file behind."""
    tmp = path.with_name(path.name + ".part")
    if isinstance(data, str):
        tmp.write_text(data, encoding="utf-8")
    else:
        tmp.write_bytes(data)
    tmp.replace(path)


def pdf_complete(path):
    """True if the file is a whole PDF (starts with %PDF and has the end marker near the end)."""
    if not path.exists() or path.stat().st_size < 100:
        return False
    with open(path, "rb") as f:
        head = f.read(4)
        f.seek(-2048 if path.stat().st_size > 2048 else 0, 2)
        return head == b"%PDF" and b"%%EOF" in f.read()


# ---------------------------------------------------------------- website session

class Site:
    def __init__(self, county, delay, log):
        self.county, self.delay, self.log = county, delay, log
        self.requests = 0
        self.new_session()

    def new_session(self):
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self.opener.addheaders = [("User-Agent", USER_AGENT)]

    def fetch(self, url, data=None):
        """GET (or POST when data is given) with a polite pause and retries. Returns (final_url, ctype, bytes)."""
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        for attempt in range(4):
            time.sleep(self.delay + random.uniform(0, 0.5))
            try:
                with self.opener.open(url, data=body, timeout=120) as r:
                    self.requests += 1
                    return r.geturl(), r.headers.get("Content-Type", ""), r.read()
            except Exception as e:  # network errors, 5xx
                wait = (15, 60, 180, 0)[attempt]
                self.log(f"  retry {attempt + 1} after error: {e!r} (waiting {wait}s)")
                if attempt == 3:
                    raise
                time.sleep(wait)

    def text(self, url, data=None):
        u, _, b = self.fetch(url, data)
        return u, b.decode("latin-1")

    def search(self, township, rng, section=None):
        u, page = self.text(f"{BASE}search.aspx?county={self.county}")
        form = hidden_fields(page)
        form.update(txtSTR1="" if section is None else str(section), txtSTR2=str(township),
                    txtSTR3=str(rng), btnSubmit2="Submit")
        return self.text(f"{BASE}search.aspx?county={self.county}", form)

    def page(self, results_url, prev_page, arg):
        form = hidden_fields(prev_page)
        form.update(__EVENTTARGET="gvResults", __EVENTARGUMENT=arg)
        return self.text(results_url, form)


# ---------------------------------------------------------------- run

def label_of(s):
    return f"T{s['t']:02d}N-R{s['r']:02d}W" + (f"-S{s['s']:02d}" if s.get("s") else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", help="run just this search label, e.g. T15N-R39W-S01")
    ap.add_argument("--no-pdf", action="store_true")
    ap.add_argument("--skip-pdf-types", default=DEFAULT_SKIP_PDF_TYPES)
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between requests (minimum)")
    a = ap.parse_args()

    plan = json.loads(pathlib.Path(a.plan).read_text())
    out = pathlib.Path(a.out)
    for d in ("search", "detail", "pdf", "runs"):
        (out / d).mkdir(parents=True, exist_ok=True)
    wanted = {(t, r, s) for t, r, s in plan["sections"]}
    skip_pdf = {x.strip().upper() for x in a.skip_pdf_types.split(",") if x.strip()}
    want_pdf = (lambda code: False) if a.no_pdf else (lambda code: code.upper() not in skip_pdf)
    started = dt.datetime.now(dt.timezone.utc)
    logf = open(out / "runs" / f"{started:%Y%m%dT%H%M%SZ}.log", "a", encoding="utf-8")

    def log(msg):
        line = f"{dt.datetime.now(dt.timezone.utc):%H:%M:%S} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    site = Site(plan["county"], a.delay, log)
    summary = []
    for s in plan["searches"]:
        label = label_of(s)
        if a.only and a.only != label:
            continue
        sdir = out / "search" / label
        sdir.mkdir(exist_ok=True)
        log(f"search {label}")
        site.new_session()
        results_url, page = site.search(s["t"], s["r"], s.get("s"))
        found = records_found(page)
        rows, pno = [], 1
        details = pdfs = 0
        while True:
            (sdir / f"p{pno:03d}.html").write_text(page, encoding="utf-8")
            page_rows = parse_results(page)
            rows.extend(page_rows)
            for row in page_rows:
                d, p = handle_row(site, row, s, wanted, want_pdf, out, log)
                details += d
                pdfs += p
            arg = next_page_arg(page, pno)
            if not arg:
                break
            pno += 1
            results_url, page = site.page(results_url, page, arg)
            if f"{pno}</span>" not in page and records_found(page) != found:
                raise SystemExit(f"STOP: page {pno} of {label} did not load as expected")
        result = {"search": s, "label": label, "searched_at": started.isoformat(), "records_found": found,
                  "records_saved": len(rows), "pages": pno, "rows": rows}
        (sdir / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
        ok = "OK" if found == len(rows) else "MISMATCH"
        log(f"  {label}: found {found}, saved {len(rows)} [{ok}], pages {pno}, "
            f"new details {details}, new pdfs {pdfs}, requests so far {site.requests}")
        summary.append((label, found, len(rows), ok))
    log("done: " + "; ".join(f"{l} {f}/{n} {ok}" for l, f, n, ok in summary))
    if any(ok != "OK" for *_, ok in summary):
        sys.exit(1)


def handle_row(site, row, search, wanted, want_pdf, out, log):
    """Fetch detail (and PDF) for one listed document if it touches our sections. Returns (new_detail, new_pdf)."""
    inst = row["instrument_no"]
    touches = False
    for line in row["legal"]:
        sec, t, r, _ = parse_str(line)
        if (t, r, sec) in wanted:
            touches = True
    if not touches:
        return 0, 0
    year = inst[:4]
    ddir, pdir = out / "detail" / year, out / "pdf" / year
    ddir.mkdir(exist_ok=True)
    pdir.mkdir(exist_ok=True)
    jpath, hpath, ppath = ddir / f"{inst}.json", ddir / f"{inst}.html", pdir / f"{inst}.pdf"
    new_d = new_p = 0
    if jpath.exists():
        info = json.loads(jpath.read_text())
    else:
        url, page = site.text(BASE + row["detail_link"])
        info = parse_detail(page)
        if info.get("instrument_no") != inst:
            log(f"  WARN detail page for {inst} shows {info.get('instrument_no')!r}; skipped")
            return 0, 0
        info.update(type_code=row["type_code"], list_filing_date=row["filing_date"], detail_url=url,
                    fetched_at=dt.datetime.now(dt.timezone.utc).isoformat())
        write_atomic(hpath, page)
        write_atomic(jpath, json.dumps(info, indent=1))
        new_d = 1
        info["_page"] = page
    if (want_pdf(row["type_code"]) and not pdf_complete(ppath) and info.get("has_document_button")
            and info.get("pdf_status") != "unavailable"):
        page = info.pop("_page", None)
        url = info["detail_url"]
        if page is None:
            url, page = site.text(url)
        form = hidden_fields(page)
        form["btnDocument"] = ""
        _, ctype, data = site.fetch(url, form)
        if data[:4] == b"%PDF":
            write_atomic(ppath, data)
            info.update(pdf_status="saved", pdf_sha256=hashlib.sha256(data).hexdigest(), pdf_bytes=len(data))
            new_p = 1
        else:
            # The site sends some documents back to its home page every time (no scan on file).
            info["pdf_status"] = "unavailable"
            log(f"  no scan for {inst}: site returned {ctype or 'unknown'} ({len(data)} bytes)")
        info.pop("_page", None)
        write_atomic(jpath, json.dumps(info, indent=1))
    return new_d, new_p


if __name__ == "__main__":
    main()
