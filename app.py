import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATABASE = Path(os.environ.get("KUDOS_DATABASE", str(ROOT / "kudos.db")))
HOST = os.environ.get("KUDOS_HOST", "127.0.0.1")
PORT = int(os.environ.get("KUDOS_PORT", "8000"))
COOKIE_SECURE = os.environ.get("KUDOS_SECURE_COOKIE") == "1"
SESSION_DAYS = 7
PASSWORD_ITERATIONS = 600_000
MESSAGE_LIMIT = 500
FEED_LIMIT = 50
DAILY_KUDOS_LIMIT = 20
DUPLICATE_WINDOW_MINUTES = 10
USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{3,30}$")
LOGIN_FAILURES = {}
LOGIN_FAILURES_LOCK = threading.Lock()
LOGIN_FAILURE_LIMIT = 10
LOGIN_FAILURE_WINDOW_SECONDS = 300


@contextmanager
def connect_db():
    connection = sqlite3.connect(DATABASE, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value=None):
    return (value or utc_now()).isoformat(timespec="seconds")


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return salt.hex() + ":" + digest.hex()


def verify_password(password, stored_hash):
    salt_hex, digest_hex = stored_hash.split(":", 1)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PASSWORD_ITERATIONS
    )
    return hmac.compare_digest(digest.hex(), digest_hex)


def normalize_message(message):
    return " ".join(message.split()).casefold()


def validate_message(message):
    if not isinstance(message, str):
        raise ValueError("Write a message of appreciation.")
    message = message.strip()
    if not message:
        raise ValueError("Write a message of appreciation.")
    if len(message) > MESSAGE_LIMIT:
        raise ValueError("Messages must be 500 characters or fewer.")
    return message


