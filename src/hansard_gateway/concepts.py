"""Legal concepts: a heading, the search that finds the debate, and the report
that search must bring to the top. ``scripts/check_concepts.py`` checks every
entry against a running gateway, and an entry it cannot confirm is not listed."""

from __future__ import annotations

from typing import NamedTuple


class Concept(NamedTuple):
    heading: str
    query: str
    link_id: str


CONCEPTS: tuple[Concept, ...] = ()
