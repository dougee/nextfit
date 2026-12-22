"""Evaluate verified participant memberships for an exact occurrence."""
from dataclasses import dataclass
from datetime import date, datetime
import re

from .booking_store import BookingError
from .calendar import TZ, clean


MONTHLY = re.compile(r"\b(?:monthly|1[- ]month|one[- ]month|30[- ]day)\b", re.I)
ANNUAL = re.compile(r"\b(?:annual|yearly|1[- ]year|one[- ]year|12[- ]month)\b", re.I)


def membership_type(label):
    monthly, annual = MONTHLY.search(label), ANNUAL.search(label)
    if bool(monthly) == bool(annual):
        return None
    return "monthly" if monthly else "annual"


def class_facility(target):
    return target.location.split(" - ", 1)[0]


@dataclass(frozen=True, repr=False)
class Membership:
    label: str
    participant: str
    active: bool
    valid_from: date
    valid_through: date
    activities: tuple[str, ...]
    facilities: tuple[str, ...]

    @property
    def kind(self):
        return membership_type(self.label)

    def covers(self, target, participant):
        class_day = datetime.fromisoformat(target.start).astimezone(TZ).date()
        return (
            self.active is True
            and bool(self.kind)
            and clean(self.participant) == clean(participant)
            and type(self.valid_from) is date
            and type(self.valid_through) is date
            and self.valid_from <= class_day <= self.valid_through
            and clean(target.name).casefold() in {clean(value).casefold() for value in self.activities}
            and clean(class_facility(target)).casefold() in {clean(value).casefold() for value in self.facilities}
        )


def select_membership(memberships, target, participant, preferred=None):
    eligible = [membership for membership in memberships if membership.covers(target, participant)]
    if preferred:
        matches = [membership for membership in eligible if clean(membership.label) == clean(preferred)]
        if len(matches) == 1:
            return matches[0]
    if len(eligible) == 1:
        return eligible[0]
    raise BookingError("membership")
