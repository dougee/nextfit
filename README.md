# NextFit — personal Maple Ridge fitness planner

A local, single-user assistant for discovering public fitness classes, following recurring classes, and calculating their registration openings exactly 50 elapsed hours before the start. Phase 3 preserves the validated Phase 2 `v0.2.0` baseline. The dashboard creates manual reminders and simulated outcomes for demo classes. The one-occurrence controlled booking trial starts disabled and requires separate approval for its selected rule.

## Quick start on Ubuntu ThinkPad

With Python 3.12+ and an internet connection to official package repositories:

```bash
cd nextfit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install --with-deps chromium firefox
python -m nextfit.app
```

Open **http://127.0.0.1:8765**. The app starts paused and stores preferences/history in `data/nextfit.db`. The public browser fetch is optional, user initiated by default. It needs network access to cityofmapleridge.perfectmind.com and the site's normal public resources.

1. Open **Find classes → Refresh from PerfectMind**. This reads public calendar cards only. Pagination is bounded to four pages per refresh; it is not guaranteed to cover every listed class.
2. Search for the class and select a **Location** (or All locations) and **Day** to narrow results. For a live class at a recognized facility, choose **Follow this room weekly** or **Follow any room at this facility**. Both use the class name, weekday and Vancouver start time. Existing rules keep their exact locations. Click **Follow weekly** for demo classes or other exact locations. Follow another occurrence if you want another day.
3. Open **Recurring classes** to review/disable rules.
4. Open **Overview → Resume scheduler**. The **Location** filter under My upcoming classes changes only the displayed list, not your rules, counts or scheduler behaviour. The scheduler checks every 10 seconds, including after app restarts. A due real class is marked **Ready to register** with a direct portal link. No authenticated registration is made.
5. To exercise the full simulated workflow, open **Settings → Load demo classes**, select **Follow weekly** on the first demo Pilates class, resume the scheduler and click **Check due classes now**. Demo classes represent independent dummy data and never contact PerfectMind. Fee, full-class and membership-failure examples are included.
6. Configure holiday dates in Settings. The app skips classes taking place during these dates. Pausing or holiday mode does not cancel registrations already made separately in PerfectMind.

## Optional periodic discovery

For an opt-in public refresh every six hours:

```bash
NEXTFIT_DISCOVERY_INTERVAL_MINUTES=360 python -m nextfit.app
```

Minimum allowed interval is 60 minutes. Manual refresh is limited to one per minute; no aggressive retries. Discovery has a separate asynchronous worker so browser navigation does not delay the due-job scan. A failed or changed page never enables submission. Old or missing opportunities are marked stale and not newly scheduled. There is no guarantee of class availability, and each refresh is limited to the classes available through its four-page scan.

## Docker / Synology DS920+

Install Docker/Container Manager as appropriate. From the project folder:

```bash
cp .env.example .env
# Optionally edit .env: set a long dashboard password and discovery interval.
docker compose up -d --build
docker compose logs -f
```

The published port binds only to **127.0.0.1:8765**; do not open router ports or publish the dashboard through a public tunnel. If on the NAS, use an SSH local port forward over your existing private LAN or Tailscale connection from a trusted machine:

```bash
ssh -L 8765:127.0.0.1:8765 YOUR_NAS_USER@YOUR_NAS_PRIVATE_ADDRESS
```

Then open http://127.0.0.1:8765 on that machine. Optional dashboard basic authentication uses username `nextfit` and `NEXTFIT_DASHBOARD_PASSWORD`; credentials are not sent to PerfectMind. Do not expose plain HTTP to the LAN/internet. A direct mobile/Tailscale HTTPS reverse proxy is a future deployment configuration, not enabled here. Keep the Compose named volume `nextfit_data` for persistence and back it up with SQLite-aware tooling or while the container is stopped. Do not put the database or .env in Git.

The Phase 2 Docker build is pending because the authoring environment could not access the Docker daemon. The image includes Firefox for the booking flow and Chromium for public discovery. To build a Chromium-only image, set `NEXTFIT_BOOKING_BROWSER=chromium` in the Compose `.env`. Use the ThinkPad desktop for the authenticated walkthrough and keep the private Playwright session out of the Docker volume and Synology deployment. Use a single app process and test backup and restore before relying on production.

## Development and testing

```bash
python -m pip install httpx2
python -m unittest discover -s tests -v
node --test tests/test_filters.js
python scripts/smoke_ui.py
```

`scripts/smoke_ui.py` exercises the actual browser UI against a temporary SQLite database without contacting PerfectMind. It requires the Playwright browser installed. Set `CHROMIUM_PATH` only when using a working locally installed Chromium executable. Optional `SCREENSHOT_PATH` and `MOBILE_SCREENSHOT_PATH` save local screenshots. GitHub Actions runs the backend suite, synthetic Playwright booking tests, and the JavaScript filter suite. The offline dashboard smoke is a local step. All automated booking tests isolate the database and fulfill browser requests in-process with fictional account data.

