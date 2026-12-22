# Phase 3 controlled booking trial

Phase 3 starts at the validated `v0.2.0` tag. The controlled trial uses the same Firefox checkout, participant, membership, payment and order-confirmation checks as the supervised booking. The dashboard continues to provide reminders and simulations outside this trial.

## Draft selected for the ThinkPad

**Low Impact (#100662), Tuesdays at 10:30–11:30 a.m., Maple Ridge Leisure Centre.** The owner separately selected facility scope after the public landing page confirmed the facility but omitted the room. The draft in the local SQLite database uses rule **5**, which is disabled. For the Tuesday, December 29, 2026 occurrence, the previewed opening is **Sunday, December 27 at 8:30 a.m. Vancouver time**, or **15:30 UTC**. Refresh the public calendar before arming and verify the preview again. [City fitness schedules](https://www.mapleridge.ca/art-parks-rec/programs-registration/drop-schedules-activities)

## Approval and setup

1. Leave the draft disabled until the owner approves the controlled trial for the selected rule. The release default leaves `NEXTFIT_TRIAL_APPROVED_RULE_ID` unset. There is no setting for multiple trial rules or ongoing unattended booking.
2. On the ThinkPad, use `python -m nextfit.booking_cli configure-account` to enter the same account and participant as the verified supervised booking. Use `python -m nextfit.booking_cli --browser firefox login` and type `SAVE` after signing in. Keep both private files under the local NextFit state directory. The live trial needs the same binding key and a saved Firefox session. End other NextFit browser sessions before the opening.
3. After approval, launch the local app with `NEXTFIT_TRIAL_APPROVED_RULE_ID` set to the selected rule's numeric ID. For this database the value is `5`. The app exposes the approval separately from the dashboard controls. Removing the setting and restarting removes authority to start or submit the trial.
4. Refresh the public calendar, enable the selected rule under **Recurring classes**, and resume the main scheduler. In **Overview → Booking trial**, verify the selected rule, opening, local time and recent scheduler check. Choose **Enable trial** to pin that one occurrence. The application requires the local supervised-confirmed ledger evidence before arming and validates the bound account again at execution.
5. Keep the ThinkPad awake, connected and running the app under its normal desktop session. The scheduler wakes at the UTC opening, exactly 50 elapsed hours before the class, and begins the checks at or after that instant. It reads the public calendar once before authenticated checkout. The final order follows the live checks. A worker that misses the opening by more than two minutes records the occurrence as missed and keeps the trial disabled.

**Pause trial** retains the scheduled occurrence and stops an unsubmitted order. **Disable trial** removes a future plan before its opening or stops an unsubmitted running order. A pause or disable takes effect at the ledger authorization boundary. An order already marked as submitting can finish. A trial uses one claim. Success, failure, expiry and a missed opening all end that trial. The app never advances it to another week automatically.

## Notifications and manual verification

The **Booking trial** panel shows the selected occurrence, planned opening, worker heartbeat and last outcome. The Activity log records status even with desktop alerts disabled. Choose which desktop notices to receive for success, failure, expired or missing authentication, and manual verification. Desktop delivery uses `notify-send` on the local desktop session.

If the portal presents reCAPTCHA, NextFit leaves Firefox available and pauses the workflow. Complete the challenge in Firefox and choose **Continue verification** on the dashboard within two minutes. This resumes inspection of the original attempt. A challenge after the final click can only resume confirmation checks. A reCAPTCHA service error, interrupted verification, or expired authentication stops the trial. The application leaves renewal and any new booking to the account owner.

## Recovery and GO/NO-GO

The trial claim and booking ledger survive application restarts. A restart before the opening can continue the same scheduled plan within the start window. A restart after claiming it never starts another booking. The scheduler recovers expired claims into their persisted terminal or uncertain status. If submission may have happened, NextFit first tries read-only reconciliation in the open session. After a restart, use `python -m nextfit.booking_cli reconcile ATTEMPT_ID --manual-login` if a saved session is unavailable. The statusless schedule alone cannot prove an order without saved confirmation evidence. Uncertainty blocks further submission.

- **GO for offline preparation** after the scheduler, restart and safeguards suite and the dashboard smoke test pass.
- **NO-GO for live trial execution** until the owner separately approves the selected rule, the private account and Firefox state are configured, the ThinkPad is ready at the opening and the fresh calendar still identifies the selected occurrence. The prepared local draft has no approval setting, private account configuration or saved Firefox session.
- **NO-GO for general unattended operation**. The implementation permits a single controlled attempt. Docker and Synology live booking are outside this trial.
