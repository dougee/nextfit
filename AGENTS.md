# NextFit project instructions

- Preserve the public calendar parser and the offline demo/live distinction.
- Single personal account only. No availability manipulation or parallel session booking.
- Booking opens 50 elapsed hours before class. Use UTC for persisted times and current America/Vancouver tzdata for wall times.
- Verify the authenticated final amount due, one intended participant, the exact occurrence, and an eligible active recreation membership that covers the class date, activity and facility. Evaluate monthly and annual passes for the intended participant. Never buy, renew or modify a membership. The owner permits a displayed `$0.00` without a currency code only in the verified Maple Ridge workflow on the approved HTTPS checkout origin. Record the displayed amount, whether the currency code appeared, and the verified membership type. Live submission is disabled until the supervised approval gate is satisfied.
- Verify the class ID, date, start time and facility on the original public landing page. Require the exact room for room rules and omit that requirement only for explicitly selected facility rules. If both scopes match, use the room requirement. Never infer a room from another occurrence. When checkout omits the room, require the same canonical occurrence ID, date and start time. Allow a recognized unselected payment option only when no payment information, instrument or financial commitment is required.
- Require explicit order success and a matching registered entry for the intended occurrence and participant. In the validated Maple Ridge workflow, the statusless activity list corroborates the order only when complete before and after snapshots differ by exactly one matching activity. Treat waitlisted, pending, cancelled and ambiguous entries as insufficient proof of success. Block new submissions while any outcome remains uncertain.
- Use existing portal UI and normal user controls. No CAPTCHA/queue bypass, bot evasion, unauthorized endpoints, or aggressive retry loops.
- Permit the documented HTTPS reCAPTCHA iframe paths only below the approved embedded checkout. Pause for interactive verification and keep the supervised browser available for the account owner. Treat a reCAPTCHA service error as a blocked checkout.
- Never request credentials in a chat or commit account data, session state, passwords, API tokens, .env, logs with secrets, traces, or the local SQLite database.
- Tests and GitHub Actions must not make live bookings. Use local fixtures and synthetic profiles.
- Keep database schema migrations backward-compatible. Prior to tests, use isolated temporary DBs.
- Run `python -m unittest discover -s tests -v` and `node --test tests/test_filters.js` plus offline browser smoke when Chromium is available.
- See docs/PHASE_2_CODEX_PROMPT.md for the next milestone and verification gates.
