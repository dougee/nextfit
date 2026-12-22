"""Read-only inspection of the observed Maple Ridge checkout review."""
from dataclasses import dataclass
from datetime import datetime
import re
from urllib.parse import parse_qs, urlsplit

from .booking_store import BookingError
from .calendar import BASE, TZ, clean
from .checkout_amount import CheckoutAmount
from .maple_ridge_landing import CLOCK_RANGE, matches_class_times
from .perfectmind_session import CHECKOUT_ORIGIN, RECAPTCHA_ANCHOR, recaptcha_frame_path, same_origin


@dataclass(frozen=True)
class ReviewControls:
    amount: CheckoutAmount
    payment_clear: bool

    def report(self):
        print("Located one cart entry and one enabled Place My Order button.")
        if self.amount.displayed == "CAD $0.00":
            print("The checkout Total explicitly displays CAD $0.00.")
        elif self.amount.approved_zero:
            print("The Maple Ridge checkout Total displays exactly $0.00. Currency code not displayed.")
        else:
            print("The checkout Total did not match an approved zero amount.")
        if self.payment_clear:
            print("No payment method, payment information or financial commitment is required or selected.")
        else:
            print("The checkout payment requirements or selection could not be cleared.")


def require_visible(root, selector, code="checkout"):
    match = root.locator(selector).filter(visible=True)
    if match.count() != 1:
        raise BookingError(code)
    return match


def invisible_recaptcha_anchor(url):
    return (recaptcha_frame_path(url) == RECAPTCHA_ANCHOR
            and parse_qs(urlsplit(url).query, keep_blank_values=True).get("size") == ["invisible"])


def invisible_recaptcha_badge(iframe):
    if (not invisible_recaptcha_anchor(iframe.get_attribute("src"))
            or not iframe.evaluate("node => !!node.closest('.grecaptcha-badge') && !node.closest('.checkout-payment')")):
        return False
    frame = iframe.element_handle().content_frame()
    return frame is not None and invisible_recaptcha_anchor(frame.url)


def verify_checkout_challenge(frame):
    unavailable = frame.get_by_text(re.compile(r"Could not connect to the reCAPTCHA service", re.I))
    if unavailable.filter(visible=True).count():
        raise BookingError("recaptcha_unavailable")
    for iframe in frame.locator("iframe").filter(visible=True).all():
        title = clean(iframe.get_attribute("title") or "").casefold()
        if (recaptcha_frame_path(iframe.get_attribute("src")) or "recaptcha challenge" in title
                or title == "recaptcha") and not invisible_recaptcha_badge(iframe):
            raise BookingError("recaptcha_manual")


def verify_payment_on_zero_review(frame, payment, amount):
    if not amount.approved_zero:
        return False
    radios = payment.locator(".payment-radio input[type=radio]")
    visible_radios = radios.filter(visible=True)
    if payment.locator("input[type=radio]").count() != radios.count():
        return False
    if any(control.is_checked() for control in radios.all()):
        return False

    # The native radio can be enabled even while the portal renders the entire option
    # as unavailable for this order. Require that state or the explicit no-payment label.
    no_payment = payment.get_by_text(
        re.compile(r"^No payment (?:method )?(?:is )?required\.?$", re.I)
    ).filter(visible=True)
    all_known_options_unavailable = (
        0 < visible_radios.count()
        and all(control.is_disabled() or control.evaluate(
            "(node) => !!node.closest('.org-payment-type.payment-type-disabled')"
        ) for control in radios.all())
    )
    if no_payment.count() != 1 and not all_known_options_unavailable:
        return False

    requests_payment = payment.locator(
        'input:enabled[required], select:enabled[required], textarea:enabled[required], [aria-required="true"]'
    ).filter(visible=True)
    payment_fields = payment.locator(
        'input:not([type=radio],[type=hidden],[type=button],[type=submit]), select, textarea, [contenteditable=true]'
    ).filter(visible=True)
    selected_instruments = payment.locator(
        '[aria-checked="true"], [aria-selected="true"], input[type="checkbox"]:checked'
    )
    financial_terms = frame.get_by_text(re.compile(
        r"\b(?:deposit required|recurring (?:charge|payment)|automatic renewal|auto-renew|"
        r"payment (?:plan|installment)s?|amount due (?:later|at the facility|at check-in)|"
        r"preauthori[sz]ation|(?<!no )pay(?:ment)? (?:is )?required)\b", re.I,
    )).filter(visible=True)
    if any(evidence.count() for evidence in (
        requests_payment, payment_fields, selected_instruments, financial_terms,
        frame.locator('input:enabled[autocomplete^="cc-"]').filter(visible=True),
    )):
        return False
    return all(invisible_recaptcha_badge(iframe) for iframe in frame.locator("iframe").filter(visible=True).all())


