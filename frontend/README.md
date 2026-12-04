# TouristShield front end (connected to the API)

The same screens as the published prototype. When `config.js` points to a running back end, these parts use real data:
sign-up with OTP, log in, guide search and profiles, trusted contacts, bookings, the guide dashboard (accept or decline),
and trips: start, location, check-in, SOS and the public tracking page `track.html` that contacts open from their SMS.
The guide profile with ID and selfie upload, and the administrator's verification queue (view documents, approve, reject, ask for more information) are connected too.
Reviews and reports (tourist), review replies (guide), and the administrator's reports, flagged reviews, suspend and reinstate are connected as well.
Every screen except the map is now using the real back end.

## Run it on your computer
1. Start the back end (see the back end README) with `ALLOWED_ORIGINS=http://localhost:5500` in its environment.
2. In this folder run: `python -m http.server 5500`
3. Open http://localhost:5500 in Chrome or Edge.
4. For a test guide login use phone 01700000001 after setting its password in the database (seed users have none).

## Demo mode
Set `window.API_BASE = ""` in `config.js` and the page works on its own with sample data, like the published prototype.

## Before you put it online
- Deploy the back end over HTTPS first, then put its address in `config.js` and in the back end's `ALLOWED_ORIGINS`.
- The log-in token is kept only in memory, so a page reload logs you out. That is safe but inconvenient.
