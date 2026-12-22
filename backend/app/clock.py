from datetime import datetime
from zoneinfo import ZoneInfo

JAPAN_TIME = ZoneInfo("Asia/Tokyo")


def now_jst() -> datetime:
    """Current time in Japan time. Tests can monkeypatch this."""
    return datetime.now(JAPAN_TIME)


def parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 string. A naive value is treated as Japan time."""
    parse_target = f"{value[:-1]}+00:00" if value.endswith(("Z", "z")) else value
    parsed = datetime.fromisoformat(parse_target)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=JAPAN_TIME)
    return parsed.astimezone(JAPAN_TIME)
