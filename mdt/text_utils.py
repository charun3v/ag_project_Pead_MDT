import re

_WORD_START_RE = re.compile(r"(?<![A-Za-z0-9'\u2019])([A-Za-z])([A-Za-z]*)")


def format_title_case(value):
    """
    Formats User names, Patient names, and Diagnoses in Title Case
    (first letter of each word capitalized, remaining letters lowercase),
    while keeping apostrophe suffixes like "'s" lowercase (e.g. "Ewing's Sarcoma").
    Preserves None/non-string values and collapses repeated spaces per line.
    """
    if value is None or not isinstance(value, str):
        return value
    lines = value.splitlines()
    if not lines:
        return ""
    formatted_lines = []
    for line in lines:
        cleaned = re.sub(r"[ \t]+", " ", line).strip()
        if cleaned:
            cleaned = _WORD_START_RE.sub(
                lambda m: m.group(1).upper() + m.group(2).lower(),
                cleaned,
            )
        formatted_lines.append(cleaned)
    return "\n".join(formatted_lines).strip()
