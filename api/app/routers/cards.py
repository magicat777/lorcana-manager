from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import db
from ..legality import core_ban_cols_sql, core_legal_sql
from ..services.matching import norm_number

router = APIRouter()


def slabbed_count_sql(col: str) -> str:
    """Copies of `col` in the grading pipeline and OUT of the player pool.
    One definition — cards.py and decks.py both build availability from it."""
    return ("COALESCE((SELECT count(*) FROM graded_copies g WHERE g.card_id = "
            f"{col} AND g.status IN ('submitted','graded')), 0)")


def group_avail_sql(cards_alias: str) -> dict:
    """Buildability counts across a card's PRINTING GROUP — the base printing
    plus every row whose base_card_id points to it (promos, mig 038): a P4
    Morph is a Morph for the 4-copy rule. Group key both sides:
    COALESCE(base_card_id, id). Display counts elsewhere (grid, card detail
    qty_normal/qty_foil, stats) stay per-printing — collection fidelity.
    `cards_alias` is the cards-table alias of the row being evaluated."""
    key = f"COALESCE({cards_alias}.base_card_id, {cards_alias}.id)"
    return {
        "owned": ("COALESCE((SELECT sum(col2.qty_normal + col2.qty_foil) "
                  "FROM collection col2 JOIN cards cg ON cg.id = col2.card_id "
                  f"WHERE COALESCE(cg.base_card_id, cg.id) = {key}), 0)"),
        "allocated": ("COALESCE((SELECT sum(dc2.qty) FROM deck_cards dc2 "
                      "JOIN decks d2 ON d2.id = dc2.deck_id "
                      "JOIN cards cg ON cg.id = dc2.card_id "
                      f"WHERE COALESCE(cg.base_card_id, cg.id) = {key} "
                      "AND d2.in_use AND d2.format = 'constructed'), 0)"),
        # same, excluding one deck (deck-detail's "allocated elsewhere")
        "allocated_excl": ("COALESCE((SELECT sum(dc2.qty) FROM deck_cards dc2 "
                           "JOIN decks d2 ON d2.id = dc2.deck_id "
                           "JOIN cards cg ON cg.id = dc2.card_id "
                           f"WHERE COALESCE(cg.base_card_id, cg.id) = {key} "
                           "AND d2.in_use AND d2.format = 'constructed' "
                           "AND d2.id <> {excl}), 0)"),
        "slabbed": ("COALESCE((SELECT count(*) FROM graded_copies g "
                    "JOIN cards cg ON cg.id = g.card_id "
                    f"WHERE COALESCE(cg.base_card_id, cg.id) = {key} "
                    "AND g.status IN ('submitted','graded')), 0)"),
    }


def find_card_printings(name: str) -> list[dict]:
    """All printings matching a card name, standard rarities first, newest
    first — the single disambiguation heuristic shared by want lists and
    grading (callers decide what to do with multiple hits)."""
    return db.query(
        """SELECT c.id, c.full_name, s.code AS set_code, c.collector_number, c.rarity
           FROM cards c JOIN sets s ON s.id = c.set_id
           WHERE lower(c.full_name) = lower(%s) OR lower(c.name) = lower(%s)
           ORDER BY (c.rarity IN ('Enchanted','Epic','Iconic')),
                    (c.base_card_id IS NOT NULL),
                    s.released_at DESC NULLS LAST""",
        (name.strip(), name.strip()))


CARD_COLS = """c.id, c.set_id, s.code AS set_code, s.name AS set_name,
  {core_legal} AS core_legal, {ban_cols}, c.collector_number,
  c.name, c.version, c.full_name, c.ink, c.inks, c.cost, c.inkwell, c.type, c.classifications,
  c.keywords, c.body_text, c.flavor_text, c.strength, c.willpower, c.lore, c.move_cost,
  c.rarity, c.image_small, c.image_normal, c.image_large, c.price_usd, c.price_usd_foil,
  c.base_card_id,
  (SELECT s2.code || '/' || b.collector_number FROM cards b
     JOIN sets s2 ON s2.id = b.set_id WHERE b.id = c.base_card_id) AS promo_of,
  COALESCE(col.qty_normal, 0) AS qty_normal, COALESCE(col.qty_foil, 0) AS qty_foil,
  COALESCE((SELECT sum(dc.qty) FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
            WHERE dc.card_id = c.id AND d.in_use
              AND d.format = 'constructed'), 0) AS qty_in_use,
  {slabbed} AS qty_slabbed,
  (ec.card_id IS NOT NULL) AS sim_playable""".format(
    slabbed=slabbed_count_sql("c.id"), core_legal=core_legal_sql(),
    ban_cols=core_ban_cols_sql())

