"""Legal concepts: a heading, the search that finds the debate, and the report
that search must bring to the top. ``scripts/check_concepts.py`` checks every
entry against a running gateway, and an entry it cannot confirm is not listed."""

from __future__ import annotations

from typing import NamedTuple


class Concept(NamedTuple):
    heading: str
    query: str
    link_id: str


CONCEPTS: tuple[Concept, ...] = (
    Concept("Hearsay", "hearsay", "021_20120214_S0003_T0002"),
    Concept("Legal professional privilege", "legal professional privilege", "021_20120214_S0003_T0002"),
    Concept("Champerty", "champerty", "bill-279"),
    Concept("Third party funding", "third party funding", "bill-279"),
    Concept("Unfair contract terms", "unfair contract terms", "007_19961107_S0003_T0004"),
    Concept("Purposive interpretation", "purposive interpretation", "037_19930226_S0003_T0007"),
    Concept("Ouster clause", "ouster clause", "matter-adj-1624"),
    Concept("Preventive detention", "preventive detention", "006_19840726_S0002_T0005"),
    Concept("Scandalising the court", "scandalising the court", "bill-212"),
    Concept("Sub judice", "sub judice", "bill-212"),
    Concept("Marital rape", "marital rape", "bill-360"),
    Concept("Judicial management", "judicial management", "bill-18"),
    Concept("En bloc sale", "en bloc sale", "012_20100518_S0004_T0003"),
    Concept("Text and data mining", "text and data mining", "bill-524"),
    Concept("Deferred prosecution agreement", "deferred prosecution agreement", "bill-251"),
)
