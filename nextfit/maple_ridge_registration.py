"""Read the observed participant step and bind it to the selected occurrence."""
from datetime import datetime
import re

from .booking_store import BookingError
from .calendar import BASE, TZ, WIDGET, clean
from .maple_ridge_landing import CLOCK_RANGE, matches_class_times
from .maple_ridge_review import require_visible
from .perfectmind_session import same_origin


def form_value(form, field):
    control = form.locator(f'input[type="hidden"][name="{field}"]')
    if control.count() != 1:
        raise BookingError("occurrence")
    return control.input_value()


def verify_course_header(root, target):
    when = datetime.fromisoformat(target.start).astimezone(TZ)
    end = datetime.fromisoformat(target.end).astimezone(TZ)
    body = require_visible(root, ".bm-course-primary-inner", "occurrence")
    name = require_visible(body, "h1.bm-course-primary-event-name", "occurrence")
    fields = [clean(label.inner_text()) for label in body.locator("section label").filter(visible=True).all()]
    times = [match for field in fields for match in CLOCK_RANGE.finditer(field)]
    if (clean(name.inner_text()) != target.name
            or sum(when.strftime("%d/%m/%Y") in field for field in fields) != 1
            or len(times) != 1 or not matches_class_times(times[0], when, end)):
        raise BookingError("occurrence")


def verify_participant_step(page, target, participant):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    target.check_url()
    form = require_visible(page, ".bm-course-form-page form", "occurrence")
    when = datetime.fromisoformat(target.start).astimezone(TZ)
    identifier = target.class_id.split(":")[1]
    if (form_value(form, "ParticipantsFamily.EventId").lower() != identifier
            or form_value(form, "EventInfo.OccurrenceDate") not in {when.strftime("%Y%m%d"), when.date().isoformat()}
            or form_value(form, "EventInfo.WidgetId").lower() != WIDGET):
        raise BookingError("occurrence")
    verify_course_header(form, target)

    selection = require_visible(form, "section.bm-select-participants", "participant")
    rows = selection.locator("tr.bm-selectable-row").filter(visible=True)
    checked = []
    for row in rows.all():
        field = require_visible(row, 'input[type="checkbox"]', "participant")
        label = require_visible(row, "label", "participant")
        if not field.get_attribute("id") or label.get_attribute("for") != field.get_attribute("id"):
            raise BookingError("participant")
        if field.is_checked():
            checked.append(clean(label.inner_text()))
    expected = clean(participant)
    if not expected or checked not in ([expected], [expected + " (You)"]):
        raise BookingError("participant")
    if page.get_by_role("button", name="Place My Order", exact=True).filter(visible=True).count():
        raise BookingError("checkout")
    advance = require_visible(form, ".next-btn-container a.bm-button[role=link]")
    if clean(advance.inner_text()) != "Next" or not advance.is_enabled():
        raise BookingError("checkout")
    return advance


def verify_membership_fee_step(page, target, membership, participant):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    if not membership.covers(target, participant):
        raise BookingError("membership")
    root = require_visible(page, ".bm-course-form-page")
    verify_course_header(root, target)
    person = require_visible(root, ".bm-extras-participant", "participant")
    label = clean(require_visible(person, ":scope > h4", "participant").inner_text())
    if label not in {clean(participant), clean(participant) + " (You)"}:
        raise BookingError("participant")
    selected = require_visible(person, '.fee-section input[type="radio"]:checked', "membership")
    selected_id = selected.get_attribute("id")
    labels = person.locator(".fee-section label").filter(visible=True).all()
    applied = [clean(label.inner_text()) for label in labels if label.get_attribute("for") == selected_id]
    if not selected_id or len(applied) != 1 or not re.fullmatch(r"\$0(?:\.00)? Membership Fee", applied[0], re.I):
        raise BookingError("membership")
    subtotal = require_visible(root, ".bm-extras-member-subtotal", "price")
    if clean(subtotal.inner_text()) != "$0.00":
        raise BookingError("price")
    if page.get_by_role("button", name="Place My Order", exact=True).filter(visible=True).count():
        raise BookingError("checkout")
    advance = root.get_by_role("link", name="Next", exact=True).filter(visible=True)
    if advance.count() != 1 or not advance.is_enabled():
        raise BookingError("checkout")
    return advance