def initialize_database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with connect_db() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                csrf_token TEXT NOT NULL,
                csrf_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kudos (
                id INTEGER PRIMARY KEY,
                sender_id INTEGER NOT NULL REFERENCES users(id),
                recipient_id INTEGER NOT NULL REFERENCES users(id),
                message TEXT NOT NULL,
                message_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_visible INTEGER NOT NULL DEFAULT 1,
                moderated_by INTEGER REFERENCES users(id),
                moderated_at TEXT,
                reason_for_moderation TEXT,
                CHECK(sender_id != recipient_id)
            );
            CREATE INDEX IF NOT EXISTS kudos_feed_idx
                ON kudos(is_visible, created_at DESC);
            CREATE INDEX IF NOT EXISTS kudos_duplicate_idx
                ON kudos(sender_id, recipient_id, message_key, created_at DESC);
            CREATE TABLE IF NOT EXISTS moderation_log (
                id INTEGER PRIMARY KEY,
                kudos_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL REFERENCES users(id),
                action TEXT NOT NULL CHECK(action IN ('hide', 'delete')),
                reason TEXT NOT NULL,
                moderated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS moderation_log_kudos_idx
                ON moderation_log(kudos_id, moderated_at DESC);
            """
        )
        admin_exists = connection.execute(
            "SELECT 1 FROM users WHERE is_admin = 1 LIMIT 1"
        ).fetchone()
        if not admin_exists:
            password = os.environ.get("KUDOS_ADMIN_PASSWORD")
            if not password:
                password = secrets.token_urlsafe(18)
                print(
                    "Initial administrator credentials: "
                    f"username=admin password={password}",
                    flush=True,
                )
            connection.execute(
                """INSERT INTO users
                   (username, display_name, password_hash, is_admin, created_at)
                   VALUES (?, ?, ?, 1, ?)""",
                ("admin", "Kudos Admin", hash_password(password), timestamp()),
            )


def create_kudos(connection, sender_id, recipient_id, message, now=None):
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    message = validate_message(message)
    if sender_id == recipient_id:
        raise ValueError("Choose a colleague other than yourself.")
    recipient = connection.execute(
        "SELECT id FROM users WHERE id = ?", (recipient_id,)
    ).fetchone()
    if recipient is None:
        raise ValueError("That colleague is not available.")

    now = now or utc_now()
    now_text = timestamp(now)
    day_start = timestamp(now.replace(hour=0, minute=0, second=0, microsecond=0))
    count = connection.execute(
        "SELECT COUNT(*) FROM kudos WHERE sender_id = ? AND created_at >= ?",
        (sender_id, day_start),
    ).fetchone()[0]
    if count >= DAILY_KUDOS_LIMIT:
        raise ValueError("You have reached the daily kudos limit. Try again tomorrow.")

    key = hashlib.sha256(normalize_message(message).encode("utf-8")).hexdigest()
    duplicate_since = timestamp(now - timedelta(minutes=DUPLICATE_WINDOW_MINUTES))
    duplicate = connection.execute(
        """SELECT 1 FROM kudos
           WHERE sender_id = ? AND recipient_id = ? AND message_key = ?
             AND created_at >= ? LIMIT 1""",
        (sender_id, recipient_id, key, duplicate_since),
    ).fetchone()
    if duplicate:
        raise ValueError("That message was just submitted. Try writing something new.")

    cursor = connection.execute(
        """INSERT INTO kudos
           (sender_id, recipient_id, message, message_key, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (sender_id, recipient_id, message, key, now_text),
    )
    return cursor.lastrowid


def user_json(user):
    return {
        "id": user["id"],
        "username": user["username"],
        "display_name": user["display_name"],
        "is_admin": bool(user["is_admin"]),
    }


class KudosHandler(BaseHTTPRequestHandler):
    server_version = "Kudos/1.0"

    def log_message(self, format_string, *args):
        print("%s - %s" % (self.address_string(), format_string % args))

    def send_json(self, status, payload, headers=None):
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if headers:
            for name, value in headers:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid request body.")
        if size < 1 or size > 16_384:
            raise ValueError("Invalid request body.")
        try:
            value = json.loads(self.rfile.read(size))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("Invalid request body.")
        if not isinstance(value, dict):
            raise ValueError("Invalid request body.")
        return value

    def cookie_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        morsel = cookie.get("kudos_session")
        return morsel.value if morsel else None

    def current_session(self, connection):
        token = self.cookie_token()
        if not token:
            return None
        return connection.execute(
            """SELECT users.*, sessions.csrf_token, sessions.csrf_hash
               FROM sessions JOIN users ON users.id = sessions.user_id
               WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
            (
                hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest(),
                timestamp(),
            ),
        ).fetchone()

    def require_csrf(self, session):
        supplied = self.headers.get("X-CSRF-Token", "")
        supplied_hash = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
        if not supplied or not hmac.compare_digest(supplied_hash, session["csrf_hash"]):
            self.send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "Invalid or missing CSRF token. Refresh the page and try again."},
            )
            return False
        return True

    def create_session(self, connection, user_id):
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        expires = timestamp(utc_now() + timedelta(days=SESSION_DAYS))
        connection.execute(
            """INSERT INTO sessions
               (token_hash, user_id, csrf_token, csrf_hash, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                hashlib.sha256(token.encode("ascii")).hexdigest(),
                user_id,
                csrf,
                hashlib.sha256(csrf.encode("utf-8")).hexdigest(),
                expires,
            ),
        )
        cookie = (
            f"kudos_session={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={SESSION_DAYS * 86400}"
        )
        if COOKIE_SECURE:
            cookie += "; Secure"
        return csrf, [("Set-Cookie", cookie)]

    def clear_session_cookie(self):
        cookie = "kudos_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        if COOKIE_SECURE:
            cookie += "; Secure"
        return [("Set-Cookie", cookie)]

    def serve_static(self, filename, content_type):
        path = ROOT / "static" / filename
        try:
            body = path.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; font-src 'self'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.serve_static("index.html", "text/html; charset=utf-8")
            return
        if path == "/static/styles.css":
            self.serve_static("styles.css", "text/css; charset=utf-8")
            return
        if path == "/static/app.js":
            self.serve_static("app.js", "text/javascript; charset=utf-8")
            return

        with connect_db() as connection:
            session = self.current_session(connection)
            if session is None:
                self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "Please sign in."})
                return
            if path == "/api/me":
                self.send_json(
                    HTTPStatus.OK,
                    {"user": user_json(session), "csrf_token": session["csrf_token"]},
                )
                return
            if path == "/api/users":
                users = connection.execute(
                    """SELECT id, username, display_name, is_admin FROM users
                       WHERE id != ? ORDER BY display_name COLLATE NOCASE""",
                    (session["id"],),
                ).fetchall()
                self.send_json(HTTPStatus.OK, {"users": [user_json(user) for user in users]})
                return
            if path == "/api/kudos":
                entries = connection.execute(
                    """SELECT kudos.id, kudos.message, kudos.created_at,
                              sender.display_name AS sender_name,
                              recipient.display_name AS recipient_name
                       FROM kudos
                       JOIN users AS sender ON sender.id = kudos.sender_id
                       JOIN users AS recipient ON recipient.id = kudos.recipient_id
                       WHERE kudos.is_visible = 1
                       ORDER BY kudos.created_at DESC, kudos.id DESC LIMIT ?""",
                    (FEED_LIMIT,),
                ).fetchall()
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "kudos": [
                            {
                                "id": entry["id"],
                                "message": entry["message"],
                                "created_at": entry["created_at"],
                                "sender_name": entry["sender_name"],
                                "recipient_name": entry["recipient_name"],
                            }
                            for entry in entries
                        ]
                    },
                )
                return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def do_POST(self):
        path = urlparse(self.path).path
        with connect_db() as connection:
            if path == "/api/register":
                self.register(connection)
                return
            if path == "/api/login":
                self.login(connection)
                return
            session = self.current_session(connection)
            if session is None:
                self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "Please sign in."})
                return
            if not self.require_csrf(session):
                return
            if path == "/api/logout":
                token = self.cookie_token()
                if token:
                    connection.execute(
                        "DELETE FROM sessions WHERE token_hash = ?",
                        (hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest(),),
                    )
                self.send_json(
                    HTTPStatus.OK, {"ok": True}, self.clear_session_cookie()
                )
                return
            if path == "/api/kudos":
                self.submit_kudos(connection, session)
                return
            match = re.fullmatch(r"/api/kudos/(\d{1,12})/hide", path)
            if match:
                self.moderate(connection, session, int(match.group(1)), delete=False)
                return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def do_DELETE(self):
        path = urlparse(self.path).path
        match = re.fullmatch(r"/api/kudos/(\d{1,12})", path)
        if not match:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            return
        with connect_db() as connection:
            session = self.current_session(connection)
            if session is None:
                self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "Please sign in."})
                return
            if not self.require_csrf(session):
                return
            self.moderate(connection, session, int(match.group(1)), delete=True)

    def register(self, connection):
        try:
            data = self.read_json()
            username = data.get("username", "")
            display_name = data.get("display_name", "")
            password = data.get("password", "")
            if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username.lower()):
                raise ValueError("Use a username with 3-30 letters, numbers, dots, dashes, or underscores.")
            if not isinstance(display_name, str):
                raise ValueError("Your name must be between 1 and 80 characters.")
            display_name = display_name.strip()
            if not 1 <= len(display_name) <= 80:
                raise ValueError("Your name must be between 1 and 80 characters.")
            if not isinstance(password, str) or len(password) < 12:
                raise ValueError("Use a password with at least 12 characters.")
            username = username.lower()
            try:
                cursor = connection.execute(
                    """INSERT INTO users
                       (username, display_name, password_hash, is_admin, created_at)
                       VALUES (?, ?, ?, 0, ?)""",
                    (username, display_name, hash_password(password), timestamp()),
                )
            except sqlite3.IntegrityError:
                self.send_json(HTTPStatus.CONFLICT, {"error": "That username is already in use."})
                return
            csrf, headers = self.create_session(connection, cursor.lastrowid)
            user = connection.execute(
                "SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            self.send_json(
                HTTPStatus.CREATED,
                {"user": user_json(user), "csrf_token": csrf},
                headers,
            )
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def login(self, connection):
        try:
            data = self.read_json()
            username = data.get("username", "")
            password = data.get("password", "")
            if not isinstance(username, str) or not isinstance(password, str):
                raise ValueError("Enter your username and password.")
            client_ip = self.client_address[0]
            now = time.monotonic()
            with LOGIN_FAILURES_LOCK:
                recent_failures = [
                    failed_at
                    for failed_at in LOGIN_FAILURES.get(client_ip, [])
                    if now - failed_at < LOGIN_FAILURE_WINDOW_SECONDS
                ]
                LOGIN_FAILURES[client_ip] = recent_failures
                if len(recent_failures) >= LOGIN_FAILURE_LIMIT:
                    self.send_json(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        {"error": "Too many sign-in attempts. Try again in a few minutes."},
                    )
                    return
            user = connection.execute(
                "SELECT * FROM users WHERE username = ?", (username.lower(),)
            ).fetchone()
            if user is None or not verify_password(password, user["password_hash"]):
                with LOGIN_FAILURES_LOCK:
                    LOGIN_FAILURES.setdefault(client_ip, []).append(now)
                self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "Incorrect username or password."})
                return
            with LOGIN_FAILURES_LOCK:
                LOGIN_FAILURES.pop(client_ip, None)
            csrf, headers = self.create_session(connection, user["id"])
            self.send_json(
                HTTPStatus.OK,
                {"user": user_json(user), "csrf_token": csrf},
                headers,
            )
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def submit_kudos(self, connection, session):
        try:
            data = self.read_json()
            recipient_id = data.get("recipient_id")
            if not isinstance(recipient_id, int) or isinstance(recipient_id, bool):
                raise ValueError("Choose a colleague.")
            kudos_id = create_kudos(
                connection, session["id"], recipient_id, data.get("message")
            )
            self.send_json(HTTPStatus.CREATED, {"id": kudos_id})
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def moderate(self, connection, session, kudos_id, delete):
        if not session["is_admin"]:
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "Administrator access is required."})
            return
        try:
            data = self.read_json()
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        reason = data.get("reason", "")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300:
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Provide a moderation reason of up to 300 characters."},
            )
            return
        entry = connection.execute(
            "SELECT id FROM kudos WHERE id = ? AND is_visible = 1", (kudos_id,)
        ).fetchone()
        if entry is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Kudos was not found."})
            return
        action = "delete" if delete else "hide"
        moderated_at = timestamp()
        connection.execute(
            """INSERT INTO moderation_log
               (kudos_id, moderator_id, action, reason, moderated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (kudos_id, session["id"], action, reason.strip(), moderated_at),
        )
        if delete:
            connection.execute("DELETE FROM kudos WHERE id = ?", (kudos_id,))
        else:
            connection.execute(
                """UPDATE kudos
                   SET is_visible = 0, moderated_by = ?, moderated_at = ?,
                       reason_for_moderation = ?
                   WHERE id = ?""",
                (session["id"], moderated_at, reason.strip(), kudos_id),
            )
        self.send_json(HTTPStatus.OK, {"ok": True})


def main():
    initialize_database()
    server = ThreadingHTTPServer((HOST, PORT), KudosHandler)
    print(f"Kudos is available at http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
