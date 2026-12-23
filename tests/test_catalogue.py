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
