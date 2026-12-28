"""opening.auto_book: a like books the first shift at once (data._auto_book). login_token.wish:
what a signed-out visitor typed when they liked an opening, kept with their emailed link.

Runs before app/db.py declares the tables, so it adds the columns itself. Existing openings
keep NULL: the nonprofit answers each like.
"""


def up(conn):
    for table, column, kind in (
        ("opening", "auto_book", "INTEGER"),
        ("login_token", "wish", "TEXT"),
    ):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if cols and column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
