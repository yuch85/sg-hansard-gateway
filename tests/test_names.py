"""Speaker name and role are read only from the printed label and the inline comment."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hansard_gateway.models import Speech
from hansard_gateway.sprs.names import display_name, split_label
from hansard_gateway.sprs.payload import from_result_html, parse_topic

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("label", "comment", "expected"),
    [
        ("The Prime Minister", "Mr Lee Kuan Yew (The Prime Minister)",
         ("Mr Lee Kuan Yew", "Prime Minister")),
        ("The Prime Minister:", None, (None, "Prime Minister")),
        ("Mr Lee Kuan Yew (Tanjong Pagar)", None, ("Mr Lee Kuan Yew", None)),
        ("The Minister for Law (Mr K Shanmugam)", None, ("Mr K Shanmugam", "Minister for Law")),
        ("Mr Lim Boon Heng (for the Minister for Finance):", None, ("Mr Lim Boon Heng", None)),
        ("The Minister for Law (Mr K Shanmugam) (for the Prime Minister)", None,
         ("Mr K Shanmugam", "Minister for Law")),
        ("Mr Speaker", None, (None, "Mr Speaker")),
        ("", None, (None, None)),
    ],
)
def test_split_label_reads_only_what_is_printed(
    label: str, comment: str | None, expected: tuple[str | None, str | None]
) -> None:
    assert split_label(label, comment=comment) == expected


def test_current_format_names_come_from_the_printed_label() -> None:
    raw = json.loads((FIXTURES / "topic_20250108_bill742.json").read_text(encoding="utf-8"))
    report = parse_topic(
        from_result_html(raw.get("resultHTML", raw), source_url="x"), report_id="bill-742")
    by_label = {s.speaker_original: s for s in report.speeches if s.speaker_original}
    member = by_label["Mr Saktiandi Supaat (Bishan-Toa Payoh)"]
    assert (member.speaker_name, member.speaker_role, member.speaker_basis) == (
        "Mr Saktiandi Supaat", None, "stated")
    assert by_label["Mr Speaker"].speaker_name is None
    assert all(s.speaker_basis is None for s in report.speeches if not s.speaker_original)
    assert all(not s.locators for s in report.speeches)


@pytest.mark.parametrize(
    ("original", "name", "role", "basis", "shown"),
    [
        ("The Prime Minister", "Mr Lee Kuan Yew", "Prime Minister", "stated",
         "The Prime Minister (Mr Lee Kuan Yew)"),
        ("Mr K Shanmugam", "Mr K Shanmugam", None, "stated", "Mr K Shanmugam"),
        (None, "Mr Hri Kumar Nair", None, "continued", "Mr Hri Kumar Nair (continued, speaker inferred)"),
        (None, None, "Prime Minister", "continued", "Prime Minister (continued, speaker inferred)"),
        ("The Minister (Mr X)", None, None, None, "The Minister (Mr X)"),
        ("Mr Speaker (Mr Mammen)", "Mr John Mammen", "Mr Speaker", "stated", "Mr Speaker (Mr Mammen)"),
        (None, None, None, None, None),
    ],
)
def test_display_name(original, name, role, basis, shown) -> None:
    speech = Speech(1, original, name, role, ["x"], speaker_basis=basis)
    assert display_name(speech) == shown


@pytest.mark.parametrize("label", ["RAdm Teo Chee Hean", "Lt-Col Ong", "Colonel Lee"])
def test_a_military_rank_opens_a_name(label: str) -> None:
    assert split_label(label) == (label, None)
