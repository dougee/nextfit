"""Read the successful city-portal confirmation from the supervised walkthrough."""
from datetime import datetime
import re

from .booking import OrderConfirmation
from .booking_store import BookingError
from .calendar import BASE, TZ, clean
from .maple_ridge_landing import CLOCK_RANGE, matches_class_times
from .maple_ridge_review import require_visible
from .perfectmind_session import same_origin


def verify_confirmation(page, target, participant):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    heading = require_visible(page, ".bm-course-primary-inner > h1")
    if clean(heading.inner_text()) != "Thank you!":
        raise BookingError("checkout")
    print_button = page.locator("a.bm-pm-print-button").filter(
        has_text=re.compile(r"^\s*Print Registration Confirmation\s*$"), visible=True,
    )
    if print_button.count() != 1:
        raise BookingError("checkout")
    require_visible(page, ".bm-event-info .bm-cart-item")
    item = require_visible(page, ".bm-event-info .bm-cart-item > .bm-cart-item-details", "cart")
    if clean(require_visible(item, ":scope > h2").inner_text()) != target.name:
        raise BookingError("occurrence")
    date_label, separator, time_span = clean(require_visible(item, ".bm-event-datetime").inner_text()).partition(" from ")
    start = datetime.fromisoformat(target.start).astimezone(TZ)
    end = datetime.fromisoformat(target.end).astimezone(TZ)
    times = CLOCK_RANGE.fullmatch(time_span)
    if not separator or date_label != start.strftime("%d/%m/%Y") or times is None or not matches_class_times(times, start, end):
        raise BookingError("occurrence")
    attendees = require_visible(item, "ul.bm-event-participants li", "participant")
    if clean(attendees.inner_text()) != participant:
        raise BookingError("participant")
    # The observed page has print controls and no labelled order reference.
    return OrderConfirmation()
