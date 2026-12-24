"""Print the pilot's headline numbers as `key: value` lines, reading the database
read-only: nothing is created, migrated or written.

uv run python scripts/stats.py --db PATH

open_openings, completed_shifts and completed_pairs count verified nonprofits only, and
onboarded_volunteers live accounts only. The rates are the admin Metrics page's, over every
row.
"""

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.metrics import HEARD_FROM, METRICS, URGENT, pilot_metrics
from app.metrics_rows import fetch_rows


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--db", required=True, help="path to the SQLite file")
    a = p.parse_args()
    if not Path(a.db).is_file():
        sys.exit(f"no such database: {a.db}")
    con = sqlite3.connect(f"file:{Path(a.db).resolve()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    def q(sql, params=()):
        return [dict(r) for r in con.execute(sql, params)]

    try:
        rows = fetch_rows(q)
        # nonprofits an admin verified: the others' openings are never shown
        verified = {r["id"] for r in q("SELECT id FROM org WHERE verified_at != ''")}
        open_orgs = q("SELECT org_id FROM opening WHERE status = 'open'")
        heard = q(
            "SELECT coalesce(heard_from, '') AS heard_from FROM profile "
            "WHERE role = 'volunteer' AND onboarded_at != '' AND deleted_at IS NULL "
            "AND suspended_at IS NULL"
        )
    except sqlite3.Error as e:
        sys.exit(f"not a Causematch database: {e}")
    metrics = pilot_metrics(rows, datetime.now(UTC))
    overall = metrics["overall"]
    shifts = [
        s
        for s in rows["shifts"]
        if s["status"] == "completed" and s["org_id"] in verified
    ]
    print(f"open_openings: {sum(o['org_id'] in verified for o in open_orgs)}")
    print(f"completed_shifts: {len(shifts)}")
    print(f"completed_pairs: {len({(s['volunteer_id'], s['org_id']) for s in shifts})}")
    print(f"onboarded_volunteers: {len(heard)}")
    channels = Counter(
        h["heard_from"] if h["heard_from"] in HEARD_FROM else "unknown" for h in heard
    )
    for key in HEARD_FROM:
        print(f"onboarded_from_{key}: {channels[key]}")
    for key in METRICS:
        v = overall[key]["value"]
        print(f"{key}: {'' if v is None else round(v, 4)}")
    for key in URGENT:
        v = metrics["urgent"][key]["value"]
        print(f"{key}: {'' if v is None else round(v, 4)}")
    empty = metrics["empty_deck"]
    print(f"empty_deck_views: {empty['views']}")
    print(f"empty_deck_volunteers: {empty['volunteers']}")


if __name__ == "__main__":
    main()