def checkout_frame(page):
    if not same_origin(page.url, BASE):
        raise BookingError("origin")
    iframe = require_visible(page, "#content-wrapper iframe")
    frame = iframe.element_handle().content_frame()
    if frame is None or frame.parent_frame != page.main_frame or not same_origin(frame.url, CHECKOUT_ORIGIN):
        raise BookingError("origin")
    return frame


def verify_store_item(page, target, participant, public_course):
    """Match the public course and the date/time carried through the participant form."""
    target.check_url()
    frame = checkout_frame(page)
    cart = require_visible(frame, "div.checkout-shopping-cart", "cart")
    row = require_visible(cart, "table.items tbody tr", "cart")
    item = require_visible(row, "td .item-details", "cart")
    cell = item.locator("xpath=ancestor::td[1]")
    title = require_visible(cell, "span.item-name", "occurrence")
    details = [clean(line.inner_text()) for line in item.locator(":scope > div").filter(visible=True).all()]
    if len(details) != 3:
        raise BookingError("occurrence")
    if not clean(participant) or details[0] != clean(participant):
        raise BookingError("participant")
    course = clean(public_course).removeprefix("#")
    start = datetime.fromisoformat(target.start).astimezone(TZ)
    end = datetime.fromisoformat(target.end).astimezone(TZ)
    displayed_day, separator, displayed_times = details[2].partition(", ")
    clock = CLOCK_RANGE.fullmatch(displayed_times)
    if (clean(title.inner_text()) != target.name or re.fullmatch(r"[0-9]+", course) is None
            or details[1].removeprefix("#") != course or not separator
            or displayed_day != start.strftime("%d/%m/%Y") or clock is None or not matches_class_times(clock, start, end)):
        raise BookingError("occurrence")
    if not same_origin(frame.url, CHECKOUT_ORIGIN):
        raise BookingError("origin")


def inspect_review_controls(page):
    frame = checkout_frame(page)
    verify_checkout_challenge(frame)
    if frame.locator("#checkout-errors.checkout-errors").filter(visible=True).count():
        raise BookingError("checkout_error")

    cart = require_visible(frame, "div.checkout-shopping-cart")
    require_visible(cart, "table.items tbody tr td .item-details", "cart")
    require_visible(cart, "button.remove-cart-item", "cart")
    require_visible(cart, ".order-summary")

    total = require_visible(frame, ".totalfee-container", "price")
    if clean(require_visible(total, ".total-label", "price").inner_text()).casefold() != "total":
        raise BookingError("price")
    require_visible(frame, ".total-amount", "price")
    amount = require_visible(total, ".total-amount", "price").inner_text().strip(" \t\r\n")
    other_totals = frame.get_by_text(re.compile(
        r"^(?:total|grand total|order total|total due|amount due|amount payable|final total|balance due)(?:\s*:.*)?$",
        re.I,
    )).filter(visible=True)
    if other_totals.count() != 1:
        raise BookingError("price")

    payment = require_visible(frame, "div.checkout-payment", "payment")
    caption = require_visible(payment, "h2.guest-checkout-payment", "payment")
    if clean(caption.inner_text()).casefold() != "payment method":
        raise BookingError("payment")
    button = payment.get_by_role("button", name="Place My Order", exact=True).filter(visible=True)
    if button.count() != 1 or not button.is_enabled():
        raise BookingError("checkout")
    observed_amount = CheckoutAmount(amount, maple_ridge_review=True)
    payment_clear = verify_payment_on_zero_review(frame, payment, observed_amount)
    if not same_origin(frame.url, CHECKOUT_ORIGIN):
        raise BookingError("origin")
    return ReviewControls(observed_amount, payment_clear)
