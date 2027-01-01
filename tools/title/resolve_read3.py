"""Settle the tract index lines where reads 1 and 2 disagree, with the third read (batch_tract_index.py plan-read3).

For every flagged line of deeds.tract_index_row (run --run): the third read of the same page is aligned to read 1
by content (same as the loader), and for each field the two reads disagree on, the value two of the three reads
give wins. A line where every disputed field is settled becomes agree = true with the flag 'settled_by_read3';
otherwise it keeps agree = false and gets 'read3_differs:<fields>' (settled fields are still corrected).
The third read itself stays in S3 (county-scans/_ai/tract-index/<read3 run>/). Safe to re-run: it always starts
again from read 1 and read 2 of each row.

Usage (code folder, tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" python tools/title/resolve_read3.py \
      --run full-20261230 --read3 read3-20261231 [--dry-run]
"""
import argparse
import collections
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "db" / "loader"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import dbconn  # noqa: E402
from load_tract_index import BUCKET, KEYS, PREFIX, align, as_date, as_dict, aws, name_close, same  # noqa: E402

COLS = {"grantor": "grantor", "grantee": "grantee", "instrument_type": "instrument_type", "book": "book",
        "page": "page", "instrument_date_raw": "instrument_date_raw", "filing_date_raw": "filing_date_raw"}


def eq(k, a, b):
    if k in ("grantor", "grantee"):
        return same(k, a, b) or name_close(a or "", b or "")
    return same(k, a, b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--read3", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    recs = [json.loads(l) for l in aws("s3", "cp", f"s3://{BUCKET}/{PREFIX}/{a.read3}/answers.jsonl", "-").splitlines()
            if l.strip()]
    r3 = {(r["s3_key"], r["page"]): [as_dict(l, r.get("fields")) for l in r["result"]["lines"]] for r in recs}
    cost = sum(r["cost_usd"] for r in recs)
    with dbconn.connect("landco_readonly") as c:
        cur = c.execute("SELECT row_id, s3_key, page_no, line_no, agree, flags, read1, read2 FROM deeds.tract_index_row"
                        " WHERE run_label = %s ORDER BY s3_key, page_no, line_no", (a.run,))
        rows = cur.fetchall()
    pages = collections.defaultdict(list)
    for r in rows:
        pages[(r[1], r[2])].append(r)
    updates, st = [], collections.Counter()
    for key, L in pages.items():
        if key not in r3 or all(r[4] and not any(f.startswith(("settled_by_read3", "read3_")) for f in r[5])
                                for r in L):
            continue
        lines1 = [r[6] for r in L]
        lines3 = r3[key]
        m = align(lines1, lines3)
        for i, (row_id, _, _, _, agree, flags, l1, l2) in enumerate(L):
            base = [f for f in flags if not f.startswith(("settled_by_read3", "read3_"))]
            was_flagged = not agree or len(base) != len(flags)
            if not was_flagged:
                continue
            st["flagged lines"] += 1
            l3 = lines3[m[i]] if m[i] is not None else None
            if l3 is None:
                st["no matching line in read 3"] += 1
                updates.append((row_id, None, False, base + ["read3_missing"]))
                continue
            l2 = l2 or {}
            disputed = [k for k in KEYS if not eq(k, l1.get(k), l2.get(k))] if l2 else list(KEYS)
            vals, open_ = {}, []
            for k in disputed:
                if eq(k, l1.get(k), l3.get(k)):
                    vals[k] = l1.get(k)
                elif l2 and eq(k, l2.get(k), l3.get(k)):
                    vals[k] = l2.get(k)
                else:
                    open_.append(k)
            ok = not open_ and "unreadable" not in base
            st["settled" if ok else "still differs"] += 1
            st["took read 2 value"] += sum(1 for k in vals if vals[k] != l1.get(k))
            new = {k: l1.get(k) for k in COLS}
            new.update(vals)
            updates.append((row_id, new, ok, base + (["settled_by_read3"] if ok else
                                                     ["read3_differs:" + ",".join(open_ or ["unreadable"])])))
    print(dict(st), f"third read: {len(recs)} pages, ${cost:.2f}")
    if a.dry_run:
        print("dry run: database not changed")
        return
    full = [u for u in updates if u[1] is not None]
    only = [u for u in updates if u[1] is None]
    with dbconn.connect("landco_loader") as c:
        with c.cursor() as cur:
            cur.executemany(
                "UPDATE deeds.tract_index_row SET grantor=%s, grantee=%s, instrument_type=%s, book=%s, page=%s,"
                " instrument_date_raw=%s, instrument_date=%s, filing_date_raw=%s, filing_date=%s, agree=%s, flags=%s"
                " WHERE row_id=%s",
                [(n["grantor"] or None, n["grantee"] or None, n["instrument_type"] or None, n["book"] or None,
                  n["page"] or None, n["instrument_date_raw"] or None, as_date(n["instrument_date_raw"]),
                  n["filing_date_raw"] or None, as_date(n["filing_date_raw"]), ok, fl, rid)
                 for rid, n, ok, fl in full])
            cur.executemany("UPDATE deeds.tract_index_row SET agree=%s, flags=%s WHERE row_id=%s",
                            [(ok, fl, rid) for rid, _, ok, fl in only])
        c.commit()
        n = c.execute("SELECT count(*) FILTER (WHERE agree), count(*) FROM deeds.tract_index_row WHERE run_label=%s",
                      (a.run,)).fetchone()
    print(f"updated {len(updates)} rows; now {n[0]} of {n[1]} lines agree")


if __name__ == "__main__":
    main()
