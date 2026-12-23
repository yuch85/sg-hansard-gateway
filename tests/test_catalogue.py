"""Titles and the catalogue: which reports a query's title pins, in what order."""

from __future__ import annotations

import pytest

from hansard_gateway.index.catalogue import Catalogue, IndexedReport
from hansard_gateway.index.titles import act_key, clean_title, title_key


def _r(link_id: str, day: str, title: str, kind: str | None = "bill") -> IndexedReport:
    return IndexedReport(link_id, link_id, day, title, kind)


@pytest.mark.parametrize("title, cleaned", [
    ("COMPETITION BILL,COMPETITION BILL", "COMPETITION BILL"),
    ("  Penal  Code \n (Amendment) Bill ", "Penal Code (Amendment) Bill"),
    ("Building Maintenance Bill (As reported from Select Committee)",
     "Building Maintenance Bill"),
    ("Insolvency, Restructuring and Dissolution Bill",
     "Insolvency, Restructuring and Dissolution Bill"),
])
def test_clean_title(title: str, cleaned: str) -> None:
    assert clean_title(title) == cleaned


def test_title_key_ignores_case_and_punctuation() -> None:
    assert title_key("PENAL CODE (AMENDMENT) BILL") == title_key("Penal Code (Amendment) Bill")


@pytest.mark.parametrize("title, act", [
    ("Penal Code (Amendment) Bill", "penal code"),
    ("Statutes (Miscellaneous Amendments) (No. 2) Bill", "statutes"),
    ("Competition Bill", "competition"),
    ("Online Safety (Miscellaneous Amendments) Bill", "online safety"),
    ("Question on penal code", None),
])
def test_act_key(title: str, act: str | None) -> None:
    assert act_key(title) == act


def test_passages_newest_first_and_introductions_last() -> None:
    catalogue = Catalogue.build([
        _r("bill-intro-1", "2019-04-01", "Foo Bill", "bill-intro"),
        _r("bill-10", "2019-05-06", "Foo Bill"),
        _r("bill-11", "2019-05-07", "Foo Bill"),
        _r("bill-intro-2", "2023-01-10", "FOO BILL", "bill-intro"),
        _r("bill-90", "2023-02-14", "Foo Bill"),
    ])
    ids = [r.link_id for r in catalogue.exact("foo bill").bills]
    assert ids == ["bill-90", "bill-10", "bill-11", "bill-intro-2", "bill-intro-1"]


def test_old_reports_of_one_title_put_the_presumed_first_reading_last() -> None:
    catalogue = Catalogue.build([
        _r("006_19890116_S0002_T0001", "1989-01-16", "INTERNAL SECURITY (AMENDMENT) BILL"),
        _r("006_19890125_S0002_T0003", "1989-01-25", "INTERNAL SECURITY (AMENDMENT) BILL"),
    ])
    ids = [r.link_id for r in catalogue.exact("Internal Security (Amendment) Bill").bills]
    assert ids == ["006_19890125_S0002_T0003", "006_19890116_S0002_T0001"]


def test_the_query_or_the_query_plus_bill_matches_the_title() -> None:
    catalogue = Catalogue.build([_r("c-1", "2004-10-19", "COMPETITION BILL,COMPETITION BILL")])
    assert [r.link_id for r in catalogue.exact("Competition").bills] == ["c-1"]
    assert catalogue.exact("competition bill ").bills == catalogue.exact("COMPETITION").bills


def test_a_parent_name_pins_every_bill_of_that_act_but_is_not_an_exact_title() -> None:
    catalogue = Catalogue.build([
        _r("a", "2010-01-01", "Penal Code (Amendment) Bill"),
        _r("b", "2019-01-01", "Penal Code (Miscellaneous Amendments) Bill"),
        _r("c", "2019-02-01", "Civil Law Bill"),
    ])
    match = catalogue.exact("penal code")
    assert match.bills == () and {r.link_id for r in match.others} == {"a", "b"}


def test_one_title_beginning_with_the_query_pins_but_two_do_not() -> None:
    catalogue = Catalogue.build([
        _r("t", "2020-03-01", "Economic Recovery and Jobs", "oral-answer"),
        _r("h1", "2020-03-01", "Health Information Bill"),
        _r("h2", "2020-03-01", "Health Insurance Bill"),
    ])
    assert [r.link_id for r in catalogue.exact("Economic Recovery").reports] == ["t"]
    assert catalogue.exact("health").reports == ()


def test_get_returns_the_first_row_of_a_link_id_and_none_for_the_unknown() -> None:
    catalogue = Catalogue.build([_r("x", "2020-01-01", "One"), _r("x", "2021-01-01", "Two")])
    assert catalogue.get("x").title == "One" and catalogue.get("y") is None


def _pofma() -> list[IndexedReport]:
    title = "Protection from Online Falsehoods and Manipulation Bill"
    return [
        _r("bill-intro-363", "2019-04-01", title, "bill-intro"),
        _r("bill-364", "2019-05-07", title),
        _r("bill-365", "2019-05-07", title),
        _r("bill-366", "2019-05-08", title),
        _r("bill-367", "2019-05-08", title),
    ]


