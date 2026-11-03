"""Parser tests for the RSS news sources — no network, fixtures only.

Runnable anywhere the app package imports (in-pod:
`kubectl -n lorcana exec deploy/lorcana-api -- python -m app.tests.test_fetch_news`).
Each fixture is a trimmed copy of a real feed plus synthetic items for the
edge cases. comicbook: two genuine items (including the 2026-08-26 D23
article), HTML entities in titles, canonical-URL dedup across share params,
and the non-Lorcana guard. disneylorcana: three genuine items off the
WordPress feed that replaced the scraped news grid on 2026-11-02 (among them
the My Adventure Book ban post, which must trip SIGNAL_RE) plus a product-page
item the url_contains guard has to drop."""
import datetime
from pathlib import Path

from ..jobs.fetch_news import SIGNAL_RE, parse_comicbook, parse_disneylorcana

FIXTURES = Path(__file__).parent / "fixtures"


def check_comicbook() -> int:
    items = parse_comicbook((FIXTURES / "comicbook_feed.xml").read_text())
    by_url = {i["url"]: i for i in items}

    # Real item: the D23 digital-client article that motivated the source.
    d23 = by_url[
        "https://comicbook.com/gaming/news/disney-lorcana-reveals-update-fans-have-been-waiting-for-since-launch/"]
    assert d23["title"] == "Disney Lorcana Reveals Update Fans Have Been Waiting For Since Launch"
    assert d23["published_at"] == datetime.date(2026, 8, 26)
    assert d23["source"] == "comicbook" and d23["category"] == "ComicBook.com"
    assert d23["summary"] and "D23" in d23["summary"]

    # HTML entities in the title decode; the share/utm query is stripped.
    ent = by_url["https://comicbook.com/gaming/news/entity-test-article/"]
    assert ent["title"] == 'Lorcana’s "Winterspell" & Friends & More', ent["title"]
    assert ent["summary"] == "Entities & markup galore — test."

    # Same canonical URL fetched twice (different share params) → one item,
    # first occurrence wins.
    assert sum(1 for i in items if i["url"].endswith("/entity-test-article/")) == 1
    assert ent["published_at"] == datetime.date(2026, 8, 24)

    # Non-Lorcana item is guarded out even though it's in the feed.
    assert not any("unrelated-article" in u for u in by_url), "guard failed"

    return len(items)


def check_disneylorcana() -> int:
    items = parse_disneylorcana((FIXTURES / "disneylorcana_feed.xml").read_text())
    by_url = {i["url"]: i for i in items}

    ban = by_url["https://disneylorcana.com/en/news/2026/11/"
                 "update-to-core-constructed-format-and-format-coconut/"]
    assert ban["title"] == "Update to Core Constructed Format and [Format Coconut]"
    assert ban["published_at"] == datetime.date(2026, 11, 3)
    assert ban["source"] == "disneylorcana" and ban["category"] == "Official"
    # The whole point of the source: a ban has to reach the brief as a
    # rules signal, off title+summary alone (the body is fetched later).
    assert SIGNAL_RE.search(f"{ban['title']} {ban['summary']}"), "ban post missed by SIGNAL_RE"

    # Headline with no "Lorcana" in it survives — the official feed runs guard=False.
    assert by_url["https://disneylorcana.com/en/news/2026/11/hyperia-city-survey/"]["title"] \
        == "Hyperia City Survey"

    # Release notes keep tripping the signal, as they did on the old grid parser.
    notes = next(i for i in items if "set-release-notes" in i["url"])
    assert SIGNAL_RE.search(notes["title"])

    # Non-news post in the same feed is dropped by url_contains="/news/".
    assert not any("/product/" in u for u in by_url), "url_contains guard failed"
    assert len(items) == 3, items

    return len(items)


def main() -> None:
    n = check_comicbook() + check_disneylorcana()
    print(f"OK — {n} items parsed across 2 feeds, all assertions pass")


if __name__ == "__main__":
    main()
