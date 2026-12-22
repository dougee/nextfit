"""Exact final amount checking and bounded audit text."""
from dataclasses import dataclass
import re


MONETARY_DISPLAY = re.compile(r"(?:[A-Z]{3} )?-?\$-?[0-9]{1,8}\.[0-9]{2}")


@dataclass(frozen=True)
class CheckoutAmount:
    displayed: str
    maple_ridge_review: bool = False

    @property
    def approved_zero(self):
        return self.displayed == "CAD $0.00" or (
            self.maple_ridge_review and self.displayed == "$0.00"
        )

    def audit_fields(self):
        # Retain the exact monetary text only when it is safe to identify as a single amount.
        if isinstance(self.displayed, str) and MONETARY_DISPLAY.fullmatch(self.displayed):
            return self.displayed, bool(re.match(r"[A-Z]{3} ", self.displayed))
        return None, None
