# Kudos System Specification

## Purpose and Scope

Provide an internal web app where authenticated colleagues can recognize one another, see a shared recent feed, and let administrators moderate inappropriate posts. This is a self-contained MVP because no existing portal, identity provider, or application framework was present in the project folder.

## Functional Requirements

### User Stories

1. As an employee, I can create a local account and sign in to the app.
2. As a signed-in employee, I can choose a colleague from the employee list and send them a short message of appreciation.
3. As a signed-in employee, I can see the most recent visible kudos shared by the team.
4. As an administrator, I can hide an inappropriate post or permanently delete it, and record a reason for the action.

### Acceptance Criteria

- The initial administrator is bootstrapped at first run; the app generates a random password unless `KUDOS_ADMIN_PASSWORD` is configured.
- Users must sign in to view the employee list or feed, and each user can only create kudos as themselves.
- The recipient must be another registered colleague. A message is required and limited to 500 characters.
- The feed shows at most 50 visible entries, newest first, with sender, recipient, message, and date.
- The server rejects a repeated message to the same person by the same sender within 10 minutes and caps each sender at 20 posts per UTC day.
- Only administrators can hide or delete a post. Moderation requires a reason; hide retains the post and moderation details, while delete permanently removes the post.
- User-provided content is rendered as text, not executable markup. API validation failures return a useful error.
- The layout adapts to narrow screens and uses native form controls.

## Technical Design

### Architecture

- Python standard library HTTP server, browser JavaScript, and SQLite. No third-party runtime dependencies.
- `app.py` owns HTTP routes, password/session handling, validation, persistence, and moderation authorization.
- `static/` contains the responsive single-page interface.
- `kudos.db` is created on first launch and may be relocated using `KUDOS_DATABASE`.

### Database Schema

#### `users`

| Field | Type | Notes |
|---|---|---|
| `id` | integer primary key | Internal identifier |
| `username` | text, unique, not null | Lowercase login name |
| `display_name` | text, not null | Shown in the feed and recipient picker |
| `password_hash` | text, not null | Salted PBKDF2-HMAC-SHA256 hash |
| `is_admin` | integer, not null, default 0 | Controls moderation authorization |
| `created_at` | text, not null | UTC ISO-8601 timestamp |

#### `sessions`

| Field | Type | Notes |
|---|---|---|
| `token_hash` | text primary key | Hash of the HttpOnly cookie token |
| `user_id` | integer, not null, foreign key | References `users.id`, cascade on user deletion |
| `csrf_token` | text, not null | Random token returned only to the signed-in client |
| `csrf_hash` | text, not null | Checked on state-changing requests |
| `expires_at` | text, not null | UTC ISO-8601 timestamp; seven-day session |

#### `kudos`

| Field | Type | Notes |
|---|---|---|
| `id` | integer primary key | Post identifier |
| `sender_id` | integer, not null, foreign key | References `users.id` |
| `recipient_id` | integer, not null, foreign key | References `users.id`; must differ from sender |
| `message` | text, not null | Trimmed appreciation, maximum 500 characters |
| `message_key` | text, not null | SHA-256 of normalized text, used for duplicate detection |
| `created_at` | text, not null | UTC ISO-8601 timestamp |
| `is_visible` | integer, not null, default 1 | Hidden posts are excluded from the public feed |
| `moderated_by` | integer, nullable, foreign key | Administrator who hid the post |
| `moderated_at` | text, nullable | UTC moderation timestamp |
| `reason_for_moderation` | text, nullable | Required when a post is hidden or deleted |

#### `moderation_log`

| Field | Type | Notes |
|---|---|---|
| `id` | integer primary key | Moderation event identifier |
| `kudos_id` | integer, not null | Original post ID; intentionally retained after permanent deletion |
| `moderator_id` | integer, not null, foreign key | References `users.id` |
| `action` | text, not null | `hide` or `delete` |
| `reason` | text, not null | Administrator-provided reason |
| `moderated_at` | text, not null | UTC moderation timestamp |

### API Endpoints

All responses are JSON except the static app. Authenticated state-changing requests require the session cookie and `X-CSRF-Token`.

| Method and path | Access | Behavior |
|---|---|---|
| `POST /api/register` | Public | Create a non-admin account and sign it in |
| `POST /api/login` | Public | Authenticate and issue an HttpOnly session cookie |
| `GET /api/me` | Signed in | Return current user and CSRF token |
| `POST /api/logout` | Signed in | Revoke current session |
| `GET /api/users` | Signed in | List colleagues except the current user |
| `GET /api/kudos` | Signed in | Return up to 50 visible posts, newest first |
| `POST /api/kudos` | Signed in | Create a validated post; enforce duplicate and daily limits |
| `POST /api/kudos/{id}/hide` | Administrator | Hide post and store moderation reason, actor, and timestamp |
| `DELETE /api/kudos/{id}` | Administrator | Permanently delete post; request must include a reason |

Errors use an appropriate HTTP status and an `{ "error": "..." }` response body.

### Frontend Components

- Sign-in and account-creation form.
- Kudos composer with colleague selector, character counter, and confirmation/error messages.
- Shared recent feed with safe text rendering.
- Administrator-only moderation actions on feed entries.
- Responsive dashboard layout.

### Security and Privacy

- Passwords use PBKDF2-HMAC-SHA256 with a per-password random salt.
- Session identifiers are random, stored server-side as hashes, and sent in `HttpOnly`, `SameSite=Strict` cookies. Set `KUDOS_SECURE_COOKIE=1` behind HTTPS.
- State-changing authenticated requests use a per-session CSRF token. Browser content is inserted as text, and responses set restrictive browser security headers.
- Failed sign-ins are rate-limited to 10 attempts per IP per five minutes in the running process.
- Server-side checks enforce authorization, recipient validity, message size, duplicate detection, and rate limits; frontend validation is not trusted.
- Account self-registration is enabled in this MVP. Run it only on a trusted internal network or restrict registration at the network/reverse-proxy layer. For production, integrate the organization’s SSO and account lifecycle rather than treating self-registration as employee verification.
- Use HTTPS, protect the database file and backups, and configure a strong bootstrap-admin password. The default bind address is loopback.

### Performance and Operations

- SQLite indexes support recent visible-feed queries and duplicate detection.
- Feed reads are capped at 50 entries; no cache is used, so newly submitted or moderated content is reflected on refresh.
- HTTP access requests are logged to standard output. Database and server errors are not intentionally hidden.
- Back up the SQLite database before upgrades; the MVP has no automated backup or migration service.

## Implementation and Test Plan

1. Create the SQLite schema and bootstrap an administrator.
2. Implement account creation, sign-in, session cookies, and CSRF-protected requests.
3. Implement colleague lookup, kudos creation, public feed, and validation/rate limits.
4. Implement administrator hide/delete actions and moderation metadata.
5. Build the responsive dashboard and connect it to the API.
6. Run `python -m unittest` to verify message validation, duplicate/rate limits, feed access, and moderation authorization.
7. Deploy behind the organization’s HTTPS reverse proxy and restrict network access before using real employee data.
