"""Playwright adapter for an observed, explicitly bound PerfectMind workflow."""
from dataclasses import dataclass
from datetime import date
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from .booking import HistoryMatch, HistoryStatus, OrderConfirmation, Registration, Review
from .booking_store import BookingError
from .calendar import BASE, clean, fitness_facility
from .maple_ridge_review import inspect_review_controls, verify_checkout_challenge
from .membership import Membership, membership_type, select_membership
from .perfectmind_session import CHECKOUT_ORIGIN, PORTAL_ORIGINS, disallowed_navigation, portal_origin, same_origin


@dataclass(frozen=True)
class OccurrenceFields:
    identifier: str
    name: str
    start: str
    location: str | None


@dataclass(frozen=True)
class MembershipFields:
    inventory: str
    rows: str
    label: str
    participant: str
    status: str
    valid_from: str
    valid_through: str
    activities: str
    facilities: str


@dataclass(frozen=True)
class ConfirmationFields:
    root: str
    status: str
    success_label: str
    participant: str
    occurrence: OccurrenceFields
    order_reference: str
    in_checkout: bool = False


@dataclass(frozen=True)
class Workflow:
    """Selectors for visible UI only, with exact labels taken from observation."""

    history_url: str
    history_ready: str
    history_rows: str
    registered_label: str
    history_status: str
    history_reference: str
    history_participant: str
    history_occurrence: OccurrenceFields
    account: str
    login: str
    challenges: tuple[str, ...]
    landing: str
    landing_occurrence: OccurrenceFields
    availability: str
    available_label: str
    begin: str
    selection: str
    participant_select: str
    membership_select: str
    membership_fields: MembershipFields
    advance: str
    checkout: str
    checkout_items: str
    checkout_occurrence: OccurrenceFields
    checkout_availability: str
    checkout_participants: str
    checkout_membership: str
    membership_state: str
    active_label: str
    amount_due: str
    payment_state: str
    no_payment_label: str
    payment_controls: tuple[str, ...]
    submit: str
    checkout_origin: str = BASE
    checkout_frame: str | None = None
    selection_in_checkout: bool = False
    confirmation: ConfirmationFields | None = None


# Supply this binding only after the local walkthrough verifies each live control.
# Synthetic test bindings are passed directly to the adapter.
MAPLE_RIDGE_WORKFLOW: Workflow | None = None