def test_a_slug_names_a_title_a_title_less_its_bill_or_a_parent() -> None:
    catalogue = Catalogue.build([
        _r("a", "2010-01-01", "Penal Code (Amendment) Bill"),
        _r("b", "2019-01-01", "Penal Code (Miscellaneous Amendments) Bill"),
        _r("c", "2004-10-19", "COMPETITION BILL,COMPETITION BILL"),
        _r("d", "2021-01-01", "Competition (Amendment) Bill"),
        _r("q", "2021-01-01", "Penal Code", "oral-answer"),
    ])
    assert catalogue.bill("competition-bill").title == "COMPETITION BILL"
    assert catalogue.bill("competition").title == "COMPETITION BILL"
    parent = catalogue.bill("penal-code")
    assert parent.title == "Penal Code"
    assert {r.link_id for r in parent.ranked} == {"a", "b"}
    assert [e.title for e in parent.related] == [
        "Penal Code (Amendment) Bill", "Penal Code (Miscellaneous Amendments) Bill"]
    assert catalogue.bill("nothing-here") is None
    assert catalogue.bill_slug("PENAL CODE") == "penal-code"
    assert catalogue.bill_slug("Penal Code (Amendment)") == "penal-code-amendment"
    assert catalogue.bill_slug("health") is None


def test_a_title_page_relates_the_other_bills_of_its_parent_name() -> None:
    catalogue = Catalogue.build([
        _r("c", "2004-10-19", "Competition Bill"),
        _r("d", "2021-01-01", "Competition (Amendment) Bill"),
    ])
    page = catalogue.bill("competition-bill")
    assert [(e.title, e.slug, e.count) for e in page.related] == [
        ("Competition (Amendment) Bill", "competition-amendment-bill", 1)]


def test_a_bill_page_ignores_other_report_types_and_repeated_link_ids() -> None:
    catalogue = Catalogue.build([
        _r("x", "2020-01-01", "Foo Bill"),
        _r("x", "2020-01-01", "Foo Bill"),
        _r("w", "2020-01-02", "Foo Bill", "written-answer"),
    ])
    assert [r.link_id for r in catalogue.bill("foo-bill").ranked] == ["x"]


def test_two_bills_with_one_title_in_different_years_are_two_passages() -> None:
    catalogue = Catalogue.build([
        _r("i1", "2009-03-02", "Foo Bill", "bill-intro"),
        _r("b1", "2009-04-01", "Foo Bill"),
        _r("i2", "2015-03-02", "Foo Bill", "bill-intro"),
        _r("b2", "2015-04-01", "Foo Bill"),
    ])
    passages = catalogue.bill("foo-bill").passages
    assert [[r.link_id for r in p.reports] for p in passages] == [["i2", "b2"], ["i1", "b1"]]


def test_the_letter_index_lists_titles_alphabetically_with_their_counts() -> None:
    catalogue = Catalogue.build([
        _r("1", "2020-01-01", "Zoo Bill"), _r("2", "2020-01-02", "Zoo Bill"),
        _r("3", "2020-01-01", "Zebra (Amendment) Bill"),
        _r("4", "2020-01-01", "1946 Loan Bill"),
        _r("5", "2020-01-01", "Zoning", "oral-answer"),
    ])
    assert [(e.title, e.slug, e.count) for e in catalogue.bills_by_letter("z")] == [
        ("Zebra (Amendment) Bill", "zebra-amendment-bill", 1), ("Zoo Bill", "zoo-bill", 2)]
    assert [e.title for e in catalogue.bills_by_letter("1")] == ["1946 Loan Bill"]
    assert catalogue.bills_by_letter("x") == ()


def test_the_pofma_reports_are_one_debate_of_four_across_two_sittings() -> None:
    catalogue = Catalogue.build(_pofma())
    expected = ["bill-364", "bill-365", "bill-366", "bill-367"]
    for link_id in expected:
        assert [r.link_id for r in catalogue.debate_of(link_id)] == expected


def test_a_report_outside_any_debate_has_none() -> None:
    catalogue = Catalogue.build(_pofma() + [
        _r("bill-900", "2019-09-01", "Lonely Bill"),
        _r("bill-901", "2019-09-02", "Lonely Bill", "bill-intro"),
        _r("bill-902", "2019-09-03", "Lonely Bill (Amendment) Bill", "oral-answer"),
        _r("bill-910", "2019-09-01", "Gap Bill"),
        _r("bill-911", "2019-09-05", "Gap Bill"),
    ])
    assert catalogue.debate_of("bill-intro-363") == ()
    for link_id in ("bill-900", "bill-901", "bill-902", "bill-910", "bill-911", "unknown"):
        assert catalogue.debate_of(link_id) == (), link_id


def test_old_first_and_second_readings_a_day_apart_are_not_one_debate() -> None:
    catalogue = Catalogue.build([
        _r("006_19890124_S0002_T0001", "1989-01-24", "INTERNAL SECURITY (AMENDMENT) BILL"),
        _r("006_19890125_S0002_T0003", "1989-01-25", "INTERNAL SECURITY (AMENDMENT) BILL"),
    ])
    assert catalogue.debate_of("006_19890125_S0002_T0003") == ()
