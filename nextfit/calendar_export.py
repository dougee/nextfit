"""Calendar export containing only history-verified registration attempts."""
from datetime import datetime

from .calendar import UTC


def ical_text(value):
    return (value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n")
            .replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,"))


def ical_utc(value):
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def fold(line):
    parts = []
    while len(line.encode("utf-8")) > 75:
        end = min(len(line), 75)
        while len(line[:end].encode("utf-8")) > 75:
            end -= 1
        parts.append(line[:end])
        line = " " + line[end:]
    return "\r\n".join([*parts, line])


def calendar_export(classes):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//NextFit//Confirmed classes//EN", "CALSCALE:GREGORIAN"]
    for item in classes:
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{item['class_id']}@nextfit.local",
            f"DTSTAMP:{ical_utc(item['at'])}",
            f"DTSTART:{ical_utc(item['start'])}",
            f"DTEND:{ical_utc(item['end'])}",
            f"SUMMARY:{ical_text(item['name'])}",
            f"LOCATION:{ical_text(item['location'])}",
            "END:VEVENT",
        ])
    return "\r\n".join(fold(line) for line in [*lines, "END:VCALENDAR", ""])
