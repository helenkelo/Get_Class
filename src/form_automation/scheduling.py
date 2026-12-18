from datetime import datetime, timezone, timedelta
import re
from zoneinfo import ZoneInfo


_HUMAN_ABSOLUTE = re.compile(
    r"^(?P<year>\d{4})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2})"
    r"\s+(?P<hour>\d{1,2}):(?P<minute>\d{1,2})(?::(?P<second>\d{1,2}))?$"
)


def _normalize_input(value: str) -> str:
    text = value.strip()
    match = _HUMAN_ABSOLUTE.fullmatch(text)
    if not match:
        return text
    parts = {name: int(match.group(name) or 0) for name in ("year", "month", "day", "hour", "minute", "second")}
    return (
        f"{parts['year']:04d}-{parts['month']:02d}-{parts['day']:02d} "
        f"{parts['hour']:02d}:{parts['minute']:02d}:{parts['second']:02d}"
    )


def parse_absolute(value: str, zone: str) -> datetime:
    from .configuration import ConfigError
    try:
        dt = datetime.fromisoformat(_normalize_input(value))
        local_zone = ZoneInfo(zone)
        if dt.tzinfo is None:
            first, second = dt.replace(tzinfo=local_zone, fold=0), dt.replace(tzinfo=local_zone, fold=1)
            if first.utcoffset() != second.utcoffset():
                raise ConfigError("Ambiguous/nonexistent local time: provide explicit UTC offset")
            dt = first
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError) as exc:
        raise ConfigError(
            "Invalid schedule.at; use YYYY-MM-DD HH:MM (24-hour), 'now', or ISO 8601"
        ) from exc


def normalize_absolute(value: str, zone: str) -> str:
    local = parse_absolute(value, zone).astimezone(ZoneInfo(zone))
    precision = "auto" if local.second or local.microsecond else "minutes"
    return local.replace(tzinfo=None).isoformat(sep=" ", timespec=precision)


def due_time(schedule: dict, started: datetime) -> datetime:
    if "at" in schedule:
        return parse_absolute(schedule["at"], schedule["timezone"])
    return started + timedelta(seconds=schedule.get("after_seconds", 0))


def ready_time(schedule: dict, started: datetime) -> datetime:
    return due_time(schedule, started) - timedelta(seconds=schedule["lead_seconds"])
