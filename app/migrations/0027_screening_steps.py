"""opening.screening_url and screening_note: where a volunteer does the nonprofit's own
screening and what to do, in its words. Shown to a volunteer it accepted, while their
first shift waits for that screening.

Runs before app/db.py declares the tables, so it adds the columns itself. Existing
openings keep NULL: nothing was said.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(opening)")}
    for name in ("screening_url", "screening_note"):
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE opening ADD COLUMN {name} TEXT")
