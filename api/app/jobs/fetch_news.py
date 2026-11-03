"""Fetch official Lorcana news into news_items (daily CronJob, runs before the
brief so fresh items land in the morning push).

Every source is now an RSS/Atom feed parsed with regexes — no headless
browser, no markup scraping. disneylorcana.com (Ravensburger) used to be a Nuxt
site whose news grid we regexed; on 2026-11-02 it moved to WordPress, the grid
markup and the /en-US/news_* URLs vanished, and the parser went to 0 items. Its
WordPress feed (/en/feed/) is the supported replacement — machine-generated and
far less likely to move under us. Add further official channels to SOURCES as
they appear.
Refetching is idempotent: url is the identity, title/summary refresh in place,
first_seen_at is set once and marks an item "new" for the next brief.

Enrichment: items whose title/summary matches SIGNAL_RE (rotation, banlist,
errata, release notes) are tagged signal='rules' and their article body is
fetched once. A Lorcast sets-diff also surfaces brand-new sets as synthetic
signal='new-set' items ("run the seed job") — keyword-free and reliable."""
import html as htmllib
import re
import time
from email.utils import parsedate_to_datetime

import httpx

from .. import db
from . import lorcast

UA = "Mozilla/5.0 (X11; Linux x86_64) lorcana-collection/1.0 (personal news digest)"

# "Update to Core Constructed Format and [Format Coconut]" / "Bans a Card from
# Competitive Play" (2026-11-03, My Adventure Book) matched none of the original
# terms: the title puts "update" BEFORE "format", and a ban announcement says
# "bans a card", never "banlist". Both shapes are covered now.
SIGNAL_RE = re.compile(
    r"rotation|ban\s?list|\bban(?:s|ned|ning)?\b|errat|release notes"
    r"|rules (?:update|change|clarif)|format (?:update|change)"
    r"|update to [^.\n]{0,40}format|no longer legal", re.I)

# ComicBook.com's WordPress tag feed (RSS 2.0). The tag already scopes to
# Lorcana, but title/categories are guarded anyway in case the URL is ever
# pointed at a broader category. Parsed with regexes like everything else
# here — the feed is machine-generated XML, stable enough for that.
_RSS_ITEM = re.compile(r"<item>(.*?)</item>", re.S)
_RSS_CATEGORY = re.compile(r"<category><!\[CDATA\[(.*?)\]\]></category>")
_CDATA = re.compile(r"^<!\[CDATA\[(.*)\]\]>$", re.S)


