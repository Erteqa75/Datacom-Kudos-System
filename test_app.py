import os
import http.cookiejar
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import app


class KudosAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database = app.DATABASE
        self.original_iterations = app.PASSWORD_ITERATIONS
        self.original_admin_password = os.environ.get("KUDOS_ADMIN_PASSWORD")
        app.DATABASE = Path(self.temp_dir.name) / "test.db"
        app.PASSWORD_ITERATIONS = 10_000
        os.environ["KUDOS_ADMIN_PASSWORD"] = "admin-test-password"
        app.initialize_database()
        if self.original_admin_password is None:
            os.environ.pop("KUDOS_ADMIN_PASSWORD", None)
        else:
            os.environ["KUDOS_ADMIN_PASSWORD"] = self.original_admin_password
        with app.connect_db() as connection:
            connection.executemany(
                """INSERT INTO users
                   (username, display_name, password_hash, is_admin, created_at)
                   VALUES (?, ?, ?, 0, ?)""",
                [
                    ("alice", "Alice Example", app.hash_password("alice-test-password"), app.timestamp()),
                    ("bob", "Bob Example", app.hash_password("bob-test-password"), app.timestamp()),
                ],
            )
            self.alice_id = connection.execute(
                "SELECT id FROM users WHERE username = 'alice'"
            ).fetchone()["id"]
            self.bob_id = connection.execute(
                "SELECT id FROM users WHERE username = 'bob'"
            ).fetchone()["id"]

        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.KudosHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:%s" % self.server.server_address[1]
        self.addCleanup(self.cleanup_server)

    def cleanup_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        with app.LOGIN_FAILURES_LOCK:
            app.LOGIN_FAILURES.pop("127.0.0.1", None)
        app.DATABASE = self.original_database
        app.PASSWORD_ITERATIONS = self.original_iterations
        self.temp_dir.cleanup()

    def client(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        return opener

    def call(self, opener, path, method="GET", body=None, csrf=None):
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if csrf:
            headers["X-CSRF-Token"] = csrf
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            response = opener.open(request)
        except urllib.error.HTTPError as error:
            response = error
        return response.code, json.loads(response.read().decode("utf-8"))

    def login(self, username="alice", password="alice-test-password"):
        opener = self.client()
        status, data = self.call(
            opener, "/api/login", "POST", {"username": username, "password": password}
        )
        self.assertEqual(status, 200)
        return opener, data["csrf_token"]

    def test_submit_and_read_shared_kudos(self):
        opener, csrf = self.login()
        status, created = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "Thanks for helping the team!"},
            csrf,
        )
        self.assertEqual(status, 201)
        self.assertGreater(created["id"], 0)
        status, feed = self.call(opener, "/api/kudos")
        self.assertEqual(status, 200)
        self.assertEqual(len(feed["kudos"]), 1)
        self.assertEqual(feed["kudos"][0]["sender_name"], "Alice Example")
        self.assertEqual(feed["kudos"][0]["recipient_name"], "Bob Example")

    def test_rejects_self_and_duplicate_submissions(self):
        opener, csrf = self.login()
        status, _ = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.alice_id, "message": "Great work"},
            csrf,
        )
        self.assertEqual(status, 400)
        body = {"recipient_id": self.bob_id, "message": "Great work"}
        self.assertEqual(self.call(opener, "/api/kudos", "POST", body, csrf)[0], 201)
        status, data = self.call(opener, "/api/kudos", "POST", body, csrf)
        self.assertEqual(status, 400)
        self.assertIn("just submitted", data["error"])

    def test_rejects_messages_over_500_characters(self):
        opener, csrf = self.login()
        status, data = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "x" * 501},
            csrf,
        )
        self.assertEqual(status, 400)
        self.assertIn("500 characters", data["error"])

    def test_accepts_message_at_500_character_limit(self):
        opener, csrf = self.login()
        status, _ = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "x" * 500},
            csrf,
        )
        self.assertEqual(status, 201)

    def test_enforces_twenty_kudos_per_utc_day(self):
        opener, csrf = self.login()
        for number in range(app.DAILY_KUDOS_LIMIT):
            status, _ = self.call(
                opener,
                "/api/kudos",
                "POST",
                {"recipient_id": self.bob_id, "message": f"Thank you for contribution {number}"},
                csrf,
            )
            self.assertEqual(status, 201)
        status, data = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "One more thank you"},
            csrf,
        )
        self.assertEqual(status, 400)
        self.assertIn("daily kudos limit", data["error"])

    def test_only_administrator_can_hide_and_feed_excludes_hidden_posts(self):
        alice, alice_csrf = self.login()
        _, created = self.call(
            alice,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "Excellent collaboration"},
            alice_csrf,
        )
        status, _ = self.call(
            alice,
            f"/api/kudos/{created['id']}/hide",
            "POST",
            {"reason": "Not appropriate"},
            alice_csrf,
        )
        self.assertEqual(status, 403)

        admin, admin_csrf = self.login("admin", "admin-test-password")
        status, _ = self.call(
            admin,
            f"/api/kudos/{created['id']}/hide",
            "POST",
            {"reason": "Reviewed and removed from the feed"},
            admin_csrf,
        )
        self.assertEqual(status, 200)
        status, feed = self.call(admin, "/api/kudos")
        self.assertEqual(status, 200)
        self.assertEqual(feed["kudos"], [])
        with app.connect_db() as connection:
            row = connection.execute(
                "SELECT is_visible, moderated_by, reason_for_moderation FROM kudos WHERE id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(row["is_visible"], 0)
        self.assertEqual(row["reason_for_moderation"], "Reviewed and removed from the feed")
        with app.connect_db() as connection:
            event = connection.execute(
                "SELECT action, reason FROM moderation_log WHERE kudos_id = ?",
                (created["id"],),
            ).fetchone()
        self.assertEqual(event["action"], "hide")
        self.assertEqual(event["reason"], "Reviewed and removed from the feed")

        _, second_post = self.call(
            alice,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "Thanks again for your help"},
            alice_csrf,
        )
        status, _ = self.call(
            admin,
            f"/api/kudos/{second_post['id']}",
            "DELETE",
            {"reason": "Duplicate post"},
            admin_csrf,
        )
        self.assertEqual(status, 200)
        with app.connect_db() as connection:
            deleted = connection.execute(
                "SELECT id FROM kudos WHERE id = ?", (second_post["id"],)
            ).fetchone()
            deletion = connection.execute(
                "SELECT action, reason FROM moderation_log WHERE kudos_id = ?",
                (second_post["id"],),
            ).fetchone()
        self.assertIsNone(deleted)
        self.assertEqual(deletion["action"], "delete")
        self.assertEqual(deletion["reason"], "Duplicate post")

    def test_rejects_state_change_without_csrf_token(self):
        opener, _ = self.login()
        status, data = self.call(
            opener,
            "/api/kudos",
            "POST",
            {"recipient_id": self.bob_id, "message": "Thank you!"},
        )
        self.assertEqual(status, 403)
        self.assertIn("CSRF", data["error"])

    def test_limits_failed_sign_in_attempts(self):
        opener = self.client()
        for _ in range(app.LOGIN_FAILURE_LIMIT):
            status, _ = self.call(
                opener,
                "/api/login",
                "POST",
                {"username": "alice", "password": "incorrect-password"},
            )
            self.assertEqual(status, 401)
        status, data = self.call(
            opener,
            "/api/login",
            "POST",
            {"username": "alice", "password": "alice-test-password"},
        )
        self.assertEqual(status, 429)
        self.assertIn("Too many", data["error"])

    def test_dashboard_assets_are_served_with_security_headers(self):
        opener = self.client()
        for path in ("/", "/static/styles.css", "/static/app.js"):
            response = opener.open(self.base_url + path)
            self.assertEqual(response.status, 200)
            self.assertTrue(response.read())
            if path == "/":
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
