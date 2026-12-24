"""login_token.channel: the sign-up channel (choices.CHANNELS) a volunteer's emailed link
carries, from the /login?from= link they asked for it on.

Runs before app/db.py declares the tables, so it adds the column itself. Tokens already
sent keep NULL: no channel.
"""


def up(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(login_token)")}
    if cols and "channel" not in cols:
        conn.execute("ALTER TABLE login_token ADD COLUMN channel TEXT")
