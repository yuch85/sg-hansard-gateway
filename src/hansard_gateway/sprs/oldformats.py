"""The three pre-2012 transcript formats, split into turns without losing a word.

* ``parse_oldest`` (1955 to September 2003): free text with no speaker comments
  except an inline ``<!-- Name (Role) -->`` before each speech, and a bold
  ``Label:`` at the start of its first line.
* ``parse_marked`` (October 2003 to April 2011): one ``<!--MP_NAME:...-->``
  comment opens each turn; an empty one is procedure or, after a page break, a
  continued speech.
* ``parse_classed`` (October 2011 to August 2012): ``hcParagraph`` /
  ``hcMember`` classes; the header table carries metadata only.

Each returns an :class:`OldTranscript`: the header fields, the heading text that
precedes the debate, and the turns. A turn is one speech or one run of
procedural text. A turn that carries on the previous named speaker after
procedure or a page break is marked ``continued``; nothing else is inferred.

In the first and third formats, column and page lines ("Column: 452") are not
text. They become locators on the paragraph where they take effect, and a
sentence that such a line cut is rejoined. The marked format keeps them as
paragraphs, because published digests cover them, and adds locators as well.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from hansard_gateway.models import Locator
from hansard_gateway.sprs.names import collapse

_BLOCKS = frozenset({
    "p", "div", "pre", "table", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "hr", "li", "ul", "ol", "blockquote", "center", "body", "html", "section", "dl",
    "dt", "dd", "form",
})
_SKIPPED = frozenset({"script", "style", "head", "title", "meta"})
_MARKER = re.compile(r"^(Column|Page)(\s+No)?\s*:?\s*(\d+)$", re.I)
_MARKER_MAX_CHARS = 24
_HEADER_KEYS = {
    "Parliament No:": "parliament_no", "Session No:": "session_no", "Volume No:": "volume",
    "Sitting No:": "sitting_no", "Sitting Date:": "sitting_date", "Section Name:": "section",
    "Title:": "title",
}
_TRAILING_COLON = re.compile(r"\s*:\s*$")
_MARKED_SPEAKER = re.compile(r"^\s*MP_NAME:\s*(.*?)\s*$", re.S)
_PAGE_BREAK_NOTES = ("CDATA", "HTML stuff")
_BARE_NUMBER = re.compile(r"\d{1,3}\.?")
_CLOCK = re.compile(r"^\d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.?$", re.I)
_MARKED_PROCEDURE = re.compile(
    r"^(?:Order[s]? for\b|Sitting (?:resumed|accordingly|suspended)"
    r"|Question[s]? (?:proposed|put|again proposed)|Bill[s]? (?:read|reported)"
    r"|Debate (?:resumed|adjourned)|Resumption of Debate|Clause[s]? \d|Resolved\b"
    r"|\d{1,2}[.:]\d{2}\s*[ap]\.?\s?m|\[.*in the Chair\]|Adjourned|The House|Motion\b"
    r"|Ayes|Whereupon|Committee|Considered|Head \w+|Mr Speaker in the Chair|Debate)",
    re.I,
)
_NUMBERED_BOLD_PREFIX = re.compile(r"[\s\xa0]*(\d+\.?[\s\xa0]*)?")

_PROCEDURE = re.compile(
    r"^(?:Question[s]? (?:put|proposed|again|accordingly)\b"
    r"|Bill[s]?\b.{0,60}\b(?:read|reported|committed|considered|passed|ordered|recommitted)\b"
    r"|Order[s]? for .{3,60}\bread\b|Resolved\b|Debate (?:in .{3,40} )?(?:adjourned|resumed|on)\b|Resumption of Debate\b|Adjourned\b"
    r"|The House (?:met|adjourned|resumed|divided|immediately|then)\b"
    r"|Assembly (?:immediately|then|resumed)\b|Motion (?:agreed|negatived|carried)\b"
    r"|(?:Amendment[s]?|Motion|Question|Clause|Bill),? by leave,? withdrawn\b"
    r"|Amendment[s]? (?:made|proposed|agreed|negatived|withdrawn)|Division Bell|Ayes\b|Noes\b"
    r"|Whereupon\b|Considered\b)",
    re.I,
)
#: Set phrases of the clerk's record. Any length: they quote the motion.
_CLERK = re.compile(
    r"^(?:Question on the amendments?\b|(?:Original |Main )?Question,? (?:as amended\b|[\"“])"
    r"|The Question having been proposed\b|Amendments? accordingly\b"
    r"|The following amendments? stood in the names?\b)",
    re.I,
)
_CLAUSE = re.compile(r"^(?:Clause[s]?\s+\d|New Clause|Schedule\b|Head\s+\w+\s*-|Title\b|Preamble)", re.I)
_CLAUSE_END = re.compile(
    r"(?:stand part(?: of the (?:Bill|Schedule))?|agreed to|added to the Bill|negatived|ordered|\s[-–])\.?$",
    re.I,
)
_FURNITURE = re.compile(
    r"^(?:at \d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.?(?: until.*)?$|\d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.? until.*$"
    r"|Sitting (?:accordingly )?(?:suspended|resumed)(?: at)?\b|\d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.?$"
    r"|(?:\d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.?,?\s*)?until \d{1,2}[.:]\d{2}\s*[ap]\.?\s?m\.?$"
    r"|Head\s+\w+\s*[-–]?\s*\(cont\.?\)\s*[-–]?$"
    r"|\d{1,2}\s*(?:noon|midnight)$|\[.*in the Chair\]$|Sitting (?:suspended|resumed|accordingly)\b)",
    re.I,
)
_STAGE_DIRECTION = re.compile(
    r"^[A-Z][\w.'’() -]{0,60} (?:resumed (?:his|her) seat|rose|stood up|sat down"
    r"|went to the Chair and sat down)(?: ---?)?\.?$"
)
_SENTENCE_END = re.compile(r"[.?!:;\"”)\]]$")
_DECISION_MAX_CHARS = 200
_CLAUSE_DECISION_MAX_CHARS = 160
_CENTRED_FURNITURE_MAX_CHARS = 120
_LABEL_MAX_CHARS = 90
_MIN_TURN_CHARS = 3
_PROCEDURE_RUN_MAX_CHARS = 300

_PROCEDURE_CLASSES = frozenset(
    {"hcProceduralText", "hcSittingSuspended", "hcSittingResumed", "hcAdjournmentText"}
)
_PROCEDURE_SECTIONS = frozenset({"hcResume", "hcSuspend", "hcAdjournment"})
_NODE_NAMES = ["p", "h2", "h3", "h4", "h5", "h6", "li", "pre"]


@dataclass
class Turn:
    """One speech, or one run of procedural text when ``basis`` is None."""

    label: str | None
    comment: str | None
    basis: str | None
    paragraphs: list[str] = field(default_factory=list)
    locators: list[Locator] = field(default_factory=list)


@dataclass(frozen=True)
class OldTranscript:
    header: dict[str, str]
    preamble: list[str]
    turns: list[Turn]


@dataclass(frozen=True)
class _Line:
    text: str
    indented: bool
    bold: str | None
    centred: bool
    preformatted: bool


# ---------------------------------------------------------------- shared pieces


def _header(soup: BeautifulSoup) -> tuple[dict[str, str], Tag | None]:
    for table in soup.find_all("table"):
        if table.find_parent("table") is None and table.find(string=re.compile(r"Parliament No:")):
            fields: dict[str, str] = {}
            for row in table.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) >= 2:
                    key = _HEADER_KEYS.get(collapse(cells[0].get_text()))
                    if key:
                        fields[key] = collapse(cells[1].get_text())
            return fields, table
    return {}, None


def _marker(text: str) -> tuple[str, int] | None:
    match = _MARKER.match(text)
    if match is None or len(text) >= _MARKER_MAX_CHARS:
        return None
    return match.group(1).lower(), int(match.group(3))


def _is_decision(text: str) -> bool:
    if _CLERK.match(text):
        return True
    if len(text) > _DECISION_MAX_CHARS:
        return False
    if _CLAUSE.match(text):
        return bool(_CLAUSE_END.search(text)) and len(text) < _CLAUSE_DECISION_MAX_CHARS
    return bool(_PROCEDURE.match(text))


def _cut_sentence(previous: str, following: str, indented: bool) -> bool:
    """Whether a column line fell inside a sentence rather than between two."""
    if indented:
        return False
    return not _SENTENCE_END.search(previous) or following[:1].islower()


class _Turns:
    """Turns under construction, with column lines waiting for their paragraph."""

    def __init__(self) -> None:
        self.turns: list[Turn] = []
        self.current: Turn = self.start(None, None, None)
        self._marks: list[tuple[str, int]] = []
        self._in_force: tuple[str, int] | None = None

    def start(self, label: str | None, comment: str | None, basis: str | None) -> Turn:
        self.current = Turn(label, comment, basis)
        self.turns.append(self.current)
        return self.current

    def mark(self, kind: str, number: int) -> None:
        self._marks.append((kind, number))

    def add(self, text: str, *, indented: bool, joinable: bool = True) -> None:
        turn = self.current
        rejoin = (
            joinable
            and len(self._marks) == 1
            and bool(turn.paragraphs)
            and _cut_sentence(turn.paragraphs[-1], text, indented)
        )
        if rejoin:
            turn.paragraphs[-1] += " " + text
            index = len(turn.paragraphs) - 1
        else:
            index = len(turn.paragraphs)
            turn.paragraphs.append(text)
        if not self._marks and index == 0 and self._in_force:
            turn.locators.append(Locator(*self._in_force, 0))
        for kind, number in self._marks:
            turn.locators.append(Locator(kind, number, index))
            self._in_force = (kind, number)
        self._marks.clear()

    def done(self) -> list[Turn]:
        return [turn for turn in self.turns if turn.paragraphs]


# ---------------------------------------------------------------- oldest format


class _Flattener:
    """Flatten a DOM into comments and text lines without dropping a character."""

    def __init__(self, skipped: Tag | None, *, spaced: bool = False) -> None:
        self.events: list[str | _Line] = []
        self._skipped = skipped
        self._glue = " " if spaced else ""
        self._buffer: list[str] = []
        self._indented: bool | None = None
        self._bold: str | None = None
        self._line_centred: bool | None = None
        self._in_paragraph = 0
        self._centred = 0

    def _begin(self) -> None:
        if self._line_centred is None:
            self._line_centred = self._centred > 0

    def _add(self, text: str) -> None:
        if not text:
            return
        self._begin()
        if self._indented is None and text.strip(" \t\r\n"):
            self._indented = text.lstrip(" \t\r\n").startswith("\xa0")
        self._buffer.append(text)

    def _flush(self) -> None:
        pieces = [piece.strip() for piece in self._buffer] if self._glue else self._buffer
        text = collapse(self._glue.join(piece for piece in pieces if piece))
        if text:
            self.events.append(_Line(
                text, bool(self._indented), self._bold, bool(self._line_centred), False,
            ))
        self._buffer, self._indented, self._bold, self._line_centred = [], None, None, None

    def _preformatted(self, node: Tag) -> None:
        self._flush()
        for raw in node.get_text().split("\n"):
            text = collapse(raw)
            if text:
                self.events.append(_Line(text, False, None, self._centred > 0, True))

    def _inline_bold(self, node: Tag) -> None:
        if self._bold is None and _NUMBERED_BOLD_PREFIX.fullmatch("".join(self._buffer)):
            self._begin()
            self._bold = collapse(node.get_text())

    def walk(self, parent: Tag) -> None:
        for node in parent.children:
            if isinstance(node, Comment):
                self._flush()
                self.events.append(str(node))
            elif isinstance(node, NavigableString):
                self._add(str(node))
            elif isinstance(node, Tag) and node.name not in _SKIPPED and node is not self._skipped:
                self._tag(node)

    def _tag(self, node: Tag) -> None:
        name = node.name
        if name == "br":
            if self._in_paragraph:
                self._add(" ")
            else:
                self._flush()
        elif name == "pre":
            self._preformatted(node)
        elif name in _BLOCKS:
            self._flush()
            paragraph = name == "p"
            centred = name == "div" and (node.get("align") or "").lower() == "center"
            self._in_paragraph += paragraph
            self._centred += centred
            self.walk(node)
            self._flush()
            self._in_paragraph -= paragraph
            self._centred -= centred
        else:
            if name in ("b", "strong"):
                self._inline_bold(node)
            self.walk(node)


def parse_oldest(html: str) -> OldTranscript:
    """Split a 1955 to September 2003 report into turns."""
    soup = BeautifulSoup(html, "lxml")
    header, table = _header(soup)
    flattener = _Flattener(table)
    flattener.walk(soup.body or soup)
    flattener._flush()

    builder = _Turns()
    preamble: list[str] = []
    comment: str | None = None
    last_named: Turn | None = None
    first = builder.current
    started = False
    decided = False
    for event in flattener.events:
        if isinstance(event, str):
            comment = collapse(event) or comment
            continue
        text = event.text
        found = _marker(text)
        if found:
            builder.mark(*found)
            continue
        if not started and event.centred and comment is None:
            preamble.append(text)
            continue
        started = True
        label = event.bold
        if comment is not None:
            printed = _TRAILING_COLON.sub("", label).strip() if label else None
            last_named = builder.start(printed or None, comment, "stated")
            decided = False
            comment = None
        elif (
            label and label.endswith(":") and len(label) < _LABEL_MAX_CHARS
            and not event.centred and not _PROCEDURE.match(text)
        ):
            last_named = builder.start(label.rstrip(": ").strip(), None, "stated")
            decided = False
        else:
            furniture = (
                bool(_FURNITURE.match(text)) or bool(_STAGE_DIRECTION.match(text))
                or (event.centred and len(text) < _CENTRED_FURNITURE_MAX_CHARS)
            ) and not event.preformatted
            decision = not furniture and _is_decision(text) and not event.preformatted
            if furniture or decision:
                if builder.current.basis is not None:
                    builder.start(None, None, None)
                decided = decided or decision
            elif (
                builder.current.basis is None and builder.current is not first
                and last_named is not None and not decided and not event.preformatted
            ):
                builder.start(last_named.label, last_named.comment, "continued")
        builder.add(text, indented=event.indented)
    return OldTranscript(header, preamble, builder.done())


# ---------------------------------------------------------------- marked format


@dataclass
class _Segment:
    label: str | None
    after_break: bool
    lines: list[str] = field(default_factory=list)


def _only_procedure(lines: list[str]) -> bool:
    return len(" ".join(lines)) < _PROCEDURE_RUN_MAX_CHARS and all(
        _marker(line) or _MARKED_PROCEDURE.match(line) or _CLOCK.match(line)
        or re.fullmatch(r"\[.*\]", line)
        for line in lines
    )


def _locators(lines: list[str], in_force: tuple[str, int] | None) -> list[Locator]:
    found = [(index, mark) for index, line in enumerate(lines) if (mark := _marker(line))]
    locators = [Locator(*mark, index) for index, mark in found]
    if in_force and (not found or found[0][0] > 0):
        locators.insert(0, Locator(*in_force, 0))
    return locators


def parse_marked(html: str) -> OldTranscript:
    """Split an October 2003 to April 2011 report into turns, one per marker."""
    soup = BeautifulSoup(html, "lxml")
    header, table = _header(soup)
    flattener = _Flattener(table, spaced=True)
    flattener.walk(soup.body or soup)
    flattener._flush()

    preamble: list[str] = []
    segments: list[_Segment] = []
    current: _Segment | None = None
    in_force: tuple[str, int] | None = None
    after_break = False
    for event in flattener.events:
        if isinstance(event, str):
            speaker = _MARKED_SPEAKER.match(event)
            if speaker:
                current = _Segment(collapse(speaker.group(1)) or None, after_break)
                segments.append(current)
                after_break = False
            elif any(note in event for note in _PAGE_BREAK_NOTES):
                after_break = True
            continue
        if current is None:
            found = _marker(event.text)
            if found or event.centred or _BARE_NUMBER.fullmatch(event.text):
                preamble.append(event.text)
                in_force = found or in_force
                continue
            current = _Segment(None, False)
            segments.append(current)
        current.lines.append(event.text)

    turns: list[Turn] = []
    last_named: Turn | None = None
    for segment in segments:
        if len(" ".join(segment.lines)) < _MIN_TURN_CHARS:
            continue
        if segment.label:
            turn = Turn(segment.label, None, "stated")
            last_named = turn
        elif segment.after_break and last_named and not _only_procedure(segment.lines):
            turn = Turn(last_named.label, None, "continued")
        else:
            turn = Turn(None, None, None)
        turn.paragraphs = segment.lines
        turn.locators = _locators(segment.lines, in_force)
        if turn.locators:
            in_force = (turn.locators[-1].kind, turn.locators[-1].number)
        turns.append(turn)
    return OldTranscript(header, preamble, turns)


# ---------------------------------------------------------------- classed format


def _printed_label(node: Tag, classes: set[str]) -> str | None:
    """The speaker label a paragraph opens with: a bold ``hcMember`` span, or a
    bold name followed by a colon at the very start."""
    if "hcHeading" in classes:
        return None
    member = node.find("span", class_="hcMember")
    if member is not None and member.find("strong") is not None:
        return re.split(r"\s*:\s*", collapse(member.get_text("")), maxsplit=1)[0]
    label = collapse("".join(bold.get_text("") for bold in node.find_all("strong")))
    if label and re.match(re.escape(label) + r"\s*:", collapse(node.get_text(""))):
        return label
    return None


def _plain_follows(nodes: list[Tag]) -> list[bool]:
    """For each node, whether the next paragraph that counts is not a speaker's."""
    answers = [False] * len(nodes)
    following = False
    for index in range(len(nodes) - 1, -1, -1):
        answers[index] = following
        node = nodes[index]
        classes = set(node.get("class") or [])
        if (
            collapse(node.get_text("")) and "column" not in classes
            and not classes & _PROCEDURE_CLASSES and "hcHeading" not in classes
        ):
            following = _printed_label(node, classes) is None
    return answers


