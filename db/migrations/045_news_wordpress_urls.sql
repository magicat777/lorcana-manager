-- disneylorcana.com moved from Nuxt to WordPress on 2026-11-02 and every
-- article URL changed shape:
--   old  https://www.disneylorcana.com/en-US/news_/2026_/10_/hyperia-city-coco-themed-deck
--   new  https://disneylorcana.com/en/news/2026/10/hyperia-city-coco-themed-deck/
-- url is the identity in news_items, so the re-pointed fetcher re-inserts the
-- same articles under their new URLs: duplicate rows in the archive, and a
-- brief that announces nine months-old articles as "new since yesterday"
-- (first_seen_at is set once, on insert).
--
-- Collapse each pair onto the new row, keeping the OLDEST first_seen_at plus
-- any enrichment (body/signal) the old row had earned. Slugs don't always
-- match across the move ("hyperia-city-set-release-notes" became
-- "disney-lorcana-tcg-set-release-notes-hyperia-city"), and neither does
-- punctuation or case ("TIMELESS TALES AND TOTALLY-ROCKIN' TUNES" vs
-- "TiMELESS tALES AND tOTALLY rOCKIN' tUNES"), so the join is on the title
-- stripped to alphanumerics. Scoped to this one old→new URL shape, so it
-- cannot collapse two genuinely distinct articles that share a title.
--
-- Re-runnable: once the old rows are gone both statements match nothing.

UPDATE news_items n
   SET first_seen_at = LEAST(n.first_seen_at, o.first_seen_at),
       body          = COALESCE(n.body, o.body),
       signal        = COALESCE(n.signal, o.signal),
       image_url     = COALESCE(n.image_url, o.image_url),
       published_at  = COALESCE(n.published_at, o.published_at)
  FROM news_items o
 WHERE o.source = 'disneylorcana'
   AND n.source = 'disneylorcana'
   AND o.url LIKE 'https://www.disneylorcana.com/en-US/news%'
   AND n.url LIKE 'https://disneylorcana.com/en/news/%'
   AND lower(regexp_replace(n.title, '[^a-zA-Z0-9]', '', 'g'))
     = lower(regexp_replace(o.title, '[^a-zA-Z0-9]', '', 'g'));

DELETE FROM news_items o
 WHERE o.source = 'disneylorcana'
   AND o.url LIKE 'https://www.disneylorcana.com/en-US/news%'
   AND EXISTS (
     SELECT 1 FROM news_items n
      WHERE n.source = 'disneylorcana'
        AND n.url LIKE 'https://disneylorcana.com/en/news/%'
        AND lower(regexp_replace(n.title, '[^a-zA-Z0-9]', '', 'g'))
          = lower(regexp_replace(o.title, '[^a-zA-Z0-9]', '', 'g')));
