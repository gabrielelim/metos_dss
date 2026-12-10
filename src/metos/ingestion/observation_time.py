from datetime import date, datetime, timezone


def infer_observation_time_utc(anchor_date: str, day: int, hour: int, minute: int = 0) -> datetime:
    """Combine a selected UTC month/year with the report's UTC day and time."""
    try:
        anchor = date.fromisoformat(anchor_date)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid UTC date anchor: {exc}") from exc

    if any(isinstance(value, bool) or not isinstance(value, int) for value in (day, hour, minute)):
        raise ValueError("UTC report day, hour, and minute must be integers.")

    try:
        return datetime(anchor.year, anchor.month, day, hour, minute, tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError(f"Invalid UTC report date or time: {exc}") from exc
