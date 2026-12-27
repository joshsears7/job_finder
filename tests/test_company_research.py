from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

import company_research as cr


@pytest.fixture(autouse=True)
def _fresh_cache():
    cr._cache.clear()
    yield
    cr._cache.clear()


def _rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>https://n.example/{i}</link>"
        f"<pubDate>{format_datetime(d)}</pubDate><source url='x'>Wire</source></item>"
        for i, (t, d) in enumerate(items)
    )
    return f"<rss><channel>{body}</channel></rss>"


def test_news_parses_plain_titles_newest_first_and_drops_old(monkeypatch):
    now = datetime.now(UTC)
    xml = _rss(
        [
            ("Older story &amp; more - Wire", now - timedelta(days=30)),
            ("Ancient story - Wire", now - timedelta(days=800)),
            ("<![CDATA[Newest story]]> - Wire", now - timedelta(days=1)),
        ]
    )
    monkeypatch.setattr(
        cr.requests, "get", lambda *a, **k: SimpleNamespace(text=xml, raise_for_status=lambda: None)
    )
    titles = [a["title"] for a in cr.fetch_company_news("Acme")]
    assert titles == ["Newest story", "Older story & more"]


def test_hiring_comes_from_the_company_careers_feed(monkeypatch):
    import job_fetcher

    monkeypatch.setattr(job_fetcher, "resolve_board", lambda c: ("greenhouse", "acme"))
    monkeypatch.setattr(
        job_fetcher,
        "_board_jobs",
        lambda kind, slug: [
            {"title": t} for t in ["Marketing Analyst", "Account Executive", "Engineer"]
        ],
    )
    h = cr.fetch_hiring_velocity("Acme", "Marketing Analyst")
    assert h["open_roles"] == 3 and h["matching_roles"] == ["Marketing Analyst"]
    assert h["source"] == "Greenhouse careers page"


def test_hiring_unknown_when_no_board(monkeypatch):
    import job_fetcher

    monkeypatch.setattr(job_fetcher, "resolve_board", lambda c: None)
    assert cr.fetch_hiring_velocity("Nobody Inc") == {}
