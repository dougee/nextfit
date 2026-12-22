# Phase 2 booking on the ThinkPad

Firefox is the default for local login and inspection after the owner reached the signed-in Playwright checkout and stopped at the final review. Chromium remains selectable and both engines have exercised embedded checkout and session restoration against synthetic pages.

The live inspection verified the public occurrence landing controls and identified the checkout **Total**, **Payment Method**, and **Place My Order** controls inside the store iframe. Maple Ridge displays `$0.00` without a currency code. The owner approved that exact display only for the authenticated Maple Ridge workflow on the verified checkout origin. The signed-in **My Info** page showed membership and **Schedules** sections. Verify a history view that covers the intended occurrence and distinguishes registered entries before using it for duplicate checks or reconciliation.

## Evidence gates

| Stage | Evidence required |
| --- | --- |
| Original public landing | Match the class identifier, Vancouver occurrence date, start time and facility. An exact-room rule also requires the room in the primary content for this occurrence. Select the facility scope explicitly to follow any room there. Exact-room checks take precedence when both scopes match. The **Similar Events** table provides no room evidence for the selected occurrence. |
| Account and history before checkout | Match the intended account and participant. Verify an active pass covering the activity, facility and class date. Check the booking window, current availability, enabled rule, and complete **Current & Future Activities** list for existing or ambiguous registrations. |
| Participant and fee steps | The participant form must carry the original event and occurrence date and show one intended participant. Preserve the same class date and time in the membership-fee step and verify the zero membership fee. |
| Final checkout | Require one item and one intended participant. The cart can omit the room if its canonical occurrence identifier, date and time match the already verified landing. A matching title or time alone cannot carry the room forward. Require the exact final zero amount, a verified no-payment state, no selected instrument or payment information, and no financial commitment. A recognized unselected payment option may remain visible. Recheck history before the final decision. |
| Order and history after a separately approved submission | Combine an explicit successful order confirmation with an exact **Registered** entry for the same occurrence and participant. Compare like-for-like order references when shown. Cancelled, pending and waitlisted states do not establish success. An uncertain attempt blocks further submission until independently reconciled. |

## Inspect one eligible class

1. Start the dashboard using the same SQLite database as Phase 1. Refresh the public calendar and use **Follow weekly** on one class you intend to take. Resume the scheduler and choose a class whose registration window is already open. Choose an occurrence that fits the regular rule, including its exact room, weekday and start time.
2. Install both Playwright browsers with `python -m playwright install --with-deps chromium firefox`. In a local terminal, run `python -m nextfit.booking_cli candidates` to obtain the public occurrence identifier.
3. Run `python -m nextfit.booking_cli --browser firefox inspect OCCURRENCE_ID --fresh --diagnostics`. Sign in manually. Check registration history first and choose an unbooked occurrence for the walkthrough. Follow the portal controls to the final review and stop before the final registration control.
4. Read the exact final amount due on the authenticated review after fees and tax. Check for one registration for the intended participant and trace the occurrence to the verified public landing entry. Verify that the selected recreation pass is active, covers the activity and facility, and is valid on the class date. Record whether the portal displays a currency code. Compare a known completed manual registration with its account activity entry and any available order confirmation. Identify what establishes the exact occurrence, participant and status. If any required fact is unclear, keep submission disabled.
5. Record only sanitized selector descriptions and visible status labels. Use placeholders for account and participant names, pass numbers, receipt references, and any other account details. Keep authenticated captures and browser traces off the repository and out of chat.

Add `--check-review` to a manual inspection and type `CHECK` in the terminal once **Place My Order** is visible. This checks the observed iframe, cart, amount, payment controls and final button without clicking it. It does not establish the account, membership or history checks needed for an automated dry run.

Use `inspect OCCURRENCE_ID --check-account`, open **My Info**, and type `CHECK` to inspect all visible monthly and annual term passes and the **Activities → Current & Future** Schedules list. The City documents green as active and grey as expired or frozen. The profile check conservatively requires the displayed end date to extend past the class date when the cutoff time is unavailable. Verify coverage for the activity and facility separately. The inspection verifies that the visible schedule rows match the list's total count and compares the class name, day and start time. This list lacks a room and completed-registration status. A matching row needs further review before it can confirm a successful registration. [City Recreation Account Guide](https://www.mapleridge.ca/media/file/file-recreationaccountguide)

