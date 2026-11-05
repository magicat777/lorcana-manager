"""Core Constructed legality as SQL — the one definition of "is this legal".

It lives here, not in a router, because both routers and services ask the
question: routers/cards, routers/decks, routers/market, routers/stats,
routers/matchlog and services/brief all build their legality from these.
"""

def core_legal_sql(set_alias: str = "s", card_alias: str = "c") -> str:
    """EFFECTIVE Core Constructed legality for one card: its set is in the Core
    rotation (sets.core_legal, migration 009) AND the card is not on the Core
    ban list (banned_cards, migration 046).

    Everything that asks "is this legal" reads this, so a ban is enforced in
    the deck validator, the ?core= filters, the deck-builder search, export,
    the want list and the stats pages from one definition. It is deliberately
    folded into the existing core_legal flag rather than exposed as a separate
    'banned' flag: a caller that has never heard of bans still gets the safe
    answer (illegal), where a parallel flag would let every site that forgot
    to check it treat a banned card as playable."""
    return (f"({set_alias}.core_legal AND NOT EXISTS "
            f"(SELECT 1 FROM banned_cards bl WHERE bl.card_id = {card_alias}.id "
            f"AND bl.format = 'core'))")


def core_ban_cols_sql(card_alias: str = "c") -> str:
    """Why a card is illegal, for callers that have to say it out loud: NULL
    unless the card is Core-banned. core_legal_sql() alone cannot distinguish a
    ban from a set rotation, and "(set 13 rotated)" is a wrong explanation for
    a card whose set is still in Core."""
    return (f"(SELECT bl.banned_on FROM banned_cards bl "
            f"WHERE bl.card_id = {card_alias}.id AND bl.format = 'core')"
            f" AS core_banned_on,\n"
            f"  (SELECT bl.note FROM banned_cards bl "
            f"WHERE bl.card_id = {card_alias}.id AND bl.format = 'core')"
            f" AS core_ban_note")
