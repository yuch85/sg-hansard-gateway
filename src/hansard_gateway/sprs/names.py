"""Speaker names and roles, read only from what the page itself prints.

A label is the speaker text printed on the page ("The Prime Minister",
"Mr Lee Kuan Yew (Tanjong Pagar)"). The oldest format also carries an inline
comment such as ``<!-- Mr Lee Kuan Yew (The Prime Minister) -->``. Nothing else
is consulted: no header list of members, no table of office-holders. A name or
role that neither source prints stays ``None``.
"""

from __future__ import annotations

import re

from hansard_gateway.models import Speech

_HONORIFIC = (
    r"(?:Mr|Mrs|Mdm|Madam|Ms|Miss|Dr|Prof|Professor|Assoc\.? Prof(?:essor)?"
    r"|Associate Professor|A/Prof|Encik|Tun|Tan Sri|Dato'?|Datuk|Che|Cik"
    r"|Inche|Haji|Sir|Er|Rev|BG|LG|MG|COL|LTC|R[Aa][Dd][Mm]|Rear[- ]Admiral|Commodore"
    r"|Brig(?:adier)?(?:[- ]Gen(?:eral)?)?|Lt|Lieutenant|Col(?:onel)?|Maj(?:or)?|Capt(?:ain)?|Gen|SM"
    r"|DPM|Lim|Ng|Tengku|Mohd|Syed|Tuan)"
)
_PERSON = re.compile(
    rf"^(?:{_HONORIFIC}\b\.?|BG\s*\(NS\)|BG\s*\[NS\]|COL\s*\(NS\)|[A-Z][a-z]+\s+[A-Z])"
)
_NOT_PERSON = re.compile(r"^(?:The|An|Several|Hon|Hon\.)\b")
_CHAIR = re.compile(
    r"^(?:Mr|Mrs|Mdm|Ms|Dr)\s+(?:Speaker|Deputy Speaker|Chairman|Deputy Chairman|President)\b"
)
_ROLE_WORD = re.compile(
    r"\b(?:Minister|Speaker|Chairman|Chair|President|Secretary|Leader|Whip|Member"
    r"|Members|Clerk|Attorney|Solicitor|Governor|Prime|Deputy|Senior|Parliamentary"
    r"|Mover|Opposition)\b",
    re.I,
)
_ROLE_START = re.compile(r"^(?:The|Acting|Minister)")
_TRAILING_COLON = re.compile(r"\s*:\s*$")
_ON_BEHALF = re.compile(r"\s*\(for [^()]*\)\s*$")
_TRAILING_PAREN = re.compile(r"^(.*?)\s*\((.*)\)\s*$")
_LEADING_THE = re.compile(r"^The\s+")
_SPACES = re.compile(r"\s+")


def collapse(text: str) -> str:
    """Whitespace-collapse, NBSP included."""
    return _SPACES.sub(" ", text.replace("\xa0", " ")).strip()


def _is_person(text: str) -> bool:
    text = text.strip()
    if not text or _NOT_PERSON.match(text) or _CHAIR.match(text):
        return False
    return bool(_PERSON.match(text))


def _split_parenthesis(text: str) -> tuple[str, str | None]:
    match = _TRAILING_PAREN.match(text)
    if match is None:
        return text, None
    return match.group(1).strip(), match.group(2).strip()


def _read(source: str) -> tuple[str | None, str | None]:
    text = _ON_BEHALF.sub("", _TRAILING_COLON.sub("", collapse(source)))
    before, inside = _split_parenthesis(text)
    name: str | None = None
    role: str | None = None
    if _is_person(before):
        name = before
        if inside and (_ROLE_WORD.search(inside) or _ROLE_START.match(inside)):
            role = inside
    else:
        role = before or None
        if inside and _is_person(inside):
            name = inside
    return name, (_LEADING_THE.sub("", role) if role else None)


def split_label(label: str, *, comment: str | None = None) -> tuple[str | None, str | None]:
    """The (name, role) a printed label and its inline comment state.

    The comment is read first and the label fills whatever it left empty.
    A trailing colon and a trailing "(for the Minister)" are ignored.
    """
    name: str | None = None
    role: str | None = None
    for source in (comment, label):
        if not source:
            continue
        found_name, found_role = _read(source)
        name = name or found_name
        role = role or found_role
    return name, role


def display_name(speech: Speech) -> str | None:
    """The one label shown for a turn in headings, the speaker index and text.

    The printed label, with the name added when the label lacks one; a
    continued turn has no printed label, so it shows its name or role and says
    that the speaker is inferred.
    """
    shown = speech.speaker_original
    name = speech.speaker_name
    if shown and name and name not in shown and "(" not in shown:
        shown = f"{shown} ({name})"
    shown = shown or name or speech.speaker_role
    if shown and speech.speaker_basis == "continued":
        shown = f"{shown} (continued, speaker inferred)"
    return shown
