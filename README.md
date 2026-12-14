# Kudos

A small internal team-appreciation app built with Python's standard library and SQLite.

## Run locally

Requires Python 3.10 or later; there are no packages to install.

```powershell
python app.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). On its first run, the app creates a local SQLite database and prints a one-time generated password for the `admin` account. You can set an initial password before first launch instead:

```powershell
$env:KUDOS_ADMIN_PASSWORD = "choose-a-strong-password"
python app.py
```

Colleagues can create accounts using the account-creation link. New accounts are not administrators. The first administrator can hide or permanently delete feed messages and must supply a moderation reason. Messages are limited to 500 characters; duplicate submissions and more than 20 kudos per sender per UTC day are rejected. Failed sign-ins are rate-limited per client IP.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `KUDOS_HOST` | `127.0.0.1` | Bind address; keep loopback unless deploying behind a trusted proxy |
| `KUDOS_PORT` | `8000` | HTTP port |
| `KUDOS_DATABASE` | `kudos.db` beside `app.py` | SQLite database location |
| `KUDOS_ADMIN_PASSWORD` | Random, first startup only | Password for the initial `admin` account |
| `KUDOS_SECURE_COOKIE` | unset | Set to `1` when HTTPS is terminated by a trusted reverse proxy |

This is a self-contained MVP, not an SSO-integrated production portal. Before exposing it beyond localhost, use HTTPS, restrict network access and registration, protect database backups, and integrate company identity management. See [SPECIFICATION.md](SPECIFICATION.md) for requirements, schema, API, and security details.

## Tests

```powershell
python -m unittest
```
