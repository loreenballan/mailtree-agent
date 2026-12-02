"""Shared date parsing and source verification for timeline tools."""

import re
from datetime import datetime


# Supported explicit date formats
DATE_FORMATS = (
    (r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "%Y-%m-%d"),
    (r"[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{4}", "%d.%m.%Y"),
    (r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}", "%d/%m/%Y"),
)


def parse_date(date_text: str) -> str | None:
    """Convert an explicit calendar date to ISO format."""

    date_text = date_text.strip()

    for pattern, date_format in DATE_FORMATS:

        if re.fullmatch(pattern, date_text):
            try:
                return datetime.strptime(
                    date_text,
                    date_format
                ).date().isoformat()

            except ValueError:
                return None

    return None


def extract_dates(text: str) -> set[str]:
    """Extract valid explicit calendar dates from text."""

    dates = set()

    for pattern, _ in DATE_FORMATS:

        # Prevent matching a date inside a longer number
        bounded_pattern = (
            rf"(?<![0-9]){pattern}(?![0-9])"
        )

        for match in re.finditer(bounded_pattern, text):

            parsed_date = parse_date(match.group())

            if parsed_date is not None:
                dates.add(parsed_date)

    return dates


def date_in_email(iso_date: str, email: dict) -> bool:
    """Check whether a date appears in the email subject or body."""

    text = (
        email.get("subject", "")
        + "\n"
        + email.get("body", "")
    )

    return iso_date in extract_dates(text)