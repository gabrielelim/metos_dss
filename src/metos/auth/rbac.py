from datetime import UTC, datetime

import pandas as pd
from werkzeug.security import check_password_hash, generate_password_hash

from metos.ingestion.storage import get_connection

ROLE_PERMISSIONS = {
    "technologist": {
        "label": "Technologists Team",
        "badge_color": "#0f766e",
        "can_fill_form": True,
        "can_write_basin": True,
        "can_admin_system": False,
    },
    "forecaster": {
        "label": "Synoptic Forecasters",
        "badge_color": "#1d4ed8",
        "can_fill_form": False,
        "can_write_basin": False,
        "can_admin_system": False,
    },
    "aviation": {
        "label": "Aviation Forecasters",
        "badge_color": "#0369a1",
        "can_fill_form": False,
        "can_write_basin": False,
        "can_admin_system": False,
    },
    "hydrologist": {
        "label": "Hydrologists Team",
        "badge_color": "#7c3aed",
        "can_fill_form": True,
        "can_write_basin": True,
        "can_admin_system": False,
    },
    "it_admin": {
        "label": "IT Team (Admin)",
        "badge_color": "#7c2d12",
        "can_fill_form": False,
        "can_write_basin": False,
        "can_admin_system": True,
    },
}

DEFAULT_USERS = [
    ("tech_user", "KMD Instrumentation & AWS Technologist", "Tech@2026", "technologist"),
    ("forecaster_user", "Central Forecast Office (CFO)", "Forecast@2026", "forecaster"),
    ("hydro_user", "KMD Hydromet Team", "Hydro@2026", "hydrologist"),
    ("it_user", "KMD IT & GTS Administrator", "Admin@2026", "it_admin"),
]


def init_users_table():
    """Creates `metos_users` table and seeds default team accounts if empty."""
    conn, dialect = get_connection()
    create_sql = """
        CREATE TABLE IF NOT EXISTS metos_users (
            username        TEXT PRIMARY KEY,
            full_name       TEXT NOT NULL,
            password_hash   TEXT NOT NULL,
            role            TEXT NOT NULL,
            is_active       INTEGER DEFAULT 1,
            created_at      TEXT
        );
    """
    with conn:
        cur = conn.cursor()
        cur.execute(create_sql)
        cur.execute("UPDATE metos_users SET role = 'hydrologist' WHERE role = 'meteorologist';")
        now_iso = datetime.now(UTC).isoformat()
        insert_sql = """
            INSERT INTO metos_users (username, full_name, password_hash, role, is_active, created_at)
            VALUES (%s, %s, %s, %s, 1, %s);
        """
        if dialect == "sqlite":
            insert_sql = insert_sql.replace("%s", "?")
        for uname, fname, raw_pw, role in DEFAULT_USERS:
            cur.execute(
                "SELECT 1 FROM metos_users WHERE username = %s;"
                if dialect == "postgres"
                else "SELECT 1 FROM metos_users WHERE username = ?;",
                (uname,),
            )
            if cur.fetchone() is None:
                cur.execute(
                    insert_sql, (uname, fname, generate_password_hash(raw_pw), role, now_iso)
                )
    conn.close()


def authenticate_user(
    username: str, password: str, expected_role: str | None = None
) -> dict | None:
    if not username or not password:
        return None
    init_users_table()
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    ident = username.strip().lower()
    try:
        cur = conn.cursor()
        fields = "username, full_name, password_hash, role, is_active"
        cur.execute(f"SELECT {fields} FROM metos_users WHERE LOWER(username) = {ph};", (ident,))
        rows = cur.fetchall()
        if not rows:
            cur.execute(f"SELECT {fields} FROM metos_users WHERE LOWER(full_name) = {ph};", (ident,))
            rows = cur.fetchall()
        row = rows[0] if len(rows) == 1 else None
    finally:
        conn.close()

    if row and row[4] == 1 and row[3] in ROLE_PERMISSIONS and check_password_hash(row[2], password):
        role = row[3]
        if expected_role is not None and role != expected_role:
            return None
        return {
            "username": row[0],
            "name": row[1],
            "role": role,
            "permissions": ROLE_PERMISSIONS[role],
        }
    return None


