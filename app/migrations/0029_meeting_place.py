"""opening.meeting_place: where volunteers meet (address, door, parking), as the nonprofit
writes it. Only a volunteer with a booked shift ahead sees it, never the deck.

Runs before app/db.py declares the tables, so it adds the column itself. Existing openings
keep NULL: not said.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(opening)")}
    if cols and "meeting_place" not in cols:
        conn.execute("ALTER TABLE opening ADD COLUMN meeting_place TEXT")