def _rss_field(block: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", block, re.S)
    if not m:
        return None
    v = m.group(1).strip()
    cd = _CDATA.match(v)
    if cd:
        v = cd.group(1)
    return htmllib.unescape(v).strip() or None


def make_rss_parser(source: str, category: str, guard: bool = True,
                    url_contains: str | None = None):
    """Generic WordPress/RSS item parser. guard=True keeps only items whose
    title+categories mention Lorcana — REQUIRED for mixed/polluted feeds
    (comicbook is a shared tag feed; lorcana.gg's feed carries off-topic
    sponsored spam). guard=False for single-topic sites whose headlines
    routinely omit the word (lorcanaplayer: "Attack of the Vine! ...").

    url_contains keeps only items whose link holds that path fragment — the
    official site's one feed carries every post type, and news_items is for
    news (the old grid parser got this for free by matching /news_* hrefs)."""
    def parse(feed: str) -> list[dict]:
        items, seen = [], set()
        for m in _RSS_ITEM.finditer(feed):
            b = m.group(1)
            title, link = _rss_field(b, "title"), _rss_field(b, "link")
            if not title or not link:
                continue
            # Canonical URL is the dedup identity: strip query strings
            # ("?share=..." etc.) so refetches upsert instead of duplicating.
            url = link.split("?", 1)[0]
            if url in seen:
                continue
            if url_contains and url_contains not in url:
                continue
            cats = [htmllib.unescape(c).strip() for c in _RSS_CATEGORY.findall(b)]
            if guard and "lorcana" not in " ".join([title] + cats).lower():
                continue
            seen.add(url)
            published = None
            pd = _rss_field(b, "pubDate")
            if pd:
                try:
                    published = parsedate_to_datetime(pd).date()
                except (TypeError, ValueError):
                    pass
            desc = _rss_field(b, "description") or ""
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", htmllib.unescape(desc)).strip()[:400] or None
            items.append({
                # category is the user-visible label on the brief; source is
                # the DB identifier (matches 'disneylorcana'/'lorcast' style).
                "source": source, "url": url, "title": title,
                "category": category, "summary": desc,
                "image_url": None, "published_at": published,
            })
        return items
    return parse


# kept as named functions: the in-image fixture tests import them
parse_comicbook = make_rss_parser("comicbook", "ComicBook.com", guard=True)
# The official feed: guard=False (every post is on-topic, and headlines like
# "A Coco Themed Deck" never say "Lorcana"), url_contains="/news/" so product
# and resource posts in the same feed stay out of news_items. One flat
# "Official" label replaces the old per-item site sections (News, Events,
# Gameplay, ...) — WordPress exposes free-form tags there instead, and the
# brief only ever prints the label in brackets.
parse_disneylorcana = make_rss_parser("disneylorcana", "Official", guard=False,
                                      url_contains="/news/")


SOURCES = [
    # /en/feed/ is the WordPress feed for the English site (the narrower
    # /en/news/feed/ is served empty). The pre-2026-11-02 grid URL,
    # www.disneylorcana.com/en-US/news, now 301s here.
    ("disneylorcana", "https://disneylorcana.com/en/feed/", parse_disneylorcana),
    ("comicbook", "https://comicbook.com/tag/disney-lorcana/feed/", parse_comicbook),
    # Hobby editorial (added 2026-09-16 after a quiet fortnight showed the
    # official+comicbook pair misses spoiler-season coverage). Same removal
    # rule as always: a source that 403s gets removed, never worked around.
    ("lorcanaplayer", "https://lorcanaplayer.com/feed/",
     make_rss_parser("lorcanaplayer", "Lorcana Player", guard=False)),
    # guard=True is load-bearing here: lorcana.gg's feed carries off-topic
    # sponsored posts (observed 2026-09-16: casino spam) — only items whose
    # title/categories mention Lorcana pass.
    ("lorcanagg", "https://lorcana.gg/feed/",
     make_rss_parser("lorcanagg", "Lorcana.gg", guard=True)),
]


def extract_article(page: str, cap: int = 12000) -> str:
    """Readable text from an article page: paragraph/heading/list elements,
    skipping the nav blob (first block that reads like a sentence starts the
    article) and the © footer."""
    page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
    blocks = []
    for raw in re.findall(r"<(?:p|h2|h3|li)[^>]*>(.*?)</(?:p|h2|h3|li)>", page, flags=re.S):
        t = re.sub(r"<[^>]+>", "", raw)
        t = re.sub(r"\s+", " ", htmllib.unescape(t)).strip()
        if t:
            blocks.append(t)
    start = 0
    for i, t in enumerate(blocks):
        if len(t) > 60 and t.rstrip('"”’') .endswith((".", "!", "?", ")")):
            start = i
            break
    body = []
    for t in blocks[start:]:
        if t.startswith("© Disney") or t.startswith("Privacy Policy"):
            break
        body.append(t)
    return "\n".join(body)[:cap]


def enrich_signal_items() -> int:
    """Tag rules-signal items and fetch their article body once."""
    rows = db.query(
        """SELECT id, url, title, coalesce(summary,'') AS summary FROM news_items
           WHERE source='disneylorcana' AND body IS NULL""")
    enriched = 0
    for r in rows:
        if not SIGNAL_RE.search(f"{r['title']} {r['summary']}"):
            continue
        time.sleep(1.0)  # politeness between article fetches
        try:
            resp = httpx.get(r["url"], headers={"User-Agent": UA},
                             timeout=30, follow_redirects=True)
            resp.raise_for_status()
            body = extract_article(resp.text)
        except httpx.HTTPError as e:
            print(f"  signal item {r['id']}: body fetch failed ({e}); will retry next run")
            continue
        db.execute("UPDATE news_items SET signal='rules', body=%s WHERE id=%s",
                   (body, r["id"]))
        enriched += 1
        print(f"  ⚠ rules-signal: {r['title']} ({len(body)} chars captured)")
    return enriched


def detect_new_sets() -> int:
    """Diff Lorcast's set list against ours; surface unknown sets as synthetic
    news items so the brief says 'run the seed job'."""
    known = {r["code"] for r in db.query("SELECT code FROM sets")}
    found = 0
    with httpx.Client() as client:
        sets = lorcast.fetch_sets(client)
    for s in sets:
        if s["code"] in known:
            continue
        row = db.query_one(
            """INSERT INTO news_items (source, url, title, category, summary,
                                       published_at, signal)
               VALUES ('lorcast', %s, %s, 'New set', %s, %s, 'new-set')
               ON CONFLICT (url) DO NOTHING RETURNING id""",
            (f"https://lorcast.com/sets/{s['code']}",
             f"New set on Lorcast: {s['name']} ({s['code']})",
             "Not yet in the local catalog — run the seed job "
             "(kubectl apply -f deploy/jobs/seed-job.yaml).",
             s.get("released_at")))
        if row:
            found += 1
            print(f"  ⚠ new set detected: {s['name']} ({s['code']})")
    return found


def run() -> None:
    db.pool.open()
    total, new = 0, 0
    failures = []
    for name, url, parse in SOURCES:
        # Each source is isolated. Raising mid-loop used to abandon every
        # source after the broken one: when disneylorcana (first in the list)
        # died on 2026-11-02, comicbook, lorcanaplayer and lorcanagg stopped
        # being fetched too, so the brief lost ALL news, not a quarter of it.
        # Failures are collected and re-raised at the end — the CronJob still
        # goes red, but the sources that work still land.
        try:
            r = httpx.get(url, headers={"User-Agent": UA}, timeout=30,
                          follow_redirects=True)
            r.raise_for_status()
            items = parse(r.text)
            if not items:
                # Parser found nothing on a 200 page — almost certainly a site
                # redesign broke the regexes; fail loudly rather than log success.
                raise RuntimeError(f"0 items parsed from {url}")
        except (httpx.HTTPError, RuntimeError) as e:
            print(f"!! {name}: {e}")
            failures.append(f"{name}: {e}")
            continue
        with db.pool.connection() as conn:
            for it in items:
                row = conn.execute(
                    """INSERT INTO news_items
                         (source, url, title, category, summary, image_url, published_at)
                       VALUES (%(source)s, %(url)s, %(title)s, %(category)s,
                               %(summary)s, %(image_url)s, %(published_at)s)
                       ON CONFLICT (url) DO UPDATE SET
                         title=EXCLUDED.title, category=EXCLUDED.category,
                         summary=EXCLUDED.summary, image_url=EXCLUDED.image_url,
                         published_at=COALESCE(EXCLUDED.published_at, news_items.published_at)
                       RETURNING (xmax = 0) AS inserted""", it).fetchone()
                new += bool(row["inserted"])
            conn.commit()
        total += len(items)
        print(f"{name}: {len(items)} items on page")
    enriched = enrich_signal_items()
    new_sets = detect_new_sets()
    print(f"news fetch done: {total} items seen, {new} new, "
          f"{enriched} rules bodies captured, {new_sets} new sets detected")
    if failures:
        raise RuntimeError(f"{len(failures)} source(s) failed — "
                           + "; ".join(failures))


if __name__ == "__main__":
    run()