def register_user(
    username: str | None,
    full_name: str | None,
    password: str | None,
    role: str | None,
) -> tuple[bool, str]:
    """Register a technologist or read-only hydrologist account."""
    normalized_username = (username or "").strip().lower()
    normalized_name = (full_name or "").strip()
    raw_password = password or ""

    if not normalized_username or not normalized_name or not raw_password:
        return False, "Name, username, and password are required."
    if len(normalized_username) > 64:
        return False, "Username must be 64 characters or fewer."
    if len(raw_password) < 12:
        return False, "Password must be at least 12 characters."
    if role not in {"technologist"}:
        return False, "Self-registration is limited to Technologist roles."

    init_users_table()
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT 1 FROM metos_users WHERE LOWER(username) = {placeholder};",
            (normalized_username,),
        )
        if cursor.fetchone():
            return False, "That username is already registered."

        insert_sql = f"""
            INSERT INTO metos_users (username, full_name, password_hash, role, is_active, created_at)
            VALUES ({placeholder}, {placeholder}, {placeholder}, {placeholder}, 1, {placeholder});
        """
        with conn:
            cursor.execute(
                insert_sql,
                (
                    normalized_username,
                    normalized_name,
                    generate_password_hash(raw_password),
                    role,
                    datetime.now(UTC).isoformat(),
                ),
            )
    finally:
        conn.close()

    return True, f"{ROLE_PERMISSIONS[role]['label']} account created. You can now sign in."


def list_all_users() -> pd.DataFrame:
    """Returns all registered MetOS users (excluding password hashes)."""
    init_users_table()
    conn, _ = get_connection()
    df = pd.read_sql_query(
        "SELECT username, full_name, role, is_active, created_at FROM metos_users ORDER BY role, username;",
        conn,
    )
    conn.close()
    return df


def upsert_user(
    username: str, full_name: str, role: str, password: str | None = None, is_active: int = 1
):
    """Creates a new user or updates an existing user's role/status/password."""
    init_users_table()
    uname = username.strip().lower()
    if not uname or role not in ROLE_PERMISSIONS:
        raise ValueError("Valid username and role are required.")

    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    now_iso = datetime.now(UTC).isoformat()

    with conn:
        cur = conn.cursor()
        cur.execute(f"SELECT password_hash FROM metos_users WHERE username = {ph};", (uname,))
        existing = cur.fetchone()

        if existing:
            pw_hash = (
                generate_password_hash(password) if (password and password.strip()) else existing[0]
            )
            sql = f"""
                UPDATE metos_users
                SET full_name = {ph}, role = {ph}, password_hash = {ph}, is_active = {ph}
                WHERE username = {ph};
            """
            cur.execute(sql, (full_name.strip() or uname, role, pw_hash, int(is_active), uname))
        else:
            if not password or not password.strip():
                raise ValueError("Password is required when creating a new user.")
            sql = f"""
                INSERT INTO metos_users (username, full_name, password_hash, role, is_active, created_at)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph});
            """
            cur.execute(
                sql,
                (
                    uname,
                    full_name.strip() or uname,
                    generate_password_hash(password),
                    role,
                    int(is_active),
                    now_iso,
                ),
            )
    conn.close()


def delete_user(username: str):
    """Deletes a user account (protects default 'it_user' from accidental deletion)."""
    uname = username.strip().lower()
    if uname == "it_user":
        raise ValueError("Cannot delete primary 'it_user' administrator account.")
    init_users_table()
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    with conn:
        conn.cursor().execute(f"DELETE FROM metos_users WHERE username = {ph};", (uname,))
    conn.close()