During the Firefox walkthrough, the selected occurrence's landing page showed the facility. The room appeared only in **Similar Events** rows for other occurrences, so the automated preflight stopped before enrollment. The account's schedule showed no matching row for the selected class. The inspected **Invoices** view had no receipt available to correlate with a completed manual registration. The live history and order confirmation binding remains disabled pending that evidence.

## Manual registration evidence

- The owner selected **Group Spin** at **Maple Ridge Leisure Centre**, December 23, 2026, **6:15–7:00 a.m. Vancouver time**. Firefox verified the canonical public occurrence, open registration window and facility. The landing page omitted the room. No recurring rule was changed during this walkthrough.
- The participant form carried the public event and date. The active annual pass covered the class day, and the portal applied the selected `$0` membership fee. The store iframe showed one matching class, participant, public course number, date and time range. The final total was `$0.00` with no displayed currency code. The recognized payment option was unselected and unavailable and the stable review showed no required payment information. [City rates and term memberships](https://www.mapleridge.ca/art-parks-rec/recreation-facilities/rates-memberships) · [City drop-in fitness schedules](https://www.mapleridge.ca/art-parks-rec/programs-registration/drop-schedules-activities)
- After the owner's single manual submission, the store stayed on checkout and showed an error in `#checkout-errors`. No successful order confirmation appeared. The complete Current & Future Activities view contained two rows before and after, with zero matching entries and no additions or removals. Keep the outcome unverified and avoid a retry until independently reconciled.
- For a future clean observation, a new row could corroborate explicit order success if the same participant's complete before and after snapshots show exactly one addition, the full class title, date, start and end time match, and the confirmation and checkout independently identify the same occurrence and participant. An unchanged or ambiguous schedule cannot establish success. This walkthrough did not validate that success path.

If an interactive reCAPTCHA challenge appears, complete the verification yourself in the open browser. At the local `--check-review` prompt, type `CHECK` to inspect the review again without placing an order. A reCAPTCHA service error blocks checkout and leaves the browser open until you end the inspection. Stop on waivers, consent prompts, required payment information or unexpected navigation. An available unselected payment option is compatible with a verified zero checkout.

## Compare browser behavior

Close the Firefox walkthrough before running `python -m nextfit.booking_cli --browser chromium inspect OCCURRENCE_ID --fresh --diagnostics`. Follow the same portal controls and stop at the same review. The diagnostic summary reports only approved hostnames, response codes, and fixed console and network categories. It excludes paths, query strings, headers, cookies, and console message bodies.

The previous NextFit request rule aborted the embedded `store-ca.perfectmind.com` navigation in both engines in an isolated reproduction. NextFit accepts checkout documents on that exact HTTPS origin and on `cityofmapleridge.perfectmind.com`. The browser still enforces its framing, content and cookie policies. If a walkthrough shows a framing or cookie-policy error, report the fixed diagnostic category.

In the restarted Firefox walkthrough, the manually submitted 9:30 a.m. Group Spin checkout returned HTTP 400 and displayed a reCAPTCHA connection error. The account showed no new matching activity or transaction. The retained checkout showed reCAPTCHA script and fetch resources from `www.google.com` and a release script from `www.gstatic.com`. The earlier navigation log grouped blocked third-party hosts, so it cannot identify the exact failed request after the fact. Local fixture tests reproduce the rejection of the provider's iframe navigation under the prior guard. The revised guard permits only the HTTPS Google widget frame paths below the embedded checkout. Diagnostic summaries now identify documented reCAPTCHA resource hosts and count allowed or blocked frame navigation, service errors and manual challenges. They omit site keys, response tokens and request URLs. A new live test still requires checking the account first. [Google reCAPTCHA frame requirements](https://developers.google.com/recaptcha/docs/faq#im_using_content-security-policy_csp_on_my_website._how_can_i_configure_it_to_work_with_recaptcha)

To save a session, run `python -m nextfit.booking_cli --browser firefox login` and type `SAVE` once signed in. To save both portal origins after visiting the embedded page, add `--save-session` to the Firefox inspection command and type `SAVE` at the end. Leave off the flag for a comparison without persistence. Playwright saves approved cookies, local storage and IndexedDB; if the portal relies on state held only by the current tab, sign in again in the same browser when prompted.

## Run the supervised test after the binding is verified

Store the observed UI binding in code using sanitized selectors and public labels only. Run `python -m nextfit.booking_cli configure-account` in a local terminal to enter the exact signed-in account and participant labels. The membership label is optional and helps choose among independently eligible passes. If the preference has expired, an eligible replacement can be used. The prompts hide the entered text and write the display labels to the private local `account.json` file with mode `0600`. Use one personal account per NextFit database.

```bash
python -m nextfit.booking_cli dry-run OCCURRENCE_ID
python -m nextfit.booking_cli supervise OCCURRENCE_ID
```

Add `--manual-login` to start a dry run with a fresh, unsaved browser session. The dry run checks account history before checkout and again at final review, validates the current booking window and rules, and requires a unique final submission control. It can open a cart as part of normal checkout and stops before that control. Before the supervised command, check any cart left by the dry run using the portal UI. For the supervised test, verify the review in the selected browser and type `BOOK` in the local terminal within two minutes to approve that one registration. The command checks for duplicates again, revalidates the checkout and current dashboard rules, and records authorization before clicking. A booking becomes **Confirmed** after an explicit successful order confirmation and a matching registered history entry for the correct participant and occurrence.

If the outcome is uncertain, use the attempt ID from the terminal or **Activity**. If the process was killed during submission, allow the five-minute claim to expire first.

```bash
python -m nextfit.booking_cli reconcile ATTEMPT_ID
```

Reconciliation reads registration history and compares it with any saved order evidence. An attempt with an uncertain result blocks further booking actions. If the immediate confirmation was lost, history must positively identify the exact registered occurrence, participant and an order reference. If the history remains inconclusive, review it manually with the portal and keep booking disabled. Select **Activity → Export confirmed classes** to download verified bookings. Add `--notify-desktop` to a booking command to send its outcome to the local desktop via `notify-send` when available.

## Local data and deployment

- Browser state lives under `${XDG_STATE_HOME:-$HOME/.local/state}/nextfit/perfectmind` as `storage_state.chromium.json` or `storage_state.firefox.json`. Older `storage_state.json` files are read by Chromium only. The directory requires mode `0700` and the files require mode `0600`. Both engines share the same account configuration, binding key and session lock. Keep these files out of Git, container images and shared backups.
- Use `python -m nextfit.booking_cli --browser firefox forget-session` to remove the Firefox state, or select Chromium to remove its state. Use the portal’s account controls to manage any server-side session. Run `login` again after expiry. Keep the same local binding key and authorized account when reconciling an existing attempt.
- The SQLite migration adds checkout amount and membership verification audit tables and leaves previous rules, classes, reminders and attempts readable. Activity shows the original final amount, whether a currency code was displayed, and the type of the verified membership. The ledger records initial and final checks separately and omits membership names, identifiers and private validity dates. Keep the database and exported calendar private.
- Continue binding the Docker dashboard to loopback. The authenticated browser is a separate local command on the ThinkPad. Validate the image on the ThinkPad and verify storage and access on Synology before considering unattended operation.

## Go/no-go checks

- **Before live dry run** — verify sign-in, the exact account and participant, an eligible active recreation pass, the intended occurrence, a complete registration history view, and an explicit zero final payable amount on the real checkout. Verify that the pass covers the date, activity and facility. The Maple Ridge exception accepts the literal `$0.00` when the code is absent and the verified checkout origin is in use. Check for payment inputs and financial commitments. Validate the actual controls with sanitized fixtures.
- **Before the first supervised click** — complete a live dry run for the chosen occurrence. Confirm the 50-hour window, the matching enabled rule, availability, a single participant, no existing registration, and the owner’s explicit approval while the review is visible.
- **Before any unattended mode** — verify the supervised success in the account history, complete the ThinkPad and Synology deployment checks, and obtain the owner’s separate approval. The current application has no unattended submission path.
