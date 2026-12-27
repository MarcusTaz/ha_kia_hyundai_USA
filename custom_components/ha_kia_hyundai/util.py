import re
from datetime import datetime, tzinfo


def compact_status_time(value: str | None) -> str | None:
    """Return a Hyundai/Genesis status time as YYYYMMDDHHMMSS, if it can be read."""
    if not value:
        return None
    compact = (
        str(value)
        .replace("-", "")
        .replace("T", "")
        .replace(":", "")
        .replace("Z", "")
        .replace("/", "")
        .replace(" ", "")
    )
    if len(compact) < 14 or not compact[:14].isdigit():
        return None
    return compact[:14]


def status_time_is_older(previous: str | None, new: str | None) -> bool:
    """Return true when the new status timestamp is older than the previous one."""
    previous_time = compact_status_time(previous)
    new_time = compact_status_time(new)
    return previous_time is not None and new_time is not None and new_time < previous_time


def convert_last_updated_str_to_datetime(
    last_updated_str: str, timezone_of_str: tzinfo
):
    m = re.match(
        r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})",
        last_updated_str,
    )
    return datetime(
        year=int(m.group(1)),
        month=int(m.group(2)),
        day=int(m.group(3)),
        hour=int(m.group(4)),
        minute=int(m.group(5)),
        second=int(m.group(6)),
        tzinfo=timezone_of_str,
    )


def safely_get_json_value(json, key, callable_to_cast=None):
    value = json
    for x in key.split("."):
        if value is not None:
            try:
                value = value[x]
            except (TypeError, KeyError):
                try:
                    value = value[int(x)]
                except (TypeError, KeyError, ValueError, IndexError):
                    value = None
    if callable_to_cast is not None and value is not None:
        if callable_to_cast is bool and type(value) is str and value.isdigit():
            value = int(value)
        value = callable_to_cast(value)
    return value