CARD_FROM = """FROM cards c
  JOIN sets s ON s.id = c.set_id
  LEFT JOIN collection col ON col.card_id = c.id
  LEFT JOIN engine_coverage ec ON ec.card_id = c.id"""


@router.get("/sets")
def list_sets():
    return db.query(
        """SELECT s.id, s.code, s.set_num, s.name, s.released_at,
                  count(c.id) AS card_count
           FROM sets s LEFT JOIN cards c ON c.set_id = s.id
           GROUP BY s.id ORDER BY s.released_at, s.code"""
    )


@router.get("/cards")
def search_cards(
    q: str = "",
    set: str = "",
    ink: str = "",
    ink_mode: str = Query("any", pattern="^(any|legal)$"),
    rarity: str = "",
    type: str = "",
    tags: str = "",
    lore: str = Query("", pattern="^[0-5]?$"),
    owned: str = Query("all", pattern="^(all|owned|missing)$"),
    sim: str = Query("all", pattern="^(all|playable|unplayable)$"),
    core: bool = False,
    sort: str = Query("name", pattern="^(set|name|cost|price)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(60, ge=1, le=100),
):
    where, params = [], []
    if q:
        where.append("(c.full_name ILIKE %s OR c.body_text ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    if set:
        # Comma-separated set codes; card matches ANY of them.
        where.append("s.code = ANY(%s)")
        params.append([s.strip() for s in set.split(",") if s.strip()])
    if ink:
        # Comma-separated inks. Default 'any': a card matches if it carries
        # ANY of them (a dual-ink card matches on either face — && is array
        # overlap). 'legal' is deck-legality: EVERY ink on the card must be
        # among the selected (<@ containment), so an off-pair dual like
        # Sapphire/Emerald drops out of a Sapphire+Steel pool.
        where.append("c.inks <@ %s" if ink_mode == "legal" else "c.inks && %s")
        params.append([i.strip() for i in ink.split(",") if i.strip()])
    if rarity:
        where.append("c.rarity = %s")
        params.append(rarity)
    if type:
        where.append("%s = ANY(c.type)")
        params.append(type)
    if tags:
        # Comma-separated classifications; card must carry ALL of them (@>),
        # so adding tags narrows: Toy + Storyborn = storyborn toys.
        where.append("c.classifications @> %s")
        params.append([t.strip() for t in tags.split(",") if t.strip()])
    if lore != "":
        # Printed lore only — effect-granted lore is rules text, not a column.
        where.append("c.lore = %s")
        params.append(int(lore))
    if core:
        where.append(core_legal_sql())
    if sim == "playable":
        where.append("ec.card_id IS NOT NULL")
    elif sim == "unplayable":
        where.append("ec.card_id IS NULL")
    if owned == "owned":
        where.append("COALESCE(col.qty_normal,0) + COALESCE(col.qty_foil,0) > 0")
    elif owned == "missing":
        where.append("COALESCE(col.qty_normal,0) + COALESCE(col.qty_foil,0) = 0")
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    order = {
        "set": "s.released_at, s.code, NULLIF(regexp_replace(c.collector_number,'\\D','','g'),'')::int NULLS LAST, c.collector_number",
        "name": "c.full_name",
        "cost": "c.cost NULLS LAST, c.full_name",
        "price": "c.price_usd DESC NULLS LAST",
    }[sort]

    total = db.query_one(f"SELECT count(*) AS n {CARD_FROM} {where_sql}", params)["n"]
    rows = db.query(
        f"SELECT {CARD_COLS} {CARD_FROM} {where_sql} ORDER BY {order} LIMIT %s OFFSET %s",
        params + [page_size, (page - 1) * page_size],
    )
    return {"total": total, "page": page, "page_size": page_size, "results": rows}


@router.get("/cards/tags")
def list_tags():
    """All classification tags (Storyborn, Toy, Hunny, …) with card counts —
    feeds the Cards-tab tag filter dropdown."""
    return db.query(
        """SELECT unnest(c.classifications) AS tag, count(*) AS cards
           FROM cards c GROUP BY 1 ORDER BY 1"""
    )


@router.get("/cards/nicknames")
def list_nicknames():
    return db.query(
        """SELECT n.nick, n.note, s.code AS set_code, c.collector_number,
                  c.full_name, c.rarity
           FROM card_nicknames n JOIN cards c ON c.id = n.card_id
           JOIN sets s ON s.id = c.set_id ORDER BY n.nick""")


class NicknameIn(BaseModel):
    set: str
    number: str
    note: str | None = None


@router.put("/cards/nicknames/{nick}")
def put_nickname(nick: str, body: NicknameIn):
    card = db.query_one(
        """SELECT c.id, c.full_name FROM cards c JOIN sets s ON s.id = c.set_id
           WHERE s.code = %s AND c.collector_number = %s""",
        (body.set, norm_number(body.number)))
    if not card:
        raise HTTPException(404, f"no card {body.set}/{body.number}")
    db.execute(
        """INSERT INTO card_nicknames (nick, card_id, note) VALUES (%s, %s, %s)
           ON CONFLICT (nick) DO UPDATE SET card_id = EXCLUDED.card_id,
             note = EXCLUDED.note""",
        (nick.strip().upper(), card["id"], body.note))
    return {"nick": nick.strip().upper(), "full_name": card["full_name"]}


@router.delete("/cards/nicknames/{nick}", status_code=204)
def delete_nickname(nick: str):
    if db.execute("DELETE FROM card_nicknames WHERE nick = %s",
                  (nick.strip().upper(),)) == 0:
        raise HTTPException(404, "no such nickname")


@router.get("/cards/{set_code}/{number}")
def card_detail(set_code: str, number: str):
    row = db.query_one(
        f"""SELECT {CARD_COLS}, c.illustrators, c.legalities, c.released_at, c.prices_updated_at
            {CARD_FROM}
            WHERE s.code = %s AND lower(ltrim(c.collector_number, '0')) = %s""",
        [set_code, norm_number(number)],
    )
    if not row:
        raise HTTPException(404, f"no card {set_code}/{number}")
    row["decks"] = db.query(
        """SELECT d.id, d.name, d.in_use, dc.qty
           FROM deck_cards dc JOIN decks d ON d.id = dc.deck_id
           WHERE dc.card_id = %s ORDER BY d.in_use DESC, d.name""",
        (row["id"],),
    )
    # Slabbed/submitted copies are collector assets, not player assets —
    # they never count toward deck-building availability.
    row["qty_free"] = max(0, row["qty_normal"] + row["qty_foil"]
                          - row["qty_in_use"] - row["qty_slabbed"])
    row["graded"] = db.query(
        """SELECT id, foil, status, grader, cert_id, grade, declared_value,
                  submitted_at, graded_at, notes
           FROM graded_copies WHERE card_id = %s ORDER BY id""", (row["id"],))
    row["price_history"] = db.query(
        """SELECT captured_at, usd, usd_foil, suspect_normal, suspect_foil
           FROM price_history
           WHERE card_id = %s ORDER BY captured_at""",
        (row["id"],),
    )
    # Every other printing of this card in the same set (Enchanted/Epic chase
    # latest ask-side row (TCGplayer median listed ask, jobs/fetch_asks.py);
    # gap = ask sitting well under that source's own market price — the
    # sales-weighted market figure is stale-high, treat momentum with care
    ask = db.query_one(
        """SELECT market_normal, ask_normal, market_foil, ask_foil, fetched_at
           FROM ask_history WHERE card_id = %s
           ORDER BY fetched_at DESC LIMIT 1""", (row["id"],))
    row["ask"] = ask
    row["ask_gap_normal"] = bool(
        ask and ask["ask_normal"] and ask["market_normal"]
        and float(ask["ask_normal"]) < 0.7 * float(ask["market_normal"]))
    row["ask_gap_foil"] = bool(
        ask and ask["ask_foil"] and ask["market_foil"]
        and float(ask["ask_foil"]) < 0.7 * float(ask["market_foil"]))
    rot = db.query_one(
        "SELECT rotation_est FROM sets WHERE id = %s", (row["set_id"],))
    row["rotation_est"] = rot["rotation_est"] if rot else None
    # row["core_legal"] is the EFFECTIVE flag (CARD_COLS): a banned card has no
    # legal weeks left to count down, however long its set has to run.
    row["legal_weeks_left"] = (
        max(0, (rot["rotation_est"] - date.today()).days) // 7
        if rot and row["core_legal"] and rot["rotation_est"] else None)
    # variants above the printed range, or the standard print when viewing a
    # chase card) — the detail page charts their nightly prices alongside the
    # viewed printing's, both directions.
    # Same-set printings (chase variants) PLUS cross-set base-linked rows
    # (mig 038 promos): a promo page shows its base card, a base page its
    # promos — the set code matters now, so it's part of each row.
    row["sibling_printings"] = db.query(
        r"""SELECT c2.id AS card_id, s2.code AS set_code, c2.collector_number,
                  c2.rarity, c2.price_usd, c2.price_usd_foil,
                  COALESCE((SELECT json_agg(json_build_object(
                        'captured_at', ph.captured_at,
                        'usd', ph.usd, 'usd_foil', ph.usd_foil)
                      ORDER BY ph.captured_at)
                    FROM price_history ph WHERE ph.card_id = c2.id),
                    '[]'::json) AS price_history
           FROM cards c2 JOIN sets s2 ON s2.id = c2.set_id
           WHERE c2.id <> %(id)s
             AND ((c2.set_id = %(set_id)s AND c2.full_name = %(full_name)s)
                  OR c2.base_card_id = %(id)s
                  OR c2.id = COALESCE(%(base_id)s::text, ''))
           ORDER BY (s2.set_num IS NULL),
                    NULLIF(regexp_replace(c2.collector_number,'\D','','g'),'')::int NULLS LAST""",
        {"id": row["id"], "set_id": row["set_id"], "full_name": row["full_name"],
         "base_id": row.get("base_card_id")},
    )
    return row


# --- collector grading lifecycle ---------------------------------------------

GRADE_STATUSES = ("raw", "submitted", "graded")


class GradedIn(BaseModel):
    card_id: str = ""
    card: str = ""                     # name lookup alternative
    set_code: str = ""                 # printing-exact alternative (with number)
    number: str = ""
    foil: bool = False
    status: str = "raw"
    grader: str = ""
    cert_id: str = ""
    grade: str = ""
    declared_value: float | None = None
    notes: str = ""


class GradedUpdate(BaseModel):
    status: str | None = None
    foil: bool | None = None
    grader: str | None = None
    cert_id: str | None = None
    grade: str | None = None
    declared_value: float | None = None
    notes: str | None = None


@router.get("/graded")
def list_graded():
    """The grading portfolio: every tracked copy with lifecycle status, cert,
    grade, and declared vs current market value."""
    rows = db.query(
        """SELECT g.*, c.full_name, s.code AS set_code, c.collector_number,
                  c.rarity, c.price_usd, c.price_usd_foil
           FROM graded_copies g
           JOIN cards c ON c.id = g.card_id JOIN sets s ON s.id = c.set_id
           ORDER BY g.status DESC, g.id""")
    for r in rows:
        market = r["price_usd_foil"] if r["foil"] else r["price_usd"]
        r["market_value"] = float(market) if market is not None else None
    return {
        "copies": rows,
        "by_status": {s: sum(1 for r in rows if r["status"] == s) for s in GRADE_STATUSES},
        "declared_total": round(sum(float(r["declared_value"] or 0) for r in rows), 2),
    }


@router.post("/graded", status_code=201)
def add_graded(body: GradedIn):
    if body.status not in GRADE_STATUSES:
        raise HTTPException(422, f"status must be one of {GRADE_STATUSES}")
    def _capacity(cid: str) -> tuple[int, int]:
        owned = db.query_one(
            "SELECT COALESCE(qty_normal,0) AS n, COALESCE(qty_foil,0) AS f "
            "FROM collection WHERE card_id=%s", (cid,)) or {"n": 0, "f": 0}
        have = owned["f"] if body.foil else owned["n"]
        tracked = db.query_one(
            "SELECT count(*) AS n FROM graded_copies WHERE card_id=%s AND foil=%s",
            (cid, body.foil))["n"]
        return have, tracked

    card_id, resolved, other_printings = body.card_id, None, []
    if not card_id and body.set_code and body.number:
        # Printing-exact addressing, same lookup the card-detail page uses —
        # the natural way to name a premium print ("13/241").
        hit = db.query_one(
            """SELECT c.id, c.full_name, s.code AS set_code, c.collector_number, c.rarity
               FROM cards c JOIN sets s ON s.id = c.set_id
               WHERE s.code = %s AND lower(ltrim(c.collector_number, '0')) = %s""",
            (body.set_code, norm_number(body.number)))
        if not hit:
            raise HTTPException(422, f"no card {body.set_code}/{body.number}")
        card_id, resolved = hit["id"], hit
    if not card_id:
        if not body.card.strip():
            raise HTTPException(422, "provide card_id, set_code+number, or card")
        hits = find_card_printings(body.card)
        if not hits:
            raise HTTPException(422, f"no card named {body.card!r}")
        # Ownership-aware resolution: collectors slab premium printings, so
        # among same-named printings prefer one where the requested finish is
        # actually owned with untracked capacity — the standard-first order of
        # find_card_printings only breaks ties.
        chosen = None
        for h in hits:
            have, tracked = _capacity(h["id"])
            if tracked + 1 <= have:
                chosen = h
                break
        if chosen is None:
            finish = "foil" if body.foil else "normal"
            listing = "; ".join(
                f"{h['set_code']}/{h['collector_number']} {h['rarity']} "
                f"(owned {_capacity(h['id'])[0]} {finish}, {_capacity(h['id'])[1]} tracked)"
                for h in hits)
            raise HTTPException(
                422, f"no printing of {body.card!r} has an untracked {finish} copy in "
                     f"the collection — printings: {listing}. Scan/adjust counts first, "
                     "or pass set_code+number explicitly.")
        card_id = chosen["id"]
        resolved = chosen
        other_printings = [h for h in hits if h["id"] != card_id]
    have, tracked = _capacity(card_id)
    if tracked + 1 > have:
        finish = "foil" if body.foil else "normal"
        raise HTTPException(
            422, f"collection has {have} {finish} cop{'y' if have == 1 else 'ies'} of this "
                 f"printing and {tracked} already tracked for grading — scan/adjust the "
                 "collection count first")
    row = db.query_one(
        """INSERT INTO graded_copies
             (card_id, foil, status, grader, cert_id, grade, declared_value,
              submitted_at, graded_at, notes)
           VALUES (%s,%s,%s,%s,%s,%s,%s,
                   CASE WHEN %s IN ('submitted','graded') THEN CURRENT_DATE END,
                   CASE WHEN %s = 'graded' THEN CURRENT_DATE END, %s)
           RETURNING id""",
        (card_id, body.foil, body.status, body.grader or None, body.cert_id or None,
         body.grade or None, body.declared_value, body.status, body.status,
         body.notes or None))
    return {"id": row["id"], "card_id": card_id, "status": body.status,
            "resolved": resolved, "other_printings": other_printings}


@router.put("/graded/{copy_id}")
def update_graded(copy_id: int, body: GradedUpdate):
    """Advance the lifecycle (raw -> submitted -> graded) or fill in cert/
    grade/value. Timestamps stamp automatically on status transitions."""
    if body.status is not None and body.status not in GRADE_STATUSES:
        raise HTTPException(422, f"status must be one of {GRADE_STATUSES}")
    sets, params = ["updated_at=now()"], []
    for field in ("status", "foil", "grader", "cert_id", "grade", "declared_value", "notes"):
        v = getattr(body, field)
        if v is not None:
            if field == "declared_value" and v < 0:
                v = None               # floats can't use the ''-clears trick
            sets.append(f"{field}=%s")
            params.append(v if v != "" else None)
    # Timestamps track the CURRENT status truthfully in both directions:
    # forward transitions stamp, regressions clear what no longer holds.
    if body.status == "submitted":
        sets.append("submitted_at=COALESCE(submitted_at, CURRENT_DATE)")
        sets.append("graded_at=NULL")
    elif body.status == "graded":
        sets.append("submitted_at=COALESCE(submitted_at, CURRENT_DATE)")
        sets.append("graded_at=COALESCE(graded_at, CURRENT_DATE)")
    elif body.status == "raw":
        sets.append("submitted_at=NULL")
        sets.append("graded_at=NULL")
    row = db.query_one(
        f"UPDATE graded_copies SET {', '.join(sets)} WHERE id=%s RETURNING *",
        params + [copy_id])
    if not row:
        raise HTTPException(404, "no such graded copy")
    return row


@router.delete("/graded/{copy_id}", status_code=204)
def delete_graded(copy_id: int):
    """Remove a copy from the grading pipeline (cracked the slab, sold it, or
    tracked by mistake) — it returns to deck-building availability."""
    if db.execute("DELETE FROM graded_copies WHERE id=%s", (copy_id,)) == 0:
        raise HTTPException(404, "no such graded copy")