class PlaywrightBooking:
    def __init__(self, page, workflow):
        self.page = page
        self.workflow = workflow
        self.membership = None
        self.verified_occurrence = None
        if workflow.checkout_origin not in PORTAL_ORIGINS:
            raise BookingError("origin")
        self.interrupted = False
        self.external_navigation = False
        page.context.on("request", self._navigation)
        self._watch(page)

    def _navigation(self, request):
        if disallowed_navigation(request):
            self.external_navigation = True

    def _watch(self, page):
        def dismiss(dialog):
            self.interrupted = True
            dialog.dismiss()

        def popup(opened):
            self.interrupted = True
            opened.close()

        page.on("dialog", dismiss)
        page.on("popup", popup)

    @staticmethod
    def _visible(root, selector):
        return root.locator(selector).filter(visible=True)

    def _guard(self, page, surface=None, origin=None):
        surface = page if surface is None else surface
        if (self.external_navigation or not portal_origin(page.url) or not portal_origin(surface.url)
                or (origin is not None and not same_origin(surface.url, origin))):
            raise BookingError("origin")
        documents = (page,) if surface is page else (page, surface)
        if self.interrupted or any(self._visible(doc, rule).count()
                                   for doc in documents for rule in self.workflow.challenges):
            raise BookingError("challenge")
        if any(self._visible(doc, self.workflow.login).count() for doc in documents):
            raise BookingError("auth")
        if same_origin(surface.url, CHECKOUT_ORIGIN):
            verify_checkout_challenge(surface)

    def _read(self, root, selector, code="checkout"):
        field = self._visible(root, selector)
        if field.count() != 1:
            raise BookingError(code)
        value = clean(field.inner_text())
        if not value:
            raise BookingError(code)
        return value

    def _occurrence(self, root, fields, target, *, linked_checkout=False):
        if target is None:
            raise BookingError("occurrence")
        identifier = self._read(root, fields.identifier, "occurrence")
        name = self._read(root, fields.name, "occurrence")
        start = self._read(root, fields.start, "occurrence")
        if fields.location is not None:
            location = self._read(root, fields.location, "occurrence")
            if not target.room_required:
                location = fitness_facility(location) or location
        else:
            observed = self.verified_occurrence
            # The embedded item has its own canonical occurrence key. A matching
            # name and time alone cannot carry the landing page's room forward.
            if not linked_checkout or observed is None or (identifier, name, start) != (
                observed.class_id, observed.name, observed.start,
            ):
                raise BookingError("occurrence")
            location = observed.verified_location
        return Registration(identifier, name, start, location)

    def _memberships(self, selection):
        w = self.workflow
        fields = w.membership_fields
        inventory = self._visible(selection, fields.inventory)
        if inventory.count() != 1:
            raise BookingError("membership")
        for row in self._visible(inventory, fields.rows).all():
            label = self._read(row, fields.label, "membership")
            if not membership_type(label) or self._read(row, fields.status, "membership") != w.active_label:
                continue
            try:
                valid_from = date.fromisoformat(self._read(row, fields.valid_from, "membership"))
                valid_through = date.fromisoformat(self._read(row, fields.valid_through, "membership"))
            except ValueError:
                continue
            yield Membership(
                label, self._read(row, fields.participant, "membership"), True, valid_from, valid_through,
                tuple(clean(item.inner_text()) for item in self._visible(row, fields.activities).all()),
                tuple(clean(item.inner_text()) for item in self._visible(row, fields.facilities).all()),
            )

    def _screen(self, page, selector, surface=None, origin=None):
        surface = page if surface is None else surface
        self._guard(page, surface, origin)
        screen = self._visible(surface, selector)
        try:
            screen.wait_for(state="visible")
        except PlaywrightTimeout:
            self._guard(page, surface, origin)
            raise BookingError("checkout") from None
        self._guard(page, surface, origin)
        if screen.count() != 1:
            raise BookingError("checkout")
        return screen

    def _button(self, page, root, selector, surface=None, origin=None):
        self._guard(page, surface, origin)
        button = self._visible(root, selector)
        if button.count() != 1 or not button.is_enabled():
            raise BookingError("checkout")
        return button

    def _choose(self, page, root, selector, label, code, surface, origin):
        self._guard(page, surface, origin)
        control = self._visible(root, selector)
        if control.count() != 1 or not control.is_enabled():
            raise BookingError(code)
        options = [option for option in control.locator("option").all()
                   if clean(option.inner_text()) == label and option.is_enabled()]
        if len(options) != 1:
            raise BookingError(code)
        value = options[0].get_attribute("value")
        if not value or control.select_option(label=label) != [value]:
            raise BookingError(code)

    def _visit(self, page, url):
        if not same_origin(url):
            raise BookingError("origin")
        response = page.goto(url, wait_until="domcontentloaded")
        self._guard(page, origin=BASE)
        if response is None or response.status >= 400:
            raise BookingError("checkout")

    def _checkout_surface(self):
        w = self.workflow
        page = self.page
        if w.checkout_frame is None:
            self._guard(page, origin=w.checkout_origin)
            return page
        self._guard(page, origin=BASE)
        iframe = self._screen(page, w.checkout_frame, origin=BASE)
        frame = iframe.element_handle().content_frame()
        if frame is None or frame.parent_frame != page.main_frame:
            raise BookingError("checkout")
        try:
            frame.wait_for_url(lambda url: same_origin(url, w.checkout_origin), wait_until="domcontentloaded")
        except PlaywrightTimeout:
            self._guard(page)
            raise BookingError("checkout") from None
        self._guard(page, frame, w.checkout_origin)
        return frame

    def history(self, target, account):
        w = self.workflow
        page = self.page.context.new_page()
        self._watch(page)
        try:
            self._visit(page, w.history_url)
            screen = self._screen(page, w.history_ready, origin=BASE)
            if self._read(page, w.account, "auth") != account.account:
                raise BookingError("auth")
            matches = []
            expected = Registration.for_occurrence(target)
            for row in self._visible(screen, w.history_rows).all():
                registration = self._occurrence(row, w.history_occurrence, target)
                if registration.class_id == target.class_id and registration != expected:
                    raise BookingError("occurrence")
                if registration == expected:
                    if self._read(row, w.history_participant, "participant") != account.participant:
                        raise BookingError("participant")
                    displayed_status = self._read(row, w.history_status)
                    status = HistoryStatus.REGISTERED if displayed_status == w.registered_label else {
                        "cancelled": HistoryStatus.CANCELLED,
                        "canceled": HistoryStatus.CANCELLED,
                        "waitlisted": HistoryStatus.WAITLISTED,
                        "pending": HistoryStatus.PENDING,
                    }.get(displayed_status.casefold(), HistoryStatus.UNKNOWN)
                    reference = self._visible(row, w.history_reference)
                    if reference.count() > 1:
                        raise BookingError("checkout")
                    matches.append(HistoryMatch(status, clean(reference.inner_text()) if reference.count() else None))
            self._guard(page, origin=BASE)
            if len(matches) > 1:
                raise BookingError("checkout")
            return matches[0] if matches else HistoryMatch(HistoryStatus.ABSENT)
        finally:
            page.close()

    def prepare(self, target, account):
        w = self.workflow
        page = self.page
        self.membership = None
        self.verified_occurrence = None
        self._visit(page, target.url)
        landing = self._screen(page, w.landing, origin=BASE)
        if self._read(page, w.account, "auth") != account.account:
            raise BookingError("auth")
        if self._occurrence(landing, w.landing_occurrence, target) != Registration.for_occurrence(target):
            raise BookingError("occurrence")
        self.verified_occurrence = target
        if self._read(landing, w.availability, "availability") != w.available_label:
            raise BookingError("availability")
        self._button(page, landing, w.begin, origin=BASE).click()
        surface = self._checkout_surface() if w.selection_in_checkout else page
        origin = w.checkout_origin if w.selection_in_checkout else BASE
        selection = self._screen(page, w.selection, surface, origin)
        self._choose(page, selection, w.participant_select, account.participant, "participant", surface, origin)
        self.membership = select_membership(
            self._memberships(selection), target, account.participant, account.membership,
        )
        self._choose(page, selection, w.membership_select, self.membership.label, "membership", surface, origin)
        # A collapsed single-step checkout must have its own reviewed binding.
        if self._visible(surface, w.checkout).count() or self._visible(surface, w.submit).count():
            raise BookingError("checkout")
        self._button(page, selection, w.advance, surface, origin).click()

    def review(self):
        w = self.workflow
        page = self.page
        surface = self._checkout_surface()
        screen = self._screen(page, w.checkout, surface, w.checkout_origin)
        self._button(page, screen, w.submit, surface, w.checkout_origin)
        documents = (page,) if surface is page else (page, surface)
        maple_ridge = inspect_review_controls(page) if w is MAPLE_RIDGE_WORKFLOW else None
        review = Review(
            account=self._read(surface, w.account, "auth"),
            participants=tuple(clean(p.inner_text()) for p in self._visible(screen, w.checkout_participants).all()),
            membership=self._read(screen, w.checkout_membership, "membership"),
            membership_valid=self._read(screen, w.membership_state, "membership") == w.active_label,
            items=tuple(self._occurrence(item, w.checkout_occurrence, self.verified_occurrence, linked_checkout=True)
                        for item in self._visible(screen, w.checkout_items).all()),
            amount_due=maple_ridge.amount if maple_ridge else self._read(screen, w.amount_due, "price"),
            payment_required=self._read(screen, w.payment_state, "payment") != w.no_payment_label
            or (maple_ridge is not None and not maple_ridge.payment_clear)
            or any(self._visible(doc, rule).count() for doc in documents for rule in w.payment_controls),
            available=self._read(screen, w.checkout_availability, "availability") == w.available_label,
            membership_evidence=self.membership,
        )
        self._guard(page, surface, w.checkout_origin)
        return review

    def final_control(self):
        review = self.review()
        w = self.workflow
        surface = self._checkout_surface()
        screen = self._screen(self.page, w.checkout, surface, w.checkout_origin)
        return review, self._button(self.page, screen, w.submit, surface, w.checkout_origin).click

    def order_confirmation(self, target, account):
        fields = self.workflow.confirmation
        if fields is None:
            return None
        page = self.page
        surface = self._checkout_surface() if fields.in_checkout else page
        origin = self.workflow.checkout_origin if fields.in_checkout else BASE
        root = self._screen(page, fields.root, surface, origin)
        if self._read(root, fields.status) != fields.success_label:
            raise BookingError("checkout")
        if self._read(root, fields.participant, "participant") != account.participant:
            raise BookingError("participant")
        if self._occurrence(root, fields.occurrence, target) != Registration.for_occurrence(target):
            raise BookingError("occurrence")
        reference = self._visible(root, fields.order_reference)
        if reference.count() > 1:
            raise BookingError("checkout")
        self._guard(page, surface, origin)
        return OrderConfirmation(clean(reference.inner_text()) if reference.count() else None)
