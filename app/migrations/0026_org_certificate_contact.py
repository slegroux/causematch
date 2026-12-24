"""org.street_address and hours_email: the nonprofit's address and the email where someone
can ask about hours it confirmed. The nonprofit enters both on Organization, and they are
printed on the hours certificates issued from then on.

Runs before app/db.py declares the tables, so it adds the columns itself. Existing orgs
keep NULL: their certificates say what they said before.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(org)")}
    for name in ("street_address", "hours_email"):
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE org ADD COLUMN {name} TEXT")
