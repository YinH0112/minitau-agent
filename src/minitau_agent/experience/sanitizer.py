"""Reject whole facts rather than trying to redact arbitrary file bodies."""

import re

SENSITIVE = re.compile(
    r"sk-|gh[pousr]_|github_pat_|AKIA|Bearer\s|Authorization\s*:|"
    r"-----BEGIN [^-]*PRIVATE KEY-----|://[^\s/]+@|"
    r"\.env\b|credentials\.json|(?:api[_-]?key|password|secret|token)[\s\"']*[:=]|"
    r"[\x00-\x08\x0b-\x1f\x7f]",
    re.I,
)


def safe(text: str) -> bool:
    return not SENSITIVE.search(text.replace('\\"', '"'))
