"""Pure title functions: one report title, cleaned and keyed."""

from __future__ import annotations

import re
from typing import Optional

from hansard_gateway.index.extract import norm

_SELECT_COMMITTEE = re.compile(
    r"\s*\(as reported from (?:the )?select committee\)\s*$", re.IGNORECASE)
_BILL = re.compile(r"^(.+?)[\s,]+bill\W*$", re.IGNORECASE)
_QUALIFIER = re.compile(
    r"\s*\((?:[^()]*\bamendments?\b[^()]*|no\.?\s*\d+)\)\s*$", re.IGNORECASE)


def clean_title(title: str) -> str:
    """Collapse whitespace, undouble "X,X" and drop a Select Committee tag."""
    text = " ".join(title.split())
    for comma in (m.start() for m in re.finditer(",", text)):
        left, right = text[:comma].strip(), text[comma + 1:].strip()
        if left and left == right:
            text = left
            break
    return _SELECT_COMMITTEE.sub("", text)


def title_key(title: str) -> str:
    return norm(clean_title(title))


def act_name(title: str) -> Optional[str]:
    """The Act a Bill title amends: "Penal Code (Amendment) Bill" -> "Penal Code"."""
    match = _BILL.match(clean_title(title))
    if not match:
        return None
    name = match.group(1)
    while (shorter := _QUALIFIER.sub("", name).strip()) != name:
        name = shorter
    return name or None


def act_key(title: str) -> Optional[str]:
    name = act_name(title)
    return norm(name) or None if name else None
