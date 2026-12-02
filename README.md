# cert-dispatch

A local tool for emailing personalised certificates (one PDF or image per person) in bulk, with a live dashboard.

You give it a recipients CSV, the certificate files (individually or as a `.zip`), and an email subject and body. It validates everything **before** sending, sends one email per recipient with the correct attachment, and shows progress live, filterable by **Sent / Failed / Pending / Invalid / Unknown**.

> **Status:** backend, database, browser UI and tests are implemented (126 tests passing). Not yet done: sample data, `scripts/run_fake_smtp.py`, an end-to-end 200-recipient run, and real-provider/TLS verification. See [HOW_TO_RUN.txt](HOW_TO_RUN.txt) to start it.

---

## Table of contents

1. [Features](#features)
2. [Important: "Sent" is not "Delivered"](#important-sent-is-not-delivered)
3. [Tech stack](#tech-stack)
4. [Project structure](#project-structure)
5. [Input format](#input-format)
6. [Validation phase](#validation-phase)
7. [Data model](#data-model)
8. [Sending logic](#sending-logic)
9. [Crash recovery and the `unknown` status](#crash-recovery-and-the-unknown-status)
10. [API reference](#api-reference)
11. [Dashboard UI](#dashboard-ui)
12. [Security and robustness](#security-and-robustness)
13. [Configuration](#configuration)
14. [Setup](#setup)
15. [SMTP provider notes](#smtp-provider-notes)
16. [Improving inbox placement](#improving-inbox-placement)
17. [Testing](#testing)
18. [Git branches](#git-branches)
19. [Roadmap](#roadmap)
20. [Definition of done](#definition-of-done)
21. [Screenshots](#screenshots)
22. [License](#license)

---

## Features

- CSV + certificate upload (multiple files or one `.zip`), with safe unzipping
- Full pre-send validation; nothing is sent until you press **Start**
- Downloadable report of invalid rows with reasons
- One background worker per campaign; pause, resume, retry
- Never sends a duplicate or the wrong attachment
- Live dashboard over Server-Sent Events (SSE) with auto-reconnect
- Crash-safe: interrupted sends become `unknown` for you to verify
- SMTP credentials are kept in memory only, never stored or logged

## Important: "Sent" is not "Delivered"

**"Sent" means the SMTP server accepted the message.** It does not guarantee inbox delivery. The message can still be bounced later, filtered as spam, or delayed. The dashboard shows this in a tooltip. Check your provider's bounce notifications for the final outcome.

## Tech stack

| Area | Choice |
|---|---|
| Language | Python 3.11+ |
| Web | FastAPI + Uvicorn |
| ORM / DB | SQLAlchemy 2.x (typed style), SQLite at `data/cert_dispatch.db` (WAL + `busy_timeout`); URL comes from config so Postgres can be swapped in |
| Migrations | Alembic |
| Email | stdlib `smtplib`, one worker **thread** per campaign (blocking I/O, so no asyncio) |
| Live updates | Server-Sent Events (`sse-starlette` or hand-written `StreamingResponse`) |
| Config / schemas | Pydantic v2 + `pydantic-settings` |
| Frontend | Plain HTML, CSS and vanilla JS, no build step, served as static files |
| Tests | pytest, httpx, `aiosmtpd` (fake SMTP server) |
| Lint / format | ruff |

## Project structure

![Architecture](docs/architecture.png)

```
cert-dispatch/
├── README.md, LICENSE, pyproject.toml, .env.example, .gitignore
├── alembic.ini
├── alembic/                  env.py, versions/
├── app/
│   ├── main.py               app factory, static mount, startup recovery
│   ├── config.py             settings (pydantic-settings)
│   ├── db.py                 engine, SessionLocal, WAL pragma, get_session
│   ├── models.py             Campaign, Recipient
│   ├── schemas.py            request/response models
│   ├── enums.py              RecipientStatus, CampaignState
│   ├── api/
│   │   ├── campaigns.py      create, list, get, start, pause, resume, retry, export
│   │   ├── recipients.py     list / filter / search
│   │   └── events.py         SSE stream
│   ├── services/
│   │   ├── csv_parser.py     parse + validate rows
│   │   ├── certificates.py   save uploads, unzip safely, match files
│   │   ├── validators.py     email validation, dedupe, filename safety
│   │   ├── mailer.py         build message, SMTP send, error classification
│   │   ├── sender.py         CampaignWorker thread, send loop, state machine
│   │   └── events_bus.py     in-process pub/sub for SSE
│   └── static/
│       ├── index.html
│       ├── css/styles.css
│       └── js/               app.js, dashboard.js, upload.js
├── data/                     SQLite file (gitignored)
├── uploads/                  certificates per campaign (gitignored)
├── sample/                   sample CSV and PDFs
├── scripts/                  make_sample_data.py, run_fake_smtp.py
└── tests/                    parser, validators, certificates, mailer errors,
                              sender flow, crash recovery, API
```

## Input format

**Recipients CSV**: UTF-8 (BOM optional), header row required, headers are case-insensitive.

| Column | Required | Notes |
|---|---|---|
| `email` | yes | recipient address |
| `certificate` | yes | file name, e.g. `ayesha_khan.pdf` |
| `name` | no | used for `{name}`; falls back to the email's local part |

**Certificate files**: upload several files or one `.zip`. Allowed extensions: `pdf`, `png`, `jpg`, `jpeg` (configurable). CSV `certificate` is matched to a file by exact name, case-insensitive.

**Safe unzipping:** only the basename of each entry is used (blocks zip-slip and path traversal), directories and hidden files are skipped, oversized entries are rejected, and total extracted size is capped (zip-bomb guard).

Example:

```csv
email,certificate,name
ayesha@example.com,ayesha_khan.pdf,Ayesha Khan
bilal@example.com,bilal_ahmed.pdf,
```

## Validation phase

Nothing is sent here. Every row becomes a recipient with status `pending` or `invalid`, plus a readable error.

| Check | Result |
|---|---|
| Bad email syntax (`email-validator`, `check_deliverability=False`) | invalid |
| Duplicate email in the campaign | invalid: `duplicate of row N` (first wins) |
| Empty `certificate` value | invalid |
| Certificate file not found in uploads | invalid |
| Disallowed extension, or empty file | invalid |
| Same file used by two different emails | **warning** only (counted, not invalid) |
| CR/LF in subject, name or address | rejected (header injection) |

The summary reports total, ready, invalid (with per-reason counts) and warnings. Invalid rows can be downloaded as CSV with a reason column. Sending starts only when you press **Start**.

## Data model

**Campaign:** `id` (uuid str), `name`, `subject`, `body`, `state` (`draft | running | paused | done | stopped_error`), `last_error`, `created_at`, `started_at`, `finished_at`, `delay_seconds` (default 1.0)

**Recipient:** `id`, `campaign_id` (FK, indexed), `row_number`, `email`, `name`, `certificate_file`, `status`, `error`, `attempts`, `smtp_code`, `message_id`, `sent_at`, `updated_at`. Unique on (`campaign_id`, `email`).

**RecipientStatus:** `pending`, `sending`, `sent`, `failed`, `invalid`, `unknown`

SMTP credentials are **never** stored in the database, written to disk, or logged. They arrive with the Start request, live in worker memory only, and are discarded when the worker finishes.

## Sending logic

One `CampaignWorker(threading.Thread)` per running campaign, with a guard against double start.

1. Pick the next `pending` recipient, ordered by `row_number`.
2. In one committed transaction, set `sending` and increment `attempts`. Writing before sending is what makes crash recovery safe.
3. Check the connection (`noop()`); reconnect if needed.
4. Build an `EmailMessage`: From, To, Subject, plain-text body with `{name}` replaced (literal token replacement, never `str.format`), unique `Message-ID`, certificate attached with the right MIME type and filename.
5. Send and classify the outcome:

| Outcome | Result |
|---|---|
| Accepted | `sent`, with `sent_at` and `message_id` |
| `SMTPRecipientsRefused` or 5xx recipient/data rejection | `failed` (permanent), code and server text stored, **no retry** |
| 4xx, or connect/handshake failure **before** transmission | transient: retry up to `MAX_RETRIES` with backoff (2s, 4s, 8s + jitter); then `failed` ("temporary error, retries exhausted"), retryable by the user |
| Connection drops or times out **after** `DATA` began | `unknown`, **no auto-retry** (it may have been delivered; the user decides) |
| Auth failure (535 etc.) or sender refused | **fatal**: recipient back to `pending`, campaign `stopped_error` with a clear `last_error`, worker stops |
| Any other exception | `failed` with class and message (credentials never leaked), logged with traceback, continue |

6. Sleep `delay_seconds` between sends (interruptible via `threading.Event`).
7. Pause and stop use an event checked between recipients; pause finishes the current send first. Resume starts a new worker.
8. When no `pending` remain, the campaign becomes `done` and the connection closes cleanly.

**Retry actions:** "Retry failed" moves `failed` rows back to `pending` and resets attempts. `unknown` rows are included only if the user explicitly chooses to, with a confirmation.

**SMTP settings at Start:** host, port, security (`ssl | starttls | none`), username, password, from_address, optional from_name, delay_seconds. Socket timeout defaults to 30 s. A **Test connection** endpoint connects, authenticates and quits without sending.

## Crash recovery and the `unknown` status

On app startup:

- any recipient left in `sending` becomes `unknown` with the error "interrupted during send; verify manually"
- any campaign left `running` becomes `paused`
- `pending` rows simply continue when you resume

**Why `unknown` exists:** if the process dies, or the connection drops, mid-send, we cannot know whether the server accepted the message. Retrying automatically could send a duplicate, so we never do. Check your mail provider's Sent folder, then retry those rows by hand if needed.

## API reference

All routes are under `/api` and return JSON.

| Method | Path | Purpose |
|---|---|---|
| POST | `/campaigns` | multipart: `csv`, `certificates[]` and/or `zip`, `name`, `subject`, `body`; returns validation summary and campaign id |
| GET | `/campaigns` | list campaigns |
| GET | `/campaigns/{id}` | details with per-status counters |
| POST | `/campaigns/{id}/test-smtp` | check SMTP settings without sending |
| POST | `/campaigns/{id}/start` | start sending (SMTP settings in body) |
| POST | `/campaigns/{id}/pause` | pause after current send |
| POST | `/campaigns/{id}/resume` | resume (SMTP settings required again) |
| POST | `/campaigns/{id}/retry?statuses=failed[,unknown]` | requeue selected statuses |
| GET | `/campaigns/{id}/recipients?status=&q=&limit=&offset=` | list, filter, search |
| GET | `/campaigns/{id}/export?status=failed,invalid,unknown` | CSV download with error column |
| GET | `/campaigns/{id}/events` | SSE stream |
| GET | `/health` | liveness check |

**SSE events:** `counts` (six counters, campaign state, progress %), `recipient` (id, email, name, status, error, updated_at; emitted on every status change), `campaign_state`, and `heartbeat` every 15 s. A new client first gets a full snapshot, then deltas. `EventSource` auto-reconnects and re-syncs. The worker publishes through `events_bus` (a thread-safe queue per subscriber), which the SSE endpoint bridges to async.

## Dashboard UI

Single page, left sidebar: **New campaign**, **Live dashboard**, **History**, **SMTP settings**.

**New campaign screen**
- Two drop zones (CSV, certificates or zip) showing a green chip with file name and row/file count
- Subject input, message textarea with the hint "use {name} to personalise"
- After validation: "N ready" and "N invalid" pills, a breakdown (e.g. "3 bad emails, 2 duplicates, 2 missing files"), **Download issues**, and **Start sending**, which opens an SMTP settings modal (with Test connection)

**Live dashboard screen**
- Header: campaign name, state chip (Sending, Paused, Done, Stopped), Pause/Resume, Retry failed, Export failed CSV
- Six counter cards: Total, Sent, Failed, Pending, Invalid, Unknown
- Segmented progress bar (green sent, red failed, grey invalid), % complete, estimated time left
- Filter tabs (All, Sent, Failed, Pending, Unknown) and a search box (email or name)
- Table: recipient with initials avatar, email, status pill, detail/error; updates in place without flicker; pagination or virtual rendering for 200+ rows
- A toast with the exact reason on a fatal stop (e.g. authentication failed)
- Accessible (labels, focus states, `aria-live` counters); works at 1280 px and tablet width

**Palette**

| Use | Value |
|---|---|
| Page background | `#eef0fb` |
| Sidebar | `#1e1b4b`, text `#c7c9f0`, active `rgba(129,140,248,.22)` with white text |
| Primary button | gradient `#6366f1` to `#7c3aed`, white text |
| Secondary button | white, border `#d9dcf5`, text `#3730a3` |
| Cards | white, soft indigo shadow, radius 14-20 px |
| Font | Inter, falling back to system sans |

| Status | Background | Text |
|---|---|---|
| Sent | `#d1fae5` | `#047857` |
| Failed | `#ffe4e6` | `#be123c` |
| Pending | `#e0f2fe` | `#0369a1` |
| Invalid | `#f1f5f9` | `#475569` |
| Unknown | `#fef3c7` | `#b45309` |
| Sending | `#e0e7ff` | `#4338ca` |
| Total | `#eef2ff` | `#3730a3` |

## Security and robustness

- **No authentication.** This is a local tool. It binds to `127.0.0.1` by default and **must not be exposed publicly.**
- All user text is escaped in the DOM (`textContent`, never `innerHTML` with data)
- Exported CSVs neutralise formula injection (cells starting with `=`, `+`, `-`, `@` get a leading `'`)
- Uploaded filenames are sanitised; files live under `uploads/<campaign_id>/`; max upload size is configurable
- CR/LF rejected in subject, names and addresses (header injection)
- Passwords and SMTP auth exchanges are never logged; error messages are redacted
- Structured logging to console and `data/app.log` with rotation

## Configuration

Copy `.env.example` to `.env`:

```env
DATABASE_URL=sqlite:///data/cert_dispatch.db
UPLOAD_DIR=uploads
MAX_UPLOAD_MB=100
MAX_RETRIES=3
DEFAULT_DELAY_SECONDS=1.0
SMTP_TIMEOUT_SECONDS=30
ALLOWED_EXTENSIONS=pdf,png,jpg,jpeg
HOST=127.0.0.1
PORT=8000
```

## Setup

Requires Python 3.11+.

```powershell
# Windows PowerShell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
alembic upgrade head
uvicorn app.main:app
```

```bash
# macOS / Linux
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head
uvicorn app.main:app
```

Then open <http://127.0.0.1:8000>.

**Try it without a real mail account:**

```bash
python scripts/make_sample_data.py   # sample CSV (~10 rows with bad cases) + tiny PDFs
python scripts/run_fake_smtp.py      # debug SMTP server on :1025, prints received messages
```

In the app, use host `127.0.0.1`, port `1025`, security `none`.

## SMTP provider notes

- **Gmail:** requires an app password (2-step verification on). Daily sending limits apply (about 500 per day for personal accounts, so check current limits).
- **Outlook / Microsoft 365:** SMTP AUTH may need enabling; limits apply per account.
- Use port **587 with STARTTLS** or port **465 with SSL**.
- Keep `delay_seconds` at 1 or more to stay within provider rate limits.

## Improving inbox placement

- Send from a domain you control, with **SPF**, **DKIM** and **DMARC** set up
- Avoid spammy subject lines; keep the message plain and personal
- Keep attachments small
- Send in modest batches; warm up new domains and accounts gradually

## Testing

```bash
pytest
ruff check .
```

`aiosmtpd` runs a fake SMTP server that can accept, reject a recipient with 550, return 451 for the first N attempts, drop the connection mid-`DATA`, or reject login.

| Area | What is covered |
|---|---|
| CSV parser | BOM, header case, missing columns, blank lines, duplicates, bad emails, header injection |
| Certificates | zip-slip entry, zip-bomb limit, case-insensitive matching, disallowed extension |
| Sender | all-success run; mix of success, 550 and 451-then-success; mid-`DATA` drop gives `unknown` and no second send; auth failure gives `stopped_error` with the recipient back to `pending`; pause/resume; "retry failed" touches only failed rows |
| Recovery | worker killed while a row is `sending`: after restart it is `unknown`, pending rows resume, nobody is sent twice |
| API | SSE snapshot then deltas; export neutralises formulas; full flow upload, validate, start, done |
| **Invariant** | across all scenarios, each recipient gets **at most one** successful delivery |

## Git branches

| Branch | Contents |
|---|---|
| `main` | integrated, stable work; changes land via pull request |
| `feature/backend-api` | `app/` API, services, worker, config |
| `feature/database-layer` | `db.py`, `models.py`, Alembic migrations |
| `feature/frontend-ui` | `app/static/` UI |
| `test/test-suite` | `tests/` and test tooling |
| `docs/readme` | README and other documentation |

Naming follows `<type>/<short-description>` in lowercase kebab-case, with types `feature/`, `fix/`, `docs/`, `test/`, `chore/` and `refactor/`.

## Roadmap

1. Scaffold: `pyproject.toml`, `.gitignore`, `.env.example`, license, config, enums, logging
2. Database: `db.py`, `models.py`, Alembic and first migration
3. Input services: validators, CSV parser, certificates, with tests
4. Campaign creation API: validation summary, invalid-rows export, `/health`
5. Mailer: message building, error classification, test-connection, fake SMTP harness
6. Sender worker: state machine, pause/resume/retry, recovery, invariant tests
7. Events: `events_bus` and SSE
8. Frontend: both screens, SSE client, styling
9. Scripts, sample data, README polish
10. End-to-end run against the fake SMTP server, then `pytest` and `ruff`

## Definition of done

- All tests pass, `ruff` is clean, the app starts with one command
- The 200-recipient flow runs end to end with a live dashboard and correct filters
- Killing and restarting the server mid-run never causes a duplicate send; interrupted rows show as Unknown
- Every failure shows a specific, readable reason
- No credentials are ever written to disk or logs

## Screenshots

_Placeholder: add dashboard and new-campaign screenshots here once the UI exists._

## License

See [LICENSE](LICENSE).
