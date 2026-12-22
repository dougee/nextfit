"""Read the observed Maple Ridge profile and Schedules view without booking."""
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
import re

from .booking_store import BookingError
from .calendar import BASE, TZ, clean
from .maple_ridge_review import require_visible
from .membership import membership_type
from .perfectmind_session import same_origin


PAGER = re.compile(r"1\s*-\s*([0-9]+)\s+of\s+([0-9]+)\s+items?", re.I)
UNCERTAIN_STATUS = re.compile(r"\b(?:waitlisted|wait\s*list|pending|cancelled|canceled)\b", re.I)


@dataclass(frozen=True, repr=False)
class ProfileMembership:
    label: str
    kind: str
    active: bool
    ends: date | None


@dataclass(frozen=True, repr=False)
class ScheduledActivity:
    title: str
    day: date
    start: time
    end: time

    @classmethod
    def for_occurrence(cls, target):
        start = datetime.fromisoformat(target.start).astimezone(TZ)
        end = datetime.fromisoformat(target.end).astimezone(TZ)
        return cls(clean(target.name).casefold(), start.date(), start.time(), end.time())

    def same_slot(self, other):
        return (self.title, self.day, self.start) == (other.title, other.day, other.start)


def has_new_scheduled_activity(before, after, target):
    """Compare complete snapshots for one participant. The delta alone never proves success."""
    expected = ScheduledActivity.for_occurrence(target)
    if any(item.same_slot(expected) for item in before):
        return False
    if [item for item in after if item.same_slot(expected)] != [expected]:
        return False
    return Counter(after) == Counter(before) + Counter({expected: 1})


@dataclass(frozen=True)
class AccountControls:
    active_membership_types: tuple[str, ...]
    occurrence_in_schedule: bool

    def report(self):
        if self.active_membership_types:
            kinds = ", ".join(self.active_membership_types)
            print(f"Active term pass types with an end date covering the occurrence: {kinds}.")
            print("Activity and facility coverage require separate verification.")
        else:
            print("No active monthly or annual pass with an end date covering the occurrence was verified.")
        if self.occurrence_in_schedule:
            print("The schedule contains a matching class name, date and time. Verify the registration details before proceeding.")
        else:
            print("No matching class name, date and time appeared in the complete Current & Future Activities list.")


def portal_date(value):
    for template in ("%B %d,%Y", "%b %d,%Y"):
        try:
            return datetime.strptime(re.sub(r",\s*", ",", clean(value)), template).date()
        except ValueError:
            continue
    raise ValueError("Unsupported portal date")


def read_profile_memberships(page):
    for card in page.locator(".membership-item").filter(visible=True).all():
        title = card.locator("h1").filter(visible=True)
        if title.count() != 1:
            continue
        label = clean(title.inner_text())
        kind = membership_type(label)
        if kind is None:
            continue
        classes = (card.get_attribute("class") or "").split()
        # See the City's Recreation Account Guide for the green and grey state markers.
        active = "green" in classes and "grey" not in classes
        status = card.locator(".membership-status").filter(visible=True)
        ends = None
        if status.count() == 1 and re.match(r"^Ends\b", clean(status.inner_text()), re.I):
            date_label = status.locator("strong").filter(visible=True)
            if date_label.count() == 1:
                try:
                    ends = portal_date(date_label.inner_text())
                except ValueError:
                    pass
        yield ProfileMembership(label, kind, active, ends)


def profile_account(page, expected_account=None):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    require_visible(page, "h1.my-info-header", "auth")
    account_name = require_visible(page, ".client-and-family-name > .client-name", "auth")
    displayed_account = clean(account_name.inner_text())
    if not displayed_account or (expected_account is not None and displayed_account != expected_account):
        raise BookingError("auth")
    return displayed_account


def read_current_activities(page, *, expected_account=None):
    profile_account(page, expected_account)
    schedules = require_visible(page, "#schedule-view-area")
    if not schedules.locator(".subsection-content").filter(visible=True).count():
        require_visible(schedules, "h2.schedule-header").click()
    schedules.locator(".k-tabstrip-content.k-active").filter(visible=True).wait_for()
    active_panel = require_visible(schedules, ".k-tabstrip-content.k-active")
    if active_panel.locator("div.list[role=button]").filter(visible=True).count():
        require_visible(active_panel, "div.list[role=button]").click()
    active_panel.locator("div.calendar[role=button]").filter(visible=True).wait_for()
    require_visible(active_panel, "div.calendar[role=button]")
    filters = require_visible(active_panel, ".filter-area")
    for selector, expected in (
        (".activity-type-wrapper .k-input", "Activities"),
        (".show-event-wrapper .k-input", "Current & Future"),
    ):
        if clean(require_visible(filters, selector).inner_text()) != expected:
            raise BookingError("checkout")
    grid = require_visible(active_panel, ".k-grid")
    active_panel.locator(".k-loading-mask").filter(visible=True).wait_for(state="hidden")
    grid.locator(".k-pager-info").filter(visible=True).wait_for()
    if grid.get_attribute("aria-busy") == "true" or active_panel.locator(".k-loading-mask").filter(visible=True).count():
        raise BookingError("checkout")
    fields = grid.locator("thead th").all()
    if [clean(cell.inner_text()) for cell in fields] != ["Name", "Days", "Time", "Staff", "Action", ""]:
        raise BookingError("checkout")
    pager = require_visible(grid, ".k-pager-info")
    count = PAGER.fullmatch(clean(pager.inner_text()))
    rows = grid.locator("tbody tr.k-master-row").filter(visible=True).all()
    if count is None or int(count[1]) != len(rows) or int(count[2]) != len(rows):
        raise BookingError("checkout")

    activities = []
    for row in rows:
        cells = row.locator("td").all()
        if len(cells) != 6:
            raise BookingError("checkout")
        title, day, span = (clean(cell.inner_text()) for cell in cells[:3])
        if any(UNCERTAIN_STATUS.search(cell.inner_text()) for cell in cells[4:]):
            raise BookingError("history_pending")
        try:
            begins, ends = (datetime.strptime(value.upper(), "%I:%M %p").time() for value in span.split(" - "))
            activity = ScheduledActivity(title.casefold(), portal_date(day), begins, ends)
            if not title or begins >= ends:
                raise ValueError("Invalid schedule row")
        except ValueError:
            raise BookingError("checkout") from None
        activities.append(activity)
    profile_account(page, expected_account)
    return tuple(activities)


def inspect_account_controls(page, target, *, expected_account=None):
    activities = read_current_activities(page, expected_account=expected_account)
    expected = ScheduledActivity.for_occurrence(target)
    active_kinds = tuple(sorted({
        membership.kind for membership in read_profile_memberships(page)
        if membership.active and membership.ends is not None and membership.ends > expected.day
    }))
    # A row sharing the start is enough to raise a possible pre-existing registration.
    match = any(row.same_slot(expected) for row in activities)
    return AccountControls(active_kinds, match)
