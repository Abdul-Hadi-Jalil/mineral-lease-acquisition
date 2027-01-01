"""Print one line per county scan file: s3_key, bytes, sha256, approximate PDF page count (tab separated).

Runs on the admin server, over the working copies made when the client's shared folders were copied to S3
(one local folder per S3 prefix). The page count is a quick count of PDF page objects, so it is approximate.

Usage (on the server):  python3 scan_manifest.py LOCAL_DIR=S3_PREFIX [LOCAL_DIR=S3_PREFIX ...] > manifest.tsv
  e.g. python3 scan_manifest.py /var/lib/countyscans/dl-20261229/keith=county-scans/keith/received-2026-12-29
"""
import hashlib
import os
import re
import sys

for pair in sys.argv[1:]:
    loc, pre = pair.split("=", 1)
    for root, _dirs, files in os.walk(loc):
        for f in files:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, loc).replace(os.sep, "/")
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for b in iter(lambda: fh.read(1 << 20), b""):
                    h.update(b)
            pages = ""
            if f.lower().endswith(".pdf"):
                with open(p, "rb") as fh:
                    pages = str(len(re.findall(rb"/Type\s*/Page[^s]", fh.read())))
            print("\t".join([pre.rstrip("/") + "/" + rel, str(os.path.getsize(p)), h.hexdigest(), pages]))
