"""Run one read-only SQL query given on the command line and print the rows (for checks)."""
import sys

import dbconn

with dbconn.connect("landco_readonly") as c:
    for q in sys.argv[1:]:
        print("\n>>", q[:120])
        cur = c.execute(q)
        print([d.name for d in cur.description])
        for r in cur.fetchall():
            print("  ", r)
