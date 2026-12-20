# NextFit project instructions

- Preserve the public calendar parser and the offline demo/live distinction.
- Single personal account only. No availability manipulation or parallel session booking.
- Booking opens 50 elapsed hours before class. Use UTC for persisted times and current America/Vancouver tzdata for wall times.
- Public class price range is NOT the authenticated checkout total. Do not submit a purchase unless exact final amount due is verified CAD $0.00, valid membership, one intended participant, and correct occurrence. Live submission is disabled in v0.1.0.
- Use existing portal UI and normal user controls. No CAPTCHA/queue bypass, bot evasion, unauthorized endpoints, or aggressive retry loops.
- Never request credentials in a chat or commit account data, session state, passwords, API tokens, .env, logs with secrets, traces, or the local SQLite database.
- Tests and GitHub Actions must not make live bookings. Use local fixtures and synthetic profiles.
- Keep database schema migrations backward-compatible. Prior to tests, use isolated temporary DBs.
- Run `python -m unittest discover -s tests -v` and `node --test tests/test_filters.js` plus offline browser smoke when Chromium is available.
- See docs/PHASE_2_CODEX_PROMPT.md for the next milestone and verification gates.
