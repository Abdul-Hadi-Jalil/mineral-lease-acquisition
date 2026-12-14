"""One command for a new county drop: load files -> build core -> match -> quality report.

usage (from the project folder, with the SSM tunnel open):
  uv run --no-project --python 3.12 --with "psycopg[binary]" --with openpyxl python db/loader/run_all.py "<folder or files>" [...]
"""
import sys

import build_core
import load_files
import match
import qa

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    load_files.main(sys.argv[1:])
    build_core.main()
    match.main()
    qa.main()
