"""Read-only adapter for the public Maple Ridge calendar. Never visits checkout."""
from datetime import datetime, timezone, timedelta
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse, parse_qs
from zoneinfo import ZoneInfo
from importlib.resources import files
import re

with files("tzdata.zoneinfo.America").joinpath("Vancouver").open("rb") as tz_file:
    TZ = ZoneInfo.from_file(tz_file, key="America/Vancouver")
UTC = timezone.utc
BASE = "https://cityofmapleridge.perfectmind.com"
CALENDAR = BASE + "/23724/Reports/BookMe4BookingPages/Classes?calendarId=108b2c72-baca-46b1-8825-6650e09af976&widgetId=47fd20cf-24b1-4cbe-89a0-d25473cacb49&embed=False"
LANDING_PATH = "/23724/Reports/BookMe4LandingPages/Class"
WIDGET = "47fd20cf-24b1-4cbe-89a0-d25473cacb49"
FITNESS_FACILITIES = frozenset({"maple ridge leisure centre", "albion community centre"})

def clean(value):
    return " ".join(value.split())


def fitness_facility(location):
    """Return an explicitly named Maple Ridge fitness facility, if present."""
    first = clean(location).split(" - ", 1)[0]
    return first if first.casefold() in FITNESS_FACILITIES else None

def stamp(value):
    return value.astimezone(UTC).isoformat(timespec="seconds")

def localize(naive):
    """Reject nonexistent or ambiguous wall times instead of guessing."""
    candidates = {stamp(naive.replace(tzinfo=TZ, fold=f)) for f in (0, 1)
                  if naive.replace(tzinfo=TZ, fold=f).astimezone(UTC).astimezone(TZ).replace(tzinfo=None) == naive}
    if len(candidates) != 1:
        raise ValueError("Ambiguous or nonexistent Vancouver time")
    return datetime.fromisoformat(candidates.pop())

def opening(start):
    return start.astimezone(UTC) - timedelta(hours=50)

class RowError(ValueError):
    """Fixed diagnostic text; no raw remote markup, URL or account data."""

class DiscoveryError(ValueError):
    """Safe, locally generated public discovery diagnostic."""

@dataclass
class DiscoveryResult:
    items: list
    rows_read: int
    skipped: dict

    @property
    def warning(self):
        if not self.skipped:
            return ""
        count = sum(self.skipped.values())
        reasons = "; ".join(f"{reason}: {n}" for reason, n in sorted(self.skipped.items()))
        return f"Skipped {count} of {self.rows_read} cards ({reasons})."

def parse_row(row):
    fields = ("day", "name", "course", "time", "location", "fee", "spots", "action", "onclick")
    if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in fields):
        raise RowError("Missing class fields")
    # Verify the exact public landing URL, never execute inline JavaScript.
    m = re.fullmatch(r"onBookButtonClick\('([^']+)'\)\s*;?", row["onclick"])
    if not m:
        raise RowError("Unrecognized class link")
    try:
        url = urljoin(BASE, m.group(1))
        p = urlparse(url)
        q = parse_qs(p.query)
    except ValueError:
        raise RowError("Invalid class URL") from None
    if p.scheme != "https" or p.netloc != urlparse(BASE).netloc or p.path != LANDING_PATH or p.fragment or q.get("widgetId") != [WIDGET]:
        raise RowError("Unexpected class URL")
    ids, dates = q.get("classId", []), q.get("occurrenceDate", [])
    if len(ids)!=1 or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",ids[0]) or len(dates)!=1 or not re.fullmatch(r"\d{8}",dates[0]):
        raise RowError("Invalid occurrence identifiers")
    try:
        day = datetime.strptime(dates[0], "%Y%m%d").date()
        marker = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", clean(row["day"]))
        visible_day = datetime.strptime(marker, "%a, %b %d, %Y").date()
    except ValueError:
        raise RowError("Unrecognized class date") from None
    if visible_day != day:
        raise RowError("Occurrence date and visible day disagree")
    try:
        start_s, end_s = clean(row["time"]).split(" - ")
        start_wall = datetime.combine(day, datetime.strptime(start_s.upper(), "%I:%M %p").time())
        end_wall = datetime.combine(day, datetime.strptime(end_s.upper(), "%I:%M %p").time())
    except ValueError:
        raise RowError("Unrecognized class time") from None
    if end_wall <= start_wall:
        raise RowError("Unexpected overnight or zero duration")
    try:
        start, end = localize(start_wall), localize(end_wall)
    except ValueError:
        raise RowError("Ambiguous or nonexistent Vancouver time") from None
    name, loc = clean(row["name"]), clean(row["location"])
    action = clean(row["action"])
    if not name or not loc:
        raise RowError("Missing name or location")
    # Closed was observed on the public portal on Dec 20, 2026.
    if action not in {"Register", "Waitlist", "More Info", "Closed"}:
        raise RowError("Unrecognized registration state")
    return dict(id=f"pm:{ids[0].lower()}:{dates[0]}", name=name, location=loc,
                start=stamp(start), end=stamp(end), opens=stamp(opening(start)),
                source="perfectmind", url=url, course=clean(row["course"]),
                availability=clean(row["spots"]) or action, public_fee=clean(row["fee"]),
                action=action, demo_cents=None, demo_member=None)

