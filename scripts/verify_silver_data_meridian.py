"""Real-data SELECT verification against the Meridian silver tables built by
verify_workflow_e2e_meridian.py.

The E2E script confirms the silver-template notebook ran and the Delta
files exist on OneLake. This script closes the last gap — it actually
queries each silver table via the SQL endpoint, reports the row count, and
prints a 3-row sample. Without this, "tested with real data" was only
"tested with file existence." (See feedback_real_data_verification.)

Targets the same three scenarios:
    silver.crm.user
    silver.reference.sector
    silver.targets.annual_targets

Run:
    .venv/bin/python scripts/verify_silver_data_meridian.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pyodbc
from azure.identity import DefaultAzureCredential
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")

# SQL analytics endpoint for the Meridian silver lakehouse (looked up via
# Fabric REST /lakehouses/<id>.properties.sqlEndpointProperties.connectionString).
SQL_ENDPOINT = "zxk5jjgpebhejp7hhu7m5476sq-wrqffu62ltjujn5g5bkhw22ggq.datawarehouse.fabric.microsoft.com"
SQL_DATABASE = "silver"  # the lakehouse name doubles as the SQL DB name

SCENARIOS = [
    ("crm", "user"),
    ("reference", "sector"),
    ("targets", "annual_targets"),
]


def _connect() -> pyodbc.Connection:
    cred = DefaultAzureCredential()
    token = cred.get_token("https://database.windows.net/.default").token
    # ODBC AAD access-token wire format: UTF-16-LE with 4-byte length prefix.
    token_bytes = token.encode("utf-16-le")
    token_struct = len(token_bytes).to_bytes(4, "little") + token_bytes
    conn_str = (
        "Driver={ODBC Driver 18 for SQL Server};"
        f"Server={SQL_ENDPOINT};"
        f"Database={SQL_DATABASE};"
        "Encrypt=yes;TrustServerCertificate=no;"
    )
    SQL_COPT_SS_ACCESS_TOKEN = 1256
    return pyodbc.connect(conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct})


def main() -> int:
    conn = _connect()
    cur = conn.cursor()
    print(f"=== Real-data SELECT against Meridian silver "
          f"({SQL_ENDPOINT.split('-')[0]}…) ===\n")
    all_ok = True
    for schema, table in SCENARIOS:
        fq = f"[{schema}].[{table}]"
        print(f"--- silver.{schema}.{table} ---")
        try:
            cur.execute(f"SELECT COUNT(*) FROM {fq}")
            (count,) = cur.fetchone()
            print(f"  row_count: {count}")

            cur.execute(f"SELECT TOP 3 * FROM {fq}")
            cols = [d[0] for d in cur.description]
            rows = cur.fetchall()
            print(f"  columns ({len(cols)}): {cols[:10]}"
                  f"{' …' if len(cols) > 10 else ''}")
            for i, row in enumerate(rows, 1):
                shown = [str(v)[:40] for v in row[: min(5, len(cols))]]
                print(f"  row {i}: {shown}")
            if count == 0:
                print("  WARN: table built but empty (0 rows)")
                all_ok = False
            elif len(rows) == 0:
                print("  WARN: row_count > 0 but TOP 3 returned nothing")
                all_ok = False
            else:
                print("  PASS: rows present + sampled successfully")
        except Exception as e:
            print(f"  FAIL: {type(e).__name__}: {e}")
            all_ok = False
        print()
    print("=== {} ===".format("all 3 silver tables verified with real data"
                              if all_ok else "FAILED — see above"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
