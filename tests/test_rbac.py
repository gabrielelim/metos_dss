import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from metos.auth.rbac import authenticate_user, register_user


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "users.sqlite"
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "CREATE TABLE metos_users (username TEXT PRIMARY KEY, full_name TEXT NOT NULL, "
                "password_hash TEXT NOT NULL, role TEXT NOT NULL, is_active INTEGER, created_at TEXT)"
            )
            conn.executemany(
                "INSERT INTO metos_users VALUES (?, ?, ?, ?, ?, NULL)",
                [
                    ("Hydro", "Example Person", generate_password_hash("test password"),
                     "hydrologist", 1),
                    ("inactive", "Inactive Person", generate_password_hash("test password"),
                     "hydrologist", 0),
                    ("duplicate1", "Shared Name", generate_password_hash("test password"),
                     "technologist", 1),
                    ("duplicate2", "Shared Name", generate_password_hash("test password"),
                     "technologist", 1),
                ],
            )
        self.connection = patch(
            "metos.auth.rbac.get_connection",
            side_effect=lambda: (sqlite3.connect(self.path), "sqlite"),
        )
        self.initialization = patch("metos.auth.rbac.init_users_table")
        self.connection.start()
        self.initialization.start()
        self.addCleanup(self.connection.stop)
        self.addCleanup(self.initialization.stop)

    def test_signin_identifier_and_role(self):
        for identifier in (" HYDRO ", " EXAMPLE PERSON "):
            with self.subTest(identifier=identifier):
                result = authenticate_user(identifier, "test password", "hydrologist")
                self.assertEqual(result["username"], "Hydro")
                self.assertTrue(result["permissions"]["can_fill_form"])
                self.assertTrue(result["permissions"]["can_write_basin"])
        self.assertIsNone(authenticate_user("hydro", "test password", "technologist"))
        self.assertIsNone(authenticate_user("hydro", "wrong", "hydrologist"))
        self.assertIsNone(authenticate_user("inactive", "test password", "hydrologist"))
        self.assertIsNone(authenticate_user("shared name", "test password", "technologist"))
        self.assertIsNotNone(authenticate_user("duplicate1", "test password", "technologist"))

    def test_registration_is_case_insensitive_and_restricts_roles(self):
        success, _ = register_user("hydro", "Another Name", "long test password", "technologist")
        self.assertFalse(success)
        for role in ("hydrologist", "it_admin"):
            success, _ = register_user("new-user", "New User", "long test password", role)
            self.assertFalse(success)
        success, _ = register_user("new-user", "New User", "long test password", "technologist")
        self.assertTrue(success)
