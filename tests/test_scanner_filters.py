import pytest

import background_scanner as b


@pytest.mark.parametrize(
    "title",
    [
        "Werkstudent Marketing - Grafikdesign (gn)",
        "Business Development/ Operations Werkstudent w/m/d",
        "Marketing Manager (m/w/d)",
        "Pflichtpraktikum Marketing & Sales Startup",
        "People Operations Working Student",
    ],
)
def test_german_market_titles_are_caught(title):
    assert b._DACH_TITLE.search(title)


@pytest.mark.parametrize(
    "title",
    ["Marketing Analyst", "Sales Development Representative (SDR)", "B2B Marketing Associate"],
)
def test_ordinary_titles_pass(title):
    assert not b._DACH_TITLE.search(title)
