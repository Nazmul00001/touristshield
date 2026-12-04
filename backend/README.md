# TouristShield back end (all six steps: accounts, search, bookings, trips, SOS, guide verification, reviews and moderation)

Python 3.11+ (FastAPI) and PostgreSQL 13+.

## First-time setup (Windows)
1. Install PostgreSQL from postgresql.org. Remember the password you set for the `postgres` user.
2. Create the database and load the three SQL files, in this order:
   ```
   psql -U postgres -c "CREATE DATABASE touristshield"
   psql -U postgres -d touristshield -f db/01_schema.sql
   psql -U postgres -d touristshield -f db/02_auth.sql
   psql -U postgres -d touristshield -f db/03_trips.sql
   psql -U postgres -d touristshield -f db/04_verification.sql
   psql -U postgres -d touristshield -f db/05_moderation.sql
   psql -U postgres -d touristshield -f db/99_seed.sql      (sample guides, testing only)
   ```
3. In this folder:
   ```
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env     (then edit DATABASE_URL with your password)
   ```
4. Make a key for encrypting identity documents (keep it secret, back it up separately: without it the stored documents cannot be read):
   ```
   python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
   ```
   Put the result in `DOC_ENCRYPTION_KEY`. Uploaded files go to `DOC_STORAGE_DIR` (default `private_docs`). Keep that folder out of git and out of any public web folder.
   Set the variables from `.env` in your terminal, for example:
   ```
   set DATABASE_URL=postgresql://postgres:YOURPASSWORD@localhost:5432/touristshield
   set APP_ENV=dev
   ```
4b. Create an administrator and give the sample guides a password (they have none until you do):
   ```
   python -m app.cli create-admin "Site Admin" 01700000010 Passw0rd1
   python -m app.cli set-password 01700000001 Passw0rd1
   ```
5. Start the server: `uvicorn app.main:app --reload`
5b. In a second terminal (same variables set) start the timers: `python -m app.scheduler`
    It sends check-in reminders, raises missed check-in alerts and deletes old location points. Without it, no missed check-in alert is ever sent.
6. Open http://localhost:8000/docs to try every endpoint in the browser.

