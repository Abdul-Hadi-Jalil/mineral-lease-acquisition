"""Shared database connection helper.

Passwords are never stored in code or files: they are read from AWS Secrets Manager
at run time (via the AWS CLI, profile `landco`) and kept in memory only.

Connection goes through the SSM tunnel: localhost:15432 -> admin server -> RDS.
"""
import functools
import json
import os
import subprocess
import time

import psycopg

PROFILE = os.environ.get("LANDCO_PROFILE", "landco")
REGION = "us-east-2"
HOST = os.environ.get("LANDCO_DB_HOST", "127.0.0.1")
PORT = int(os.environ.get("LANDCO_DB_PORT", "15432"))
DBNAME = os.environ.get("LANDCO_DB_NAME", "landco")

# Secret names (no values here). The master secret is managed by RDS.
MASTER_SECRET = "arn:aws:secretsmanager:us-east-2:123456789012:secret:<rds-master-secret>"
ROLE_SECRETS = {
    "landco_owner": "landco/db/landco_owner",
    "landco_loader": "landco/db/landco_loader",
    "landco_readonly": "landco/db/landco_readonly",
}


def _aws(*args, tries=3):
    # retried: calls from this laptop to Secrets Manager sometimes fail on the network
    for n in range(tries):
        out = subprocess.run(
            ["aws", *args, "--profile", PROFILE, "--region", REGION, "--output", "json"],
            capture_output=True, text=True,
        )
        if out.returncode == 0:
            return json.loads(out.stdout) if out.stdout.strip() else None
        if "ResourceNotFoundException" in out.stderr or n == tries - 1:
            raise subprocess.CalledProcessError(out.returncode, out.args, out.stdout, out.stderr)
        time.sleep(5)


@functools.lru_cache(maxsize=None)
def get_secret(secret_id):
    # cached in memory for the run: Secrets Manager calls take ~60s on this
    # laptop's network (IPv6 attempt times out first)
    return json.loads(_aws("secretsmanager", "get-secret-value", "--secret-id", secret_id)["SecretString"])


def connect(role="master", dbname=None, autocommit=False):
    s = get_secret(MASTER_SECRET if role == "master" else ROLE_SECRETS[role])
    return psycopg.connect(
        host=HOST, port=PORT, dbname=dbname or DBNAME,
        user=s["username"], password=s["password"],
        sslmode="require", connect_timeout=15, autocommit=autocommit,
    )
