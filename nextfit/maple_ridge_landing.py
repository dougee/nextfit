"""Validate the public occurrence landing page before entering checkout."""
from dataclasses import replace
from datetime import datetime
import re

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from .booking_store import BookingError
from .calendar import TZ, clean


CLOCK_RANGE = re.compile(r"(\d{1,2}:\d{2} [ap]m) - (\d{1,2}:\d{2} [ap]m)", re.I)


def matches_class_times(match, start, end):
    try:
        observed = tuple(datetime.strptime(value.upper(), "%I:%M %p").time() for value in match.groups())
        return observed == (start.time(), end.time())
    except ValueError:
        return False


def verify_landing(page, target, *, require_room=None):
    if require_room is None:
        require_room = target.room_required
    replace(target, url=page.url).check_url()
    details = page.locator(".bm-course-primary-inner").filter(visible=True)
    facility = page.locator(".bm-location-map").filter(visible=True)
    try:
        details.wait_for()
        facility.wait_for()
    except PlaywrightTimeout:
        raise BookingError("occurrence") from None
    title = details.locator("h1.bm-course-primary-event-name").filter(visible=True)
    if details.count() != 1 or title.count() != 1 or clean(title.inner_text()) != target.name:
        raise BookingError("occurrence")

    start = datetime.fromisoformat(target.start).astimezone(TZ)
    end = datetime.fromisoformat(target.end).astimezone(TZ)
    lines = [clean(line) for line in details.inner_text().splitlines()]
    dates = [line for line in lines if re.fullmatch(r"\d{2}/\d{2}/\d{4}", line)]
    times = [match for line in lines if (match := CLOCK_RANGE.fullmatch(line))]
    if dates != [start.strftime("%d/%m/%Y")] or len(times) != 1 or not matches_class_times(times[0], start, end):
        raise BookingError("occurrence")

    location_parts = target.location.split(" - ")
    expected_facility = location_parts[0]
    facility_lines = facility.inner_text().splitlines() if facility.count() == 1 else []
    if not facility_lines or clean(facility_lines[0]) not in {expected_facility, target.location}:
        raise BookingError("occurrence")
    room_parts = location_parts[1:-1] if len(location_parts) > 2 and location_parts[-1] == expected_facility else location_parts[1:]
    expected_room = " - ".join(room_parts)
    primary_location = {clean(line) for line in lines + facility_lines}
    labelled_rooms = {line[5:].strip() for line in primary_location if line.startswith("Room:")}
    room_matches = labelled_rooms == {expected_room} if labelled_rooms else not primary_location.isdisjoint({
        expected_room, target.location, expected_facility + " - " + expected_room,
    })
    if require_room and (not expected_room or not room_matches):
        # The Similar Events table may list the same room for unrelated occurrences.
        raise BookingError("room")

    available = any(re.fullmatch(r"[1-9]\d* spots? left", line, re.I) for line in lines)
    register = details.locator(".bm-booking-info a#bookButton.bm-book-button").filter(visible=True)
    if (not available or register.count() != 1 or clean(register.inner_text()) != "REGISTER"
            or not register.is_enabled()):
        raise BookingError("availability")
    return register