def parse_rows(rows):
    """Import recognized public cards; quarantine malformed and conflicting cards.

    Identical duplicates collapse harmlessly. A conflicting occurrence ID is not
    trusted at all. An entirely invalid snapshot is never applied to the DB.
    """
    parsed, conflicts = {}, set()
    accepted_counts, skipped = Counter(), Counter()
    for raw in rows:
        try:
            item = parse_row(raw)
        except RowError as err:
            skipped[str(err)] += 1
            continue
        key = item["id"]
        if key in conflicts:
            skipped["Conflicting occurrence ID"] += 1
        elif key in parsed and parsed[key] != item:
            del parsed[key]
            conflicts.add(key)
            skipped["Conflicting occurrence ID"] += accepted_counts.pop(key) + 1
        else:
            parsed[key] = item
            accepted_counts[key] += 1
    result = DiscoveryResult(list(parsed.values()), len(rows), dict(skipped))
    if not result.items:
        raise DiscoveryError("No valid public classes. " + (result.warning or "No recognizable class cards."))
    return result

# Selectors observed in the public calendar on 2026-12-20. No account interaction.
EXTRACT = """() => {
 let day = ''; const rows = [];
 for (const tr of document.querySelectorAll('#classes tr')) {
   if (tr.matches('.bm-marker-row')) { day=tr.querySelector('h2')?.innerText || ''; continue; }
   if (!tr.matches('.bm-class-row')) continue;
   const t = sel => tr.querySelector(sel)?.innerText?.trim() || '';
   const detail = alt => tr.querySelector('img[alt="'+alt+'"]')?.parentElement?.querySelector('span')?.innerText?.trim() || '';
   const button = tr.querySelector('input.bm-class-details');
   rows.push({day,name:t('h3.bm-class-title'),course:t('.bm-class-header-wrapper > span.bm-event-description'),
     time:detail('Time icon'),location:detail('Location icon'),fee:detail('Dollar sign'),
     spots:t('.bm-spots-left-label'),action:button?.value||'',onclick:button?.getAttribute('onclick')||''});
 }
 return rows;
}"""

def discover(max_pages=4):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(timezone_id="America/Vancouver", locale="en-CA")
            response = page.goto(CALENDAR, wait_until="domcontentloaded", timeout=30000)
            if response is None or response.status >= 400 or urlparse(page.url).netloc != urlparse(BASE).netloc:
                raise DiscoveryError("Public calendar unavailable; no retries performed")
            page.locator("#classes .bm-class-row").first.wait_for(state="visible", timeout=30000)
            for _ in range(max_pages - 1):
                load = page.locator("#load-more")
                if not load.is_visible():
                    break
                count = page.locator("#classes .bm-class-row").count()
                load.click(timeout=10000)
                page.wait_for_function("(n)=>document.querySelectorAll('#classes .bm-class-row').length>n || !document.querySelector('#load-more')?.getClientRects().length", arg=count, timeout=20000)
            rows = page.evaluate(EXTRACT)
            if not rows:
                raise DiscoveryError("No recognizable class cards; no data updated")
            return parse_rows(rows)
        finally:
            browser.close()
