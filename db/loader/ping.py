"""Quick connection test through the tunnel: prints server version and PostGIS version."""
import sys
import time

import dbconn

t = time.time()
print("reading secret...", flush=True)
s = dbconn.get_secret(dbconn.MASTER_SECRET)
print(f"secret ok ({time.time()-t:.1f}s), connecting...", flush=True)
import psycopg
with psycopg.connect(host=dbconn.HOST, port=dbconn.PORT, dbname=dbconn.DBNAME, user=s["username"],
                     password=s["password"], sslmode=sys.argv[1] if len(sys.argv) > 1 else "require",
                     connect_timeout=15) as c:
    print(f"connected ({time.time()-t:.1f}s)", flush=True)
    print(c.execute("SELECT version(), postgis_lib_version()").fetchone(), flush=True)
