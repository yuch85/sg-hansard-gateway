"""Walk the gateway as a link-only AI client and report where debates turn up.

The walker opens only links displayed in the first ``WINDOW`` text characters
of a page it has already opened, as the Claude and ChatGPT web apps do. For
each Bill it takes two routes from the launcher, the Bills index and the topic
ladder, and prints the position of the first expected second reading.

Usage (the token is read from a file and never printed)::

    HANSARD_WALK_BASE=http://127.0.0.1:8000 HANSARD_WALK_TOKEN_FILE=... \\
        python scripts/link_walk.py [--json out.json] [--top 3]

Exits 1 when any Bill is missed or placed below ``--top``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterator, Optional
from urllib.parse import unquote, urlsplit

import httpx

#: Text characters a consumer sees of one page.
WINDOW = 44_000
#: Pages of results the walker is willing to read.
MAX_PAGES = 4

BILLS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Post-Appeal Applications in Capital Cases Bill", ("bill-609", "bill-610")),
    ("Maintenance of Racial Harmony Bill", ("bill-748", "bill-749")),
    ("Online Safety (Miscellaneous Amendments) Bill",
     ("bill-601", "bill-602", "bill-603")),
    ("Singapore Armed Forces and Other Matters Bill", ("bill-586",)),
    ("Insolvency, Restructuring and Dissolution Bill", ("bill-18",)),
    ("Protection from Online Falsehoods and Manipulation Bill",
     ("bill-364", "bill-365", "bill-366", "bill-367")),
    ("Penal Code (Amendment) Bill", ("bill-608",)),
    ("Workplace Fairness Bill",
     ("bill-739", "bill-741", "bill-742", "bill-743", "bill-744")),
    ("Criminal Law Reform Bill", ("bill-360", "bill-361")),
    ("Competition Bill", ("035_20041019_S0004_T0006",)),
    ("Administration of Justice (Protection) Bill", ("bill-212", "bill-213")),
    ("Contracts (Rights of Third Parties) Bill", ("013_20011005_S0004_T0005",)),
    ("Application of English Law Bill", ("017_19931012_S0003_T0003",)),
    ("Interpretation (Amendment) Bill", ("037_19930226_S0003_T0007",)),
    ("Internal Security (Amendment) Bill", ("006_19890125_S0002_T0003",)),
    ("Protection from Harassment Bill", ("bill-74", "bill-75")),
    ("Personal Data Protection Bill", ("bill-28",)),
    ("Platform Workers Bill", ("bill-702", "bill-703", "bill-704")),
    ("Significant Investments Review Bill", ("bill-667",)),
    ("Civil Law (Amendment) Bill", ("bill-279",)),
)


@dataclass(frozen=True)
class Link:
    path: str  # after /a/{token}, with its query
    text: str
    offset: int  # text characters before the link


@dataclass
class Page:
    path: str
    status: int
    size: int
    text_chars: int
    links: list[Link]

    def visible(self) -> list[Link]:
        return [link for link in self.links if link.offset < WINDOW]


@dataclass
class Result:
    route: str
    bill: str
    position: Optional[int] = None
    hops: int = 0
    note: str = ""
    largest_page: int = 0
    trail: list[str] = field(default_factory=list)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chars = 0
        self.links: list[tuple[str, str, int]] = []
        self._href: Optional[str] = None
        self._label: list[str] = []
        self._start = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs) -> None:
        if tag in ("style", "script"):
            self._skip += 1
        elif tag == "a":
            self._href, self._label, self._start = dict(attrs).get("href"), [], self.chars

    def handle_endtag(self, tag) -> None:
        if tag in ("style", "script"):
            self._skip -= 1
        elif tag == "a" and self._href:
            self.links.append((self._href, " ".join("".join(self._label).split()), self._start))
            self._href = None

    def handle_data(self, data) -> None:
        if self._skip:
            return
        self.chars += len(" ".join(data.split()))
        if self._href:
            self._label.append(data)


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


def _single(title: str) -> str:
    words = norm(title).split()
    half = len(words) // 2
    doubled = half and len(words) % 2 == 0 and words[:half] == words[half:]
    return " ".join(words[:half] if doubled else words)


class Walker:
    def __init__(self, base: str, token: str, delay: float) -> None:
        self._prefix = f"/a/{token}"
        self._client = httpx.Client(base_url=base, timeout=90)
        self._delay = delay
        self._pages: dict[str, Page] = {}

    def open(self, path: str) -> Page:
        if path not in self._pages:
            time.sleep(self._delay)
            response = self._client.get(self._prefix + path)
            reader = _Reader()
            reader.feed(response.text)
            links = []
            for href, text, offset in reader.links:
                parts = urlsplit(href)
                if parts.path.startswith(self._prefix):
                    query = f"?{parts.query}" if parts.query else ""
                    links.append(Link(parts.path[len(self._prefix):] + query, text, offset))
            self._pages[path] = Page(
                path, response.status_code, len(response.content), reader.chars, links)
        return self._pages[path]


def _entry(links: list[Link], bill: str) -> Optional[Link]:
    """The link titled like the Bill, else like its name without the suffix."""
    want = norm(bill)
    short = re.sub(r"( amendment)? bill$", "", want)
    for target in (want, short):
        for link in links:
            if _single(link.text) == target and not link.path.startswith("/report/"):
                return link
    return None


def _paged(links: list[Link]) -> list[Link]:
    return [link for link in links if link.text == "Next"]


def _to_bill(walker: Walker, bill: str, result: Result) -> Optional[Link]:
    page = walker.open("/")
    letter = norm(bill)[0]
    for step in ("/bills", f"/bills/{letter}"):
        link = next((x for x in page.visible() if x.path == step), None)
        if link is None:
            result.note = f"no displayed link to {step}"
            return None
        page = walker.open(link.path)
        result.trail.append(link.path)
    for _ in range(MAX_PAGES * 3):
        entry = _entry(page.visible(), bill)
        following = _paged(page.visible())
        if entry or not following:
            return entry
        page = walker.open(following[0].path)
        result.trail.append(page.path)
    return None


def _to_topic(walker: Walker, bill: str, result: Result) -> Optional[Link]:
    page = walker.open("/")
    word = norm(bill).split()[0]
    best = ""
    while True:
        entry = _entry(page.visible(), bill)
        if entry:
            return entry
        deeper = [
            link for link in page.visible()
            if (m := re.match(r"/(?:nav|word)/([^/?]+)$", link.path))
            and word.startswith(prefix := unquote(m.group(1)).lower())
            and (len(prefix) > len(best) or link.path == f"/word/{word}")
            and link.path not in result.trail
        ]
        if not deeper:
            return None
        page = walker.open(deeper[0].path)
        best = unquote(deeper[0].path.rsplit("/", 1)[1])
        result.trail.append(page.path)


def _reports(walker: Walker, start: str, result: Result) -> Iterator[str]:
    """Report ids in displayed order, across at most ``MAX_PAGES`` pages."""
    path: Optional[str] = start
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        if path is None:
            return
        page = walker.open(path)
        result.trail.append(path)
        result.largest_page = max(result.largest_page, page.size)
        if page.status != 200:
            result.note = f"HTTP {page.status} at {path}"
            return
        for link in page.visible():
            if link.path.startswith("/report/"):
                report = unquote(link.path[len("/report/"):].split("?")[0])
                if report not in seen:
                    seen.add(report)
                    yield report
        following = _paged(page.visible())
        path = following[0].path if following else None


def walk(
    walker: Walker, route: str,
    find: Callable[[Walker, str, Result], Optional[Link]],
    bill: str, expected: tuple[str, ...],
) -> Result:
    result = Result(route=route, bill=bill)
    entry = find(walker, bill, result)
    if entry is None:
        result.note = result.note or "no displayed link for the title"
        return result
    for position, report in enumerate(_reports(walker, entry.path, result), 1):
        if report in expected:
            result.position = position
            break
    result.hops = len(result.trail)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--json", type=Path)
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--delay", type=float, default=0.2)
    args = parser.parse_args()
    token = Path(os.environ["HANSARD_WALK_TOKEN_FILE"]).read_text().strip()
    walker = Walker(os.environ["HANSARD_WALK_BASE"], token, args.delay)
    results = [
        walk(walker, route, find, bill, expected)
        for route, find in (("bills", _to_bill), ("topics", _to_topic))
        for bill, expected in BILLS
    ]
    for r in results:
        print(f"{r.route:7} {r.position or '-':>4}  hops {r.hops}  "
              f"{r.largest_page // 1024:>4} KB  {r.bill}  {r.note}")
    failed = [r for r in results if r.position is None or r.position > args.top]
    print(f"{len(results) - len(failed)} of {len(results)} in the top {args.top}")
    if args.json:
        args.json.write_text(json.dumps([asdict(r) for r in results], indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
