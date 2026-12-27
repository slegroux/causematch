"""org.calfresh_hours and medi_cal_hours: the nonprofit says its volunteer hours can be used
for CalFresh, or for Medi-Cal. Its cards then say so to every volunteer. About the
nonprofit only: nothing says which volunteer needs either.

Runs before app/db.py declares the tables, so it adds the columns itself. Existing orgs
keep NULL: they haven't said.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(org)")}
    for name in ("calfresh_hours", "medi_cal_hours"):
        if cols and name not in cols:
            conn.execute(f"ALTER TABLE org ADD COLUMN {name} INTEGER")
