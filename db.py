"""PostgreSQL connection, schema initialization, and gesture dataset helpers."""

from contextlib import contextmanager
import csv
import os
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote

from dotenv import load_dotenv
import pandas as pd
import psycopg
from psycopg.rows import dict_row

load_dotenv()

DEFAULT_CSV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gestures.csv")


def _parse_database_url(database_url: str, database_override: Optional[str] = None) -> Dict[str, str]:
    """Parse a PostgreSQL URL safely, supporting unencoded special characters (e.g. '@') in passwords."""
    _, sep, rest = database_url.partition("://")
    if not sep:
        return {"conninfo": database_url}

    authority, _, path_and_query = rest.partition("/")
    path, _, query = path_and_query.partition("?")

    kwargs: Dict[str, str] = {}
    if "@" in authority:
        userinfo, _, hostport = authority.rpartition("@")
        if ":" in userinfo:
            user, _, password = userinfo.partition(":")
            kwargs["user"] = unquote(user)
            kwargs["password"] = unquote(password)
        elif userinfo:
            kwargs["user"] = unquote(userinfo)
    else:
        hostport = authority

    if hostport.startswith("[") and "]" in hostport:
        host, _, port_part = hostport[1:].partition("]")
        kwargs["host"] = host
        if port_part.startswith(":") and port_part[1:]:
            kwargs["port"] = port_part[1:]
    elif ":" in hostport:
        host, _, port = hostport.rpartition(":")
        if host:
            kwargs["host"] = host
        if port:
            kwargs["port"] = port
    elif hostport:
        kwargs["host"] = hostport

    dbname = database_override or unquote(path)
    if dbname:
        kwargs["dbname"] = dbname

    if query:
        for key, val in parse_qsl(query):
            kwargs[key] = val

    return kwargs


def get_connection_kwargs(database_override: Optional[str] = None) -> Dict[str, str]:
    """Build psycopg.connect keyword arguments from DATABASE_URL or PG* environment variables."""
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        return _parse_database_url(database_url, database_override=database_override)

    kwargs: Dict[str, str] = {
        "host": os.getenv("PGHOST", "localhost").strip() or "localhost",
        "port": os.getenv("PGPORT", "5432").strip() or "5432",
        "dbname": database_override or os.getenv("PGDATABASE", "silexa").strip() or "silexa",
        "user": os.getenv("PGUSER", "postgres").strip() or "postgres",
    }
    password = os.getenv("PGPASSWORD", "").strip()
    if password:
        kwargs["password"] = password
    return kwargs


@contextmanager
def get_connection(database_override: Optional[str] = None, autocommit: bool = False):
    """Yield a psycopg connection configured with dict_row and close it on exit."""
    conn_kwargs = get_connection_kwargs(database_override=database_override)
    conn = psycopg.connect(**conn_kwargs, row_factory=dict_row, autocommit=autocommit)
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    """Create the PostgreSQL users and gestures tables if they do not exist."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_verified BOOLEAN NOT NULL DEFAULT FALSE,
                    otp_hash TEXT,
                    otp_expires_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gestures (
                    id SERIAL PRIMARY KEY,
                    landmarks DOUBLE PRECISION[] NOT NULL,
                    label TEXT NOT NULL,
                    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_gestures_label ON gestures(label);"
            )
        conn.commit()


def import_csv_to_postgres(csv_path: str = DEFAULT_CSV_PATH, force: bool = False) -> int:
    """Seed the PostgreSQL gestures table from gestures.csv. Returns inserted row count."""
    if not os.path.exists(csv_path):
        return 0

    init_db()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS count FROM gestures;")
            existing_count = cur.fetchone()["count"]
            if existing_count > 0 and not force:
                return 0
            if force and existing_count > 0:
                cur.execute("TRUNCATE TABLE gestures RESTART IDENTITY;")

            rows = []
            with open(csv_path, "r", newline="", encoding="utf-8") as f:
                reader = csv.reader(f)
                for row in reader:
                    if len(row) != 43:
                        continue
                    landmarks = [float(val) for val in row[:42]]
                    label = row[42].strip()
                    if label:
                        rows.append((landmarks, label))

            if rows:
                cur.executemany(
                    "INSERT INTO gestures (landmarks, label) VALUES (%s, %s);",
                    rows,
                )
        conn.commit()
    return len(rows)


def save_gesture_sample(
    landmarks: List[float],
    label: str,
    user_id: Optional[int] = None,
    csv_path: str = DEFAULT_CSV_PATH,
) -> str:
    """Save a 42-landmark gesture sample to PostgreSQL, falling back to CSV if unavailable."""
    clean_landmarks = [float(v) for v in landmarks]
    clean_label = label.strip()
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO gestures (landmarks, label, user_id) VALUES (%s, %s, %s);",
                    (clean_landmarks, clean_label, user_id),
                )
            conn.commit()
        return "postgresql"
    except Exception:
        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(clean_landmarks + [clean_label])
        return "csv_fallback"


def load_gesture_dataset(
    csv_path: str = DEFAULT_CSV_PATH,
) -> Tuple[pd.DataFrame, pd.Series, str]:
    """Load gesture features and labels from PostgreSQL, falling back to gestures.csv."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT landmarks, label FROM gestures ORDER BY id;")
                records = cur.fetchall()
        if records:
            X = pd.DataFrame([r["landmarks"] for r in records])
            y = pd.Series([r["label"] for r in records])
            return X, y, "postgresql"
    except Exception:
        pass

    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Neither PostgreSQL gestures nor {csv_path} could be loaded.")

    data = pd.read_csv(csv_path, header=None)
    return data.iloc[:, :-1], data.iloc[:, -1], "csv_fallback"


def get_gesture_labels(csv_path: str = DEFAULT_CSV_PATH) -> List[str]:
    """Return sorted gesture labels from PostgreSQL, falling back to gestures.csv."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT DISTINCT label FROM gestures ORDER BY label;")
                rows = cur.fetchall()
        if rows:
            return [row["label"] for row in rows]
    except Exception:
        pass

    if os.path.exists(csv_path):
        data = pd.read_csv(csv_path, header=None)
        return sorted(data.iloc[:, -1].unique())
    return []
