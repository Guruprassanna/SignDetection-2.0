"""Initialize the SILEXA PostgreSQL database, tables, and seed gestures.csv."""

import argparse
import os
import sys

from dotenv import load_dotenv
from psycopg import sql

import db

load_dotenv()


def ensure_database_exists(target_db: str) -> None:
    """Connect to the maintenance 'postgres' DB and create target_db if missing."""
    with db.get_connection(database_override="postgres", autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (target_db,))
            exists = cur.fetchone() is not None
            if not exists:
                cur.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_db))
                )
                print(f"[OK] Created database '{target_db}'")
            else:
                print(f"[OK] Database '{target_db}' already exists")


def main() -> int:
    parser = argparse.ArgumentParser(description="Setup PostgreSQL for SILEXA")
    parser.add_argument(
        "--db-name",
        default=os.getenv("PGDATABASE", "silexa"),
        help="Target PostgreSQL database name (default: silexa or PGDATABASE)",
    )
    parser.add_argument(
        "--force-reseed",
        action="store_true",
        help="Truncate gestures table and re-import gestures.csv",
    )
    args = parser.parse_args()

    try:
        ensure_database_exists(args.db_name)
        db.init_db()
        print("[OK] Ensured tables 'users' and 'gestures' exist")

        inserted = db.import_csv_to_postgres(force=args.force_reseed)
        if inserted > 0:
            print(f"[OK] Imported {inserted} gesture rows from gestures.csv into PostgreSQL")
        else:
            print("[OK] Gestures table already populated (skipped CSV import)")

        with db.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM users;")
                users_cnt = cur.fetchone()["cnt"]
                cur.execute("SELECT COUNT(*) AS cnt FROM gestures;")
                gestures_cnt = cur.fetchone()["cnt"]
        print(f"[OK] PostgreSQL ready: users={users_cnt}, gestures={gestures_cnt}")
        return 0
    except Exception as exc:
        print(f"[ERROR] PostgreSQL setup failed: {exc}", file=sys.stderr)
        print(
            "Check DATABASE_URL (or PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD) in .env",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
