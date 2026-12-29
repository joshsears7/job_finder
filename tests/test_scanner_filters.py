import os

import pytest


@pytest.fixture
def b():
    # Importing the scanner sets HF_HUB_OFFLINE and other env defaults; at collection time that
    # leaked into every later test and broke model downloads on CI (no local model cache there).
    saved = dict(os.environ)
    import background_scanner

    yield background_scanner
    os.environ.clear()
    os.environ.update(saved)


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
def test_german_market_titles_are_caught(b, title):
    assert b._DACH_TITLE.search(title)


@pytest.mark.parametrize(
    "title",
    ["Marketing Analyst", "Sales Development Representative (SDR)", "B2B Marketing Associate"],
)
def test_ordinary_titles_pass(b, title):
    assert not b._DACH_TITLE.search(title)


@pytest.mark.parametrize(
    "loc,names,hit",
    [
        ("indianapolis, in", ["india"], False),
        ("milwaukee, wi", ["uk"], False),
        ("bangalore, india", ["india"], True),
        ("london, uk", ["uk"], True),
        ("remote - us", ["us"], True),
        ("austin, tx", ["us"], False),
    ],
)
def test_places_match_whole_words(b, loc, names, hit):
    assert b._has_place(loc, names) is hit
