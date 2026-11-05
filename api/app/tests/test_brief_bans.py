"""Tests for the brief's ban callout — no network, no database.

Runnable anywhere the app package imports (in-pod:
`kubectl -n lorcana exec deploy/lorcana-api -- python -m app.tests.test_brief_bans`).

render_text is pure, so only the rendering is covered here; the query that
fills `bans` (ownership, sleeved-in, the BAN_NEW_DAYS fade) is SQL and is
exercised against the real schema instead. The distinction under test is the
one that matters to the reader: a sleeved ban is a task ("pull it"), loose
copies are just dead stock.
"""
from ..services.brief import BAN_NEW_DAYS, render_text

BASE = {
    "today": {"weekday": "thursday", "date": "2026-11-05"},
    "tonight": [], "week_schedule": [], "rotation": None, "news": [],
    "last_event": None, "meta_last5": [], "sim_lab": [], "deck_watch": [],
    "allocation_conflicts": [], "price_movers": [], "market": {},
    "collection": {"unique_owned": 1, "total_copies": 3, "value": "1.00"},
}
LOOSE = {"full_name": "My Adventure Book", "set_code": "13",
         "collector_number": "106", "banned_on": "2026-11-03",
         "note": "Too much consistency", "owned": 3, "sleeved_in": [],
         "is_new": True}


def ban_lines(bans: list[dict]) -> list[str]:
    return [ln for ln in render_text({**BASE, "bans": bans}).splitlines()
            if "BANNED" in ln]


def main() -> None:
    # Loose copies: named, dated, and explicitly NOT a deck problem.
    (line,) = ban_lines([LOOSE])
    assert "My Adventure Book" in line and "13·106" in line
    assert "2026-11-03" in line and "own 3" in line
    assert "not sleeved" in line, line
    assert "Pull it" not in line, line

    # Sleeved: names every built deck holding it, and gives the instruction.
    sleeved = {**LOOSE, "sleeved_in": ["Elinor - Amber/Emerald", "Kevin Toolbox"]}
    (line,) = ban_lines([sleeved])
    assert "Elinor - Amber/Emerald" in line and "Kevin Toolbox" in line
    assert "Pull it before you play that deck." in line, line
    assert "not sleeved" not in line, line

    # A card you don't own at all still reads correctly (sleeved from a deck
    # whose copies were never recorded) — never "own 0".
    (line,) = ban_lines([{**LOOSE, "owned": 0, "note": None}])
    assert "own none" in line and "own 0" not in line, line
    # note is optional: no trailing em dash with nothing after it
    assert not line.rstrip().endswith("—"), line

    # One line per ban, order preserved (the query puts sleeved first).
    assert len(ban_lines([sleeved, LOOSE])) == 2

    # No bans, and a payload predating the feature, both stay silent.
    assert ban_lines([]) == []
    assert "BANNED" not in render_text(BASE)

    assert BAN_NEW_DAYS == 30

    print("OK — brief ban callout verified in 7 scenarios")


if __name__ == "__main__":
    main()