def parse_classed(html: str) -> OldTranscript:
    """Split an October 2011 to August 2012 report into turns."""
    soup = BeautifulSoup(html, "lxml")
    header, _ = _header(soup)
    root = soup.find("div", class_="hansardContent") or soup.body or soup
    preamble: list[str] = []
    for tag in ("h1", "h2"):
        heading = root.find(tag)
        text = collapse(heading.get_text()) if heading else ""
        if text:
            preamble.append(text)
            if tag == "h1":
                header["heading"] = text
    body = root.find("div", class_="hansardBaseBody") or root
    builder = _Turns()
    for line in root.find_all("p", class_="column"):
        if line.find_parent("div", class_="hansardBaseBody") is None:
            text = collapse(line.get_text(""))
            found = _marker(text)
            if found:
                builder.mark(*found)
            elif text:
                preamble.append(text)
    nodes = [
        node for node in body.find_all(_NODE_NAMES)
        if node.find_parent("p") is None
    ]
    plain_follows = _plain_follows(nodes)
    last_named: Turn | None = None
    for index, node in enumerate(nodes):
        classes = set(node.get("class") or [])
        text = collapse(node.get_text(""))
        if not text or "hcSubTitle" in classes:
            continue
        found = _marker(text) if "column" in classes else None
        if found:
            builder.mark(*found)
            continue
        member = node.find("span", class_="hcMember") if "hcHeading" not in classes else None
        if member is not None and member.find("strong") is None and collapse(member.get_text("")) == text:
            classes.add("hcProceduralText")
        printed = _printed_label(node, classes)
        if printed is not None:
            last_named = builder.start(printed, None, "stated")
            builder.add(text, indented=False)
            continue
        section = node.find_parent("div", class_="hcSection")
        if _PROCEDURE_SECTIONS & set(section.get("class") or []) if section else False:
            classes.add("hcProceduralText")
        current = builder.current
        if classes & _PROCEDURE_CLASSES or "hcHeading" in classes:
            speaker_goes_on = (
                current.basis is not None and not _FURNITURE.match(text)
                and not text.startswith("[") and not _is_decision(text) and plain_follows[index]
            )
            if not speaker_goes_on and current.basis is not None:
                builder.start(None, None, None)
        elif current.basis is not None and _STAGE_DIRECTION.match(text):
            builder.start(None, None, None)
        elif current.basis is None and last_named is not None:
            builder.start(last_named.label, last_named.comment, "continued")
        builder.add(text, indented=False, joinable=builder.current.basis is not None)
    notes = [collapse(note.get_text("")) for note in root.find_all("div", class_="fn")]
    notes = [note for note in notes if note]
    if notes:
        builder.start(None, None, None)
        for note in notes:
            builder.add(note, indented=False)
    return OldTranscript(header, preamble, builder.done())