## Endpoints
| Method and path | What it does |
|---|---|
| POST /auth/register | Creates the account (tourist or guide) and sends a 6-digit OTP by SMS |
| POST /auth/resend-otp | New code, only after 60 seconds |
| POST /auth/verify-otp | Verifies the code, activates the account and returns a session token |
| POST /auth/login | Phone or email plus password. Returns a session token |
| POST /auth/logout | Ends the session |
| GET /me | The logged-in user (send `Authorization: Bearer <token>`) |
| GET /admin/ping | Example of a server-side role check (admin only) |
| GET /guides?area=&language=&min_rating=&sort=&page= | Public search. Verified guides only, 10 per page, sort by rating, price or newest |
| GET /guides/{id} | Guide profile with published reviews (verified guides only) |
| GET, POST /contacts, DELETE /contacts/{id} | Tourist's trusted contacts (maximum 5, consent SMS sent on add) |
| POST /bookings | Tourist books a guide. The server counts both dates, computes the cost and needs at least one contact |
| GET /bookings | A tourist's bookings, or a guide's requests. Requests older than 48 hours expire |
| POST /bookings/{id}/respond | Guide accepts or declines. Overlapping accepted dates are refused |
| POST /bookings/{id}/cancel | Tourist cancels, free until 24 hours before the start date |
| POST /trips | Start a trip for an accepted booking (from its start date). Needs a trusted contact. SMS with tracking link to contacts |
| GET /trips/current | The tourist's active trip, last check-in and next check-in due |
| POST /trips/{id}/location | Location point (only with location sharing on) |
| POST /trips/{id}/check-in | "I'm Safe". Resets the schedule. A late check-in tells the contacts the traveler is safe |
| POST /trips/{id}/end | Ends the trip, stops the tracking link, tells the contacts |
| POST /trips/{id}/revoke-link | Turns the tracking link off early |
| POST /trips/{id}/sos | SOS: SMS to every contact, alert to administrators, one SOS per trip |
| POST /sos/{id}/resolve | Traveler or administrator resolves (admin actions are written to the audit log) |
| GET /admin/sos | Administrator: open SOS events with delivery status per contact |
| GET /track/{token} | Public tracking page data for contacts (first name, last location, last check-in, SOS flag) |
| GET, PUT /guide/profile | Guide edits bio, areas (1 to 10), languages (1 to 5), price, experience. Partial drafts are allowed |
| POST /guide/documents | Upload ID photo or selfie (JPEG or PNG, 5 MB). Checked by file content, stored encrypted |
| POST /guide/submit-verification | Sends the profile for review (needs a complete profile, an ID and a selfie). Status becomes pending, hidden from search |
| GET, PUT /guide/availability | The guide's available dates |
| GET /admin/verifications, GET /admin/verifications/{guide} | Administrator: pending requests (oldest first, overdue after 48 h) and one request in detail |
| GET /admin/verifications/{guide}/documents/{id} | Administrator only: the decrypted document image. Every view is written to the audit log |
| POST /admin/verifications/{guide}/decision | approve, reject (reason required) or more_info (reason required). Notifies the guide and writes the audit log |
| GET /admin/audit | Recent audit log entries (with the reason for suspensions) |
| POST /bookings/{id}/review | Tourist reviews a completed trip once. Blocked words hold it for moderation. Published reviews update the average |
| POST /reviews/{id}/reply | The guide replies once to a review |
| GET /guide/reviews | The guide's own reviews |
| POST /reviews/{id}/flag | A tourist or the guide flags a review. It is hidden until an administrator decides |
| POST /bookings/{id}/report | Tourist reports a guide after a completed trip (overcharging, unsafe behaviour, fake identity, other) |
| GET /admin/dashboard | Counts: open SOS, pending verifications, open reports, flagged reviews |
| GET /admin/reports, POST /admin/reports/{id}/dismiss, POST /admin/reports/{id}/suspend | Administrator handles reports. Suspending needs a reason |
| POST /admin/guides/{id}/suspend, POST /admin/guides/{id}/reinstate, GET /admin/guides | Suspend (removes the guide from search, cancels future bookings, notifies everyone) or reinstate |
| GET /admin/reviews/flagged, POST /admin/reviews/{id}/approve, POST /admin/reviews/{id}/remove | Review moderation |

## Rules built in (from the SRS)
Password 8+ characters with a letter and a digit. Phone in Bangladesh mobile format, unique. OTP valid 5 minutes,
5 attempts, then blocked 15 minutes. Account locked 15 minutes after 5 failed logins. Sessions end after 30 minutes
of inactivity. Passwords are stored as bcrypt hashes, OTP codes and session tokens only as SHA-256 hashes.
Login errors never say whether the phone or the password was wrong.

## Tests
`set PYTHONPATH=.` then `pytest -q tests` (76 tests) (needs a PostgreSQL where it may create a test database. Set
`TEST_ADMIN_URL` to your admin connection string if your password differs from the default).

## Not done yet
- Real SMS: `app/sms.py` only prints messages (SMS_BACKEND=console). A gateway is still TBD-1 in the SRS.
  SMS retries happen instantly (3 tries). A real gateway should retry with a short delay.
- With `APP_ENV=dev` the API returns the OTP in its response so you can test without SMS. Never use dev mode in production.
- Blocked words for review moderation are a short default list (`BLOCKED_WORDS` in the environment, comma separated). Add Bangla words before a real launch.
- Profile photo upload, password reset, and the retention jobs for identity documents (kept 12 months after the account closes).
- Before going live: HTTPS, rate limiting by IP, and a secret store for the database password.
