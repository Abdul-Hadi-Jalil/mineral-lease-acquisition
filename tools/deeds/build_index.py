"""Build the S3 layout and index.jsonl from a scrape output folder (runs on the admin server, standard library only).

S3 layout (agreed 16-Dec: store documents the way the website shows them, one folder per section,
even if a document is then stored several times):

    deeds/<county>/<section>-<township>-<range>/<instrument>.pdf   one copy per section the document covers
    deeds/<county>/no-section/<instrument>.pdf                     documents whose legal lines have no S-T-R
    deeds/<county>/_detail/<year>/<instrument>.html                detail page as downloaded
    deeds/<county>/_search/<search>/pNNN.html, result.json         results pages as downloaded
    deeds/<county>/_runs/<time>.log                                run logs
    deeds/<county>/_index.jsonl                                    input for load_deeds.py

The folder <publish> is built with hard links (no extra disk space) and then synced to S3.

Usage: python3 build_index.py --out /var/lib/deeds/keith --publish /var/lib/deeds/keith_publish \
           --s3-prefix deeds/keith --bucket <documents bucket>
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil


def pdf_complete(path):
    if not path.exists() or path.stat().st_size < 100:
        return False
    with open(path, "rb") as f:
        head = f.read(4)
        f.seek(-2048 if path.stat().st_size > 2048 else 0, 2)
        return head == b"%PDF" and b"%%EOF" in f.read()


def link(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    os.link(src, dst)


def str_folder(line):
    return f"{line['section']}-{line['township']}-{line['range']}" if line.get("section") is not None else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--publish", required=True)
    ap.add_argument("--s3-prefix", required=True)
    ap.add_argument("--bucket", required=True)
    a = ap.parse_args()
    out, pub, pre = pathlib.Path(a.out), pathlib.Path(a.publish), a.s3_prefix.rstrip("/")
    uri = f"s3://{a.bucket}/{pre}"
    if pub.exists():
        shutil.rmtree(pub)  # rebuilt from scratch every time: links only, the real files stay in --out
    pub.mkdir(parents=True)

    lines, copies, incomplete = [], 0, []
    for res in sorted(out.glob("search/*/result.json")):
        r = json.loads(res.read_text())
        for f in res.parent.iterdir():
            if not f.name.endswith(".part"):
                link(f, pub / "_search" / r["label"] / f.name)
        lines.append({"kind": "search", "label": r["label"], "search": r["search"],
                      "searched_at": r["searched_at"], "records_found": r["records_found"],
                      "records_saved": r["records_saved"], "s3_prefix": f"{pre}/_search/{r['label']}/",
                      "instruments": [row["instrument_no"] for row in r["rows"]]})
    for log in sorted(out.glob("runs/*.log")):
        link(log, pub / "_runs" / log.name)

    for j in sorted(out.glob("detail/*/*.json")):
        d = json.loads(j.read_text())
        inst, year = d["instrument_no"], d["instrument_no"][:4]
        html = j.with_suffix(".html")
        if html.exists():
            link(html, pub / "_detail" / year / html.name)
        d.update(kind="instrument", detail_s3_key=f"{pre}/_detail/{year}/{inst}.html")
        pdf = out / "pdf" / year / f"{inst}.pdf"
        saved = pdf_complete(pdf)
        if pdf.exists() and not saved:
            incomplete.append(inst)
        if saved:
            data = pdf.read_bytes()
            d.update(pdf_status="saved", pdf_sha256=hashlib.sha256(data).hexdigest(), pdf_bytes=len(data))
        elif d.get("pdf_status") == "saved":
            d["pdf_status"] = None
        folders = []
        for line in d["legal"]:
            folder = str_folder(line)
            line["pdf_s3_key"] = f"{pre}/{folder}/{inst}.pdf" if (saved and folder) else None
            if folder and folder not in folders:
                folders.append(folder)
        if saved:
            for folder in folders or ["no-section"]:
                link(pdf, pub / folder / f"{inst}.pdf")
                copies += 1
        d["pdf_s3_keys"] = ([f"{pre}/{f}/{inst}.pdf" for f in folders] or [f"{pre}/no-section/{inst}.pdf"]) if saved else []
        d["s3_uri_prefix"] = uri
        lines.append(d)

    (pub / "_index.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    docs = [x for x in lines if x["kind"] == "instrument"]
    print(f"_index.jsonl: {len(lines) - len(docs)} searches, {len(docs)} documents, "
          f"{sum(1 for x in docs if x['pdf_s3_keys'])} with PDF, {copies} PDF copies in section folders, "
          f"{len({p.parent.name for p in pub.glob('*/*.pdf')})} section folders")
    if incomplete:
        print(f"WARNING: {len(incomplete)} incomplete PDFs left out (re-run the scraper to fetch them): "
              + ", ".join(incomplete[:20]))


if __name__ == "__main__":
    main()
