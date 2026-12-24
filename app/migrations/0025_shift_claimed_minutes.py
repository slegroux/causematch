"""shift.claimed_minutes and claimed_at: the hours a volunteer says they did at a shift
that ended, and when they sent them (data.send_hours). They count toward nothing: only
confirmed_minutes, a coordinator's, reach a total or a certificate.

Runs before app/db.py declares the tables, so it adds the columns itself. Existing shifts
keep NULL: nothing was sent.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(shift)")}
    for name, kind in (("claimed_minutes", "INTEGER"), ("claimed_at", "TEXT")):
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE shift ADD COLUMN {name} {kind}")
