# Phase 2 booking on the ThinkPad

Firefox is the default for local login and inspection after the owner verified the intended participant, active monthly pass, class occurrence, and CAD $0.00 total in its signed-in Playwright checkout. The walkthrough stopped at the final review. Chromium remains selectable and both engines have exercised embedded checkout and session restoration against synthetic pages. The production checkout and history selectors still need validation before an automated dry run or supervised registration.

## Inspect one eligible class

1. Start the dashboard using the same SQLite database as Phase 1. Refresh the public calendar and use **Follow weekly** on one class you intend to take. Resume the scheduler and choose a class whose registration window is already open. Choose an occurrence that fits the regular rule, including its exact room, weekday and start time.
2. Install both Playwright browsers with `python -m playwright install --with-deps chromium firefox`. In a local terminal, run `python -m nextfit.booking_cli candidates` to obtain the public occurrence identifier.
3. Run `python -m nextfit.booking_cli --browser firefox inspect OCCURRENCE_ID --fresh --diagnostics`. Sign in manually. Check registration history first and choose an unbooked occurrence for the walkthrough. Follow the portal controls to the final review and stop before the final registration control.
4. Read the exact final amount due on the authenticated review, including currency, fees and tax. Check that it shows one registration for the intended participant, the correct class, date, time and room, and the active monthly pass. Locate the account registration history and identify the visible fields that distinguish a completed registration for the same occurrence and participant. If any of those facts is unclear, keep submission disabled.
5. Record only sanitized selector descriptions and visible status labels. Use placeholders for account and participant names, pass numbers, receipt references, and any other account details. Keep authenticated captures and browser traces off the repository and out of chat.

If the portal shows a challenge, waiver, consent prompt, payment form or unexpected navigation, close the inspection and investigate locally. Use the normal portal controls and stop before committing any registration.

## Compare browser behavior

Close the Firefox walkthrough before running `python -m nextfit.booking_cli --browser chromium inspect OCCURRENCE_ID --fresh --diagnostics`. Follow the same portal controls and stop at the same review. The diagnostic summary reports only approved hostnames, response codes, and fixed console and network categories. It excludes paths, query strings, headers, cookies, and console message bodies.

The previous NextFit request rule aborted the embedded `store-ca.perfectmind.com` navigation in both engines in an isolated reproduction. NextFit accepts checkout documents on that exact HTTPS origin and on `cityofmapleridge.perfectmind.com`. The browser still enforces its framing, content and cookie policies. If a walkthrough shows a framing or cookie-policy error, report the fixed diagnostic category.

To save a session, run `python -m nextfit.booking_cli --browser firefox login` and type `SAVE` once signed in. To save both portal origins after visiting the embedded page, add `--save-session` to the Firefox inspection command and type `SAVE` at the end. Leave off the flag for a comparison without persistence. Playwright saves approved cookies, local storage and IndexedDB; if the portal relies on state held only by the current tab, sign in again in the same browser when prompted.

## Run the supervised test after the binding is verified

Store the observed UI binding in code using sanitized selectors and public labels only. Keep the exact signed-in account, participant and monthly membership labels in the private local `account.json` file with mode `0600`. Its three keys are `account`, `participant`, and `membership`. Use the exact labels the reviewed adapter can read from the portal. Use one personal account per NextFit database.

```bash
python -m nextfit.booking_cli dry-run OCCURRENCE_ID
python -m nextfit.booking_cli supervise OCCURRENCE_ID
```

The dry run stops at the final review. It can open a cart in the portal as part of normal checkout. Before the supervised command, check any cart left by the dry run using the portal UI. For the supervised test, verify the review in the selected browser and type `BOOK` in the local terminal within two minutes to approve that one registration. The command checks for duplicates again, revalidates the checkout and current dashboard rules, and records authorization before clicking. A booking becomes **Confirmed** only when the account registration history shows the completed registration for the correct participant and occurrence.

If the outcome is uncertain, use the attempt ID from the terminal or **Activity**. If the process was killed during submission, allow the five-minute claim to expire first.

```bash
python -m nextfit.booking_cli reconcile ATTEMPT_ID
```

Reconciliation checks registration history only. An attempt with an uncertain result blocks further booking actions. If the history remains inconclusive, review it manually with the portal and keep booking disabled. Select **Activity → Export confirmed classes** to download only history-verified bookings. Add `--notify-desktop` to a booking command to send its outcome to the local desktop via `notify-send` when available.

## Local data and deployment

- Browser state lives under `${XDG_STATE_HOME:-$HOME/.local/state}/nextfit/perfectmind` as `storage_state.chromium.json` or `storage_state.firefox.json`. Older `storage_state.json` files are read by Chromium only. The directory requires mode `0700` and the files require mode `0600`. Both engines share the same account configuration, binding key and session lock. Keep these files out of Git, container images and shared backups.
- Use `python -m nextfit.booking_cli --browser firefox forget-session` to remove the Firefox state, or select Chromium to remove its state. Use the portal’s account controls to manage any server-side session. Run `login` again after expiry. Keep the same local binding key and authorized account when reconciling an existing attempt.
- The SQLite migration adds booking tables and leaves the previous rules, classes and reminders readable. Back up the database privately before upgrading. Activity records fixed diagnostic messages, public occurrence data, attempt IDs, times, and a history reference when the adapter can verify one. It never needs passwords or cookies. Keep the database and exported calendar private.
- Continue binding the Docker dashboard to loopback. The authenticated browser is a separate local command on the ThinkPad. Validate the image on the ThinkPad and verify storage and access on Synology before considering unattended operation.

## Go/no-go checks

- **Before live dry run** — verify sign-in, the exact account and participant, the active monthly membership, the intended occurrence, a complete registration history view, and an explicit final CAD $0.00 on the real checkout. Validate the actual controls with sanitized fixtures.
- **Before the first supervised click** — complete a live dry run for the chosen occurrence. Confirm the 50-hour window, the matching enabled rule, availability, a single participant, no existing registration, and the owner’s explicit approval while the review is visible.
- **Before any unattended mode** — verify the supervised success in the account history, complete the ThinkPad and Synology deployment checks, and obtain the owner’s separate approval. The current application has no unattended submission path.
