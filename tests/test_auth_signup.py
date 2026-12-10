import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from metos.auth.rbac import authenticate_user, register_user


class SignupTests(unittest.TestCase):
    def test_allowed_roles_are_stored_and_can_sign_in(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "users.sqlite"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch("metos.auth.rbac.get_connection", side_effect=connect):
                for role in ("technologist", "hydrologist", "forecaster"):
                    username = f"{role}_signup"
                    success, _message = register_user(
                        username, "Test User", "a sufficiently long password", role
                    )
                    self.assertTrue(success)
                    session = authenticate_user(username, "a sufficiently long password")
                    self.assertEqual(session["role"], role)

    def test_roles_outside_self_registration_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "users.sqlite"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch("metos.auth.rbac.get_connection", side_effect=connect):
                success, message = register_user(
                    "admin_signup", "Test User", "a sufficiently long password", "it_admin"
                )
        self.assertFalse(success)
        self.assertIn("Choose a", message)
