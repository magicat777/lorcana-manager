-- Per-CARD legality. Until now legality was purely set-level
-- (sets.core_legal, migration 009): a card was legal iff its set was in the
-- Core rotation. On 2026-11-03 Ravensburger banned My Adventure Book from Core
-- Constructed, which that model cannot express at all.
--
-- Lorcast is no help: both our stored cards.legalities and the live API still
-- read {"core": "legal"} for the banned card (checked 2026-11-05), the same
-- staleness migration 009 was written to work around. So bans are local truth,
-- hand-seeded here the way the core_legal range is.
CREATE TABLE IF NOT EXISTS banned_cards (
  card_id    text NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
  -- 'core' is the only format the app enforces; the others are recorded so the
  -- list is complete and a future format check has somewhere to read from.
  format     text NOT NULL DEFAULT 'core',   -- core | infinity | coconut
  banned_on  date NOT NULL,
  source_url text,
  note       text,
  PRIMARY KEY (card_id, format)
);

-- Seeds match on full_name rather than card id: a ban applies to the CARD, so
-- every printing of that name is banned, including any reprint or promo seeded
-- later. Migrations are re-run on each apply.sh, so a printing that appears
-- after today picks up its ban row on the next run.
INSERT INTO banned_cards (card_id, format, banned_on, source_url, note)
SELECT c.id, 'core', DATE '2026-11-03',
       'https://disneylorcana.com/en/news/2026/11/update-to-core-constructed-format-and-format-coconut/',
       'Too much consistency for decks playing few or no characters'
  FROM cards c WHERE c.full_name = 'My Adventure Book'
ON CONFLICT (card_id, format) DO NOTHING;

-- Not Core-enforced (set 2 and set 6 have both rotated out of Core anyway),
-- recorded so the ban list in the system matches the published one.
INSERT INTO banned_cards (card_id, format, banned_on, source_url, note)
SELECT c.id, 'infinity', DATE '2026-11-03',
       'https://disneylorcana.com/en/news/2026/11/update-to-core-constructed-format-and-format-coconut/',
       'Banned in Infinity Constructed'
  FROM cards c WHERE c.full_name = 'Hiram Flaversham - Toymaker'
ON CONFLICT (card_id, format) DO NOTHING;

INSERT INTO banned_cards (card_id, format, banned_on, source_url, note)
SELECT c.id, 'coconut', DATE '2026-11-03',
       'https://disneylorcana.com/en/news/2026/11/update-to-core-constructed-format-and-format-coconut/',
       'Banned in the [Format Coconut] beta test'
  FROM cards c WHERE c.full_name = 'Bend to My Will'
ON CONFLICT (card_id, format) DO NOTHING;
