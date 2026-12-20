# Phase 2 booking on the ThinkPad

The local login and inspection commands are ready for a walkthrough. The booking engine has been exercised against synthetic account pages in Chromium. The production checkout and history controls still need to be observed on the signed-in Maple Ridge site before NextFit can run a live dry run or supervise a registration.

## Inspect one eligible class

1. Start the dashboard using the same SQLite database as Phase 1. Refresh the public calendar and use **Follow weekly** on one class you intend to take. Resume the scheduler and choose a class whose registration window is already open. Choose an occurrence that fits the regular rule, including its exact room, weekday and start time.
2. In a terminal on the ThinkPad, run `python -m nextfit.booking_cli login`. Sign in manually in Chromium. Type `SAVE` in the terminal once the correct signed-in account is visible to save that browser session locally. For an inspection without session persistence, run `python -m nextfit.booking_cli inspect` and sign in there.
3. Run `python -m nextfit.booking_cli candidates` to obtain the public occurrence identifier. Run `python -m nextfit.booking_cli inspect OCCURRENCE_ID` to open that occurrence from the public calendar in the headed browser. Follow the portal controls to the final review and stop before the final registration control.
4. Read the exact final amount due on the authenticated review, including currency, fees and tax. Check that it shows one registration for the intended participant, the correct class, date, time and room, and the active monthly pass. Locate the account registration history and identify the visible fields that distinguish a completed registration for the same occurrence and participant. If any of those facts is unclear, keep submission disabled.
5. Record only sanitized selector descriptions and visible status labels. Use placeholders for account and participant names, pass numbers, receipt references, and any other account details. Keep authenticated captures and browser traces off the repository and out of chat.

If the portal shows a challenge, waiver, consent prompt, payment form or unexpected navigation, close the inspection and investigate locally. Use the normal portal controls and stop before committing any registration.

## Run the supervised test after the binding is verified

Store the observed UI binding in code using sanitized selectors and public labels only. Keep the exact signed-in account, participant and monthly membership labels in the private local `account.json` file with mode `0600`. Its three keys are `account`, `participant`, and `membership`. Use the exact labels the reviewed adapter can read from the portal. Use one personal account per NextFit database.

```bash
python -m nextfit.booking_cli dry-run OCCURRENCE_ID
python -m nextfit.booking_cli supervise OCCURRENCE_ID
```

The dry run stops at the final review. It can open a cart in the portal as part of normal checkout. Before the supervised command, check any cart left by the dry run using the portal UI. For the supervised test, verify the review in Chromium and type `BOOK` in the local terminal within two minutes to approve that one registration. The command checks for duplicates again, revalidates the checkout and current dashboard rules, and records authorization before clicking. A booking becomes **Confirmed** only when the account registration history shows the completed registration for the correct participant and occurrence.

If the outcome is uncertain, use the attempt ID from the terminal or **Activity**. If the process was killed during submission, allow the five-minute claim to expire first.

```bash
python -m nextfit.booking_cli reconcile ATTEMPT_ID
```

Reconciliation checks registration history only. An attempt with an uncertain result blocks further booking actions. If the history remains inconclusive, review it manually with the portal and keep booking disabled. Select **Activity → Export confirmed classes** to download only history-verified bookings. Add `--notify-desktop` to a booking command to send its outcome to the local desktop via `notify-send` when available.

## Local data and deployment

- Browser state lives under `${XDG_STATE_HOME:-$HOME/.local/state}/nextfit/perfectmind`. The session directory requires mode `0700`. Its storage state, account configuration and binding key require mode `0600`. Treat the Playwright state like a password and keep it on a protected local user account. Keep these files out of Git, container images and shared backups.
- Use `python -m nextfit.booking_cli forget-session` to remove the saved local browser state. Use the portal’s account controls to manage any server-side session. Run `login` again after expiry. Keep the same local binding key and authorized account when reconciling an existing attempt.
- The SQLite migration adds booking tables and leaves the previous rules, classes and reminders readable. Back up the database privately before upgrading. Activity records fixed diagnostic messages, public occurrence data, attempt IDs, times, and a history reference when the adapter can verify one. It never needs passwords or cookies. Keep the database and exported calendar private.
- Continue binding the Docker dashboard to loopback. The authenticated browser is a separate local command on the ThinkPad. Validate the image on the ThinkPad and verify storage and access on Synology before considering unattended operation.

## Go/no-go checks

- **Before live dry run** — verify sign-in, the exact account and participant, the active monthly membership, the intended occurrence, a complete registration history view, and an explicit final CAD $0.00 on the real checkout. Validate the actual controls with sanitized fixtures.
- **Before the first supervised click** — complete a live dry run for the chosen occurrence. Confirm the 50-hour window, the matching enabled rule, availability, a single participant, no existing registration, and the owner’s explicit approval while the review is visible.
- **Before any unattended mode** — verify the supervised success in the account history, complete the ThinkPad and Synology deployment checks, and obtain the owner’s separate approval. The current application has no unattended submission path.