### Verification status

- The project owner validated Phase 1 discovery, location filtering and recurring scheduling on the Ubuntu ThinkPad.
- A read-only refresh during Phase 2 returned 113 cards across the four expected public states. Public DOM fixture coverage checks that Closed cards and repeated course numbers on different dates preserve their distinct occurrence IDs.
- Phase 2 tests exercise synthetic embedded checkout, session restoration, and registration history in Chromium and Firefox. The live Firefox inspection reached the final review and stopped before submission. Maple Ridge displays `$0.00` without a currency code. The owner approved this exact display for the verified Maple Ridge checkout only. The authenticated account, membership, occurrence, payment controls and registration history still govern whether an automated dry run can pass.
- Docker build and Synology verification are pending.

## Important scheduling information

The City confirms 50 hours before land fitness class start. NextFit calculates by converting Vancouver wall times to UTC and subtracting 50 elapsed hours. Pinned tzdata includes BC's change to UTC-7 year-round after March 8, 2026; ambiguous or nonexistent historical clock times are rejected. Dashboard display times are produced by the server with the same database, rather than relying on a potentially outdated browser time zone.

- City fitness page: https://www.mapleridge.ca/art-parks-rec/programs-registration/fitness
- Maple Ridge time change: https://www.mapleridge.ca/news/city-maple-ridge-reminds-residents-no-clock-change-nov-1
- Portal: https://cityofmapleridge.perfectmind.com/23724/Reports/BookMe4BookingPages/Classes?calendarId=108b2c72-baca-46b1-8825-6650e09af976&widgetId=47fd20cf-24b1-4cbe-89a0-d25473cacb49&embed=False

The project owner reported on Dec 20, 2026 that City staff confirmed by telephone that automated booking for one personal account is permitted. Use the normal portal controls at a moderate rate and stop on a challenge, consent prompt or unexpected checkout state.

## Phase 2 authenticated booking

On the ThinkPad, use the headed walkthrough from a local terminal:

```bash
python -m nextfit.booking_cli --browser firefox login
python -m nextfit.booking_cli candidates
python -m nextfit.booking_cli --browser firefox inspect OCCURRENCE_ID --diagnostics
```

Log in directly in the selected browser and type `SAVE` in the terminal once the signed-in account is visible. Firefox is the booking default. Pass `--browser chromium` before the command or set `NEXTFIT_BOOKING_BROWSER=chromium` to use Chromium. Each engine has separate saved state. Use `inspect --fresh` for a clean, unsaved comparison. Before checkout, check account history and choose an unbooked occurrence. At the final review, stop before the registration control.

The booking engine supports explicit dry runs, one owner-approved supervised final action, and read-only reconciliation. Its Maple Ridge adapter verifies the signed-in checkout, order confirmation and account schedule.

See [the Phase 2 runbook](docs/PHASE_2_RUNBOOK.md) for local data handling, the walkthrough, and the criteria for enabling supervised and unattended operation.

See [the checkout security policy](docs/SECURITY.md) for the zero-amount exception and audit fields.

## Phase 3 controlled trial

On the ThinkPad, use **Overview → Booking trial** to save one real recurring rule as a draft, inspect its next opening and enable, pause or disable the trial. The dashboard shows scheduler health and the local Activity outcome. Desktop alerts are optional per event. Live execution requires an approved rule, verified supervised outcome, configured account and saved Firefox session. See [the Phase 3 runbook](docs/PHASE_3_RUNBOOK.md) for activation and restart recovery.

## v0.1.1 change

Added dynamic facility/location filters to Find classes and My upcoming classes. Filters combine with existing source, day and text search and retain their selection through refresh when available. No database migration or live booking changes. The complete v0.1.0 release remains separate.

## v0.1.2 public discovery repair

PerfectMind was observed returning `Closed` alongside Register, Waitlist, and More Info on December 20, 2026. The earlier parser rejected this state and stopped the entire import. v0.1.2 imports Closed cards with their actual state and excludes them from new ready-to-register reminders. It safely skips malformed/unrecognized cards, quarantines conflicting occurrence IDs, and displays fixed diagnostic reasons and counts in sync status and the activity log. An all-invalid snapshot is not applied. Public reads remain unauthenticated; live registration is disabled.

If a refresh reports skipped cards, the imported list may be incomplete. A successful refresh does not prove live availability or $0 checkout. If discovery fails, send the safe sync status text (not account credentials or full browser traces). Local regression tests reproduce the observed Closed cards, mixed malformed/valid snapshots, conflicts, and all-invalid snapshots.

### Upgrade an unmodified v0.1.1 installation

Stop NextFit (Ctrl+C in its terminal). Back up your existing project and database. Extract this version over the existing project source tree only, without removing the local `data/` directory, SQLite files, `.env` or virtual environment. If your local checkout has changes, merge the new source changes instead of overwriting those changes. No database migration or new dependencies are required. Restart using the same command as before and refresh once.
