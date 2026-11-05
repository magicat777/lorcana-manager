"""Tests for _validate's ban check — no network, no database.

Runnable anywhere the app package imports (in-pod:
`kubectl -n lorcana exec deploy/lorcana-api -- python -m app.tests.test_deck_validate`).

A Core-banned card is a HARD block: the ban has to reach `validation`, which
is what strict-mode writes refuse and what the deck page prints in red.
Banned-ness arrives on the card rows as core_banned_on (api
cards.core_ban_cols_sql) — these rows are shaped like the ones _deck_row and
import_deck build.
"""
from ..routers.decks import _validate


def card(name: str, qty: int = 4, ink: str = "Amber", **extra) -> dict:
    row = {"full_name": name, "qty": qty, "ink": ink, "inks": [ink],
           "type": ["Character"], "classifications": [], "core_banned_on": None}
    row.update(extra)
    return row


def legal_60() -> list[dict]:
    """15 distinct names x 4 copies, one ink — passes every other rule."""
    return [card(f"Filler {i}") for i in range(15)]


def main() -> None:
    # Baseline: the shape of deck used below is otherwise clean.
    assert _validate(legal_60()) == [], _validate(legal_60())

    # One banned card, deck otherwise perfect -> a warning naming it.
    deck = legal_60()[:-1] + [card("My Adventure Book", core_banned_on="2026-11-03")]
    warnings = _validate(deck)
    assert len(warnings) == 1, warnings
    assert "My Adventure Book" in warnings[0]
    assert "banned in Core Constructed" in warnings[0]
    assert "2026-11-03" in warnings[0]

    # The ban is listed BEFORE the counting rules: a 61-card deck holding a
    # banned card has to lead with the ban.
    deck = legal_60() + [card("One Too Many", qty=1)]
    deck[0] = card(deck[0]["full_name"], core_banned_on="2026-11-03")
    warnings = _validate(deck)
    assert "banned" in warnings[0], warnings
    assert any("exactly 60" in w for w in warnings), warnings

    # Two banned names are both reported, alphabetically.
    deck = legal_60()[:-2] + [card("Bravo", core_banned_on="2026-11-03"),
                              card("Alpha", core_banned_on="2026-11-03")]
    warnings = [w for w in _validate(deck) if "banned" in w]
    assert len(warnings) == 2, warnings
    assert "Alpha" in warnings[0] and "Bravo" in warnings[1], warnings

    # Sealed decks play what the packs gave them — no Core ban check.
    sealed = [card(f"Filler {i}") for i in range(10)]
    sealed[0] = card(sealed[0]["full_name"], core_banned_on="2026-11-03")
    assert _validate(sealed, "sealed") == [], _validate(sealed, "sealed")

    # A row that never learned about bans (no key at all) must not crash.
    rows = [{k: v for k, v in c.items() if k != "core_banned_on"} for c in legal_60()]
    assert _validate(rows) == []

    print("OK — ban hard-block verified in 6 scenarios")


if __name__ == "__main__":
    main()
