import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta

from fastlite import Table, database

from app import migrations
from app.config import db_path, is_dev
from app.match import LA

DB_PATH = db_path()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
db = database(DB_PATH)
# Litestream (production) takes short write locks when it checkpoints: wait up to 5 s for
# one, as its docs advise, rather than apsw's 100 ms, which fails the write.
db.conn.setbusytimeout(5000)
# An early build installed this trigger. It names the shift table, so any rebuild of that
# table (a migration's, say) fails half-way and strands its rows.
db.execute("DROP TRIGGER IF EXISTS shift_with_match")
# Migrations own an existing database's schema: db.create below only makes a table that
# doesn't exist yet, and never rebuilds or alters one (app/migrations/__init__.py).
migrations.migrate(db.conn)


class Cause:
    slug: str
    label: str
    icon: str
    sort: int
    active: bool


class Org:
    id: int
    name: str
    ein: str
    verified_at: str
    causes: str  # JSON list of cause slugs
    lat: float
    lon: float
    about: str
    intro: str  # warm|cold
    created_at: str
    deactivated_at: str  # UTC; an admin closed this org after a report
    city: str  # ProPublica record, set by scripts/import_orgs.py
    zip: str  # five digits
    ntee_code: str
    logo_key: str  # Photo (photos.process "logo"): a square badge on its own background
    photo_key: str  # Photo ("card"): a picture of the org's work, the cards' fallback
    website: str  # https only (forms.https_url)
    confirms_hours: bool  # the org can confirm volunteer hours (NULL or 0: it doesn't)
    # the org says its hours can be used for these (NULL or 0: it hasn't); its cards say so
    calfresh_hours: bool
    medi_cal_hours: bool
    # printed on hours certificates, shown nowhere else; both optional
    street_address: str
    hours_email: str  # where to ask about hours the org confirmed


class Opening:
    id: int
    org_id: int
    title: str
    about: str
    causes: str  # JSON list of cause slugs
    skills: str  # JSON list
    lat: float
    lon: float
    neighborhood: str
    remote: bool
    starts_at: (
        str  # America/Los_Angeles wall clock, naive ISO minutes (created_at is UTC)
    )
    recurrence: str
    slots: int
    orientation_required: str
    status: str  # open|filled|closed
    notes: str
    reply_channel: str  # email|text|either
    adult_confirmed: (
        bool  # 18+, and no one-to-one contact or the nonprofit's own screening
    )
    created_at: str
    # Kind of work, all optional ("" or NULL: not said)
    setting: str  # indoor|outdoor
    effort: str  # light|moderate|active
    group_size: str  # solo|small|big
    first_timer_ok: bool
    languages: str  # JSON list of choices.LANGUAGES keys that help
    photo_key: str  # Photo ("card"), shown on the swipe card before the org's
    event_url: str  # https only (forms.https_url): the event as the org advertises it
    duration_minutes: (
        int  # how long a shift lasts (choices.SHIFT_LENGTHS); NULL: not said
    )
    # the nonprofit's own screening before a first shift (migration 0022); the app
    # stores only that it is required and its kind, never a result
    screening_required: bool
    screening_kind: str  # choices.SCREENING_KINDS key; NULL when not required
    # how to do it, both optional (migration 0027), for a volunteer held for it
    screening_url: str  # https only (forms.https_url): the nonprofit's own provider
    screening_note: str
    # address, door, parking (migration 0029): read only through a booked shift ahead
    # (data._EVENT_SELECT) and the parent's email about one, never on a card
    meeting_place: str
    # a like books the first shift at once (migration 0030; data._books_itself says when)
    auto_book: bool


class Profile:
    id: int
    role: str  # volunteer|coordinator|admin
    phone: str  # E.164; NULL for a volunteer who signed up with Google (app/oauth.py)
    email: str
    display_name: str  # volunteer first name, or a coordinator's name and role
    contact_phone: str  # coordinators only, E.164; never a sign-in phone
    adult_attested: bool
    session_version: int  # bump to sign every device out
    lat: float  # private: never rendered
    lon: float  # private: never rendered
    neighborhood: str
    radius_km: int
    causes: str  # JSON list of cause slugs
    skills: str  # JSON list
    language_other: str
    volunteered_last_year: str  # yes|no|skipped, asked until 2026-12-30
    # JSON list of day slots, "mon_morning" ... "sun_evening"
    availability: str
    frequency: str
    # the sign-up link's channel (choices.CHANNELS); before that, an answer:
    # personal|second_degree|public|other
    heard_from: str
    other_causes: str
    onboarded_at: str
    created_at: str
    deleted_at: str
    suspended_at: str  # UTC; an admin suspended this account: it cannot sign in
    sms_opted_out: bool  # the number replied STOP: never text it again
    # Match preferences (app/prefs.py), private: nonprofits never see them.
    cause_prefs: str  # JSON {slug: love|open|no}; `causes` keeps love + open
    free_dates: str  # JSON ["YYYY-MM-DD"], up to 10, future only (pruned when read)
    horizon_days: int  # 7|14|31; 0 or NULL: any time
    commitment: str  # one_time|recurring|either (NULL: either)
    setting: str  # indoor|outdoor; NULL or "either": no preference
    effort: str  # light|moderate|active; NULL or "any"
    group_size: str  # solo|small|big; NULL or "any"
    first_timer: bool  # prefers first-timer friendly openings
    orientation_ok: bool  # False hides openings with a separate orientation; NULL: True
    languages: str  # JSON list of choices.LANGUAGES keys
    dealbreakers: (
        str  # JSON subset of choices.DEALBREAKERS: these filter; NULL: distance
    )
    surprise: bool  # about 1 card in 8 from outside the loved causes
    photo_key: str  # volunteers: their Photo, shown as app/routes/photos.py allows
    last_name: (
        str  # volunteers, optional: nonprofits see its initial, all of it once accepted
    )
    name_changed_at: (
        str  # UTC; the last time the first or last name changed (NULL: never)
    )
    pronouns: str  # optional, free text (choices.PRONOUNS are suggestions)
    bio: str  # optional, up to choices.MAX_BIO characters
    interests: str  # JSON list of choices.INTERESTS values
    photo_nudge_dismissed_at: str  # UTC; "Not now" on the deck's "Add a photo"
    matches_seen_at: str  # UTC; their last look at Matches (the tab's dot: news since)
    match_moment_seen_at: str  # UTC; decided_at of the newest match its sheet showed
    # Last-minute calls, private (app/prefs.py urgent): off unless turned on
    urgent_on: bool
    urgent_window: str  # today|48h (NULL: 48h)
    urgent_quiet_from: int  # local hour no notice is sent from (NULL: 21)
    urgent_quiet_to: int  # ... until (NULL: 8); from > to wraps past midnight
    urgent_per_week: int  # 1..3 (NULL: 3)
    # Up to this many shifts a week (app/prefs.py weekly_limit), 1..5; NULL or 0: off
    weekly_limit: int
    # Private (app/prefs.py verified_hours): "only": just the nonprofits that confirm hours (NULL: off)
    verified_hours: str


class Identity:
    """A sign-in with an outside provider (app/oauth.py): the provider's stable subject id,
    linked to one profile. The verified email is kept as the provider gave it."""

    id: int
    user_id: int
    provider: str  # google|apple|email (data.EMAIL_SIGN_IN, the emailed link)
    subject: str  # the ID token's sub, or the link's address: unique per provider
    email: str
    created_at: str
    # data.HOLDER (1): the email may hold this account for a sign-in by another way to
    # join (an emailed link's; Gmail on Google, iCloud on Apple). data.JOINER (2): a
    # Workspace's (hd), which proved the mailbox but holds nothing. 0 or NULL: neither.
    # Refreshed with the email at every sign-in (data.volunteer_for_identity).
    authoritative: int


class OrgMember:
    id: int
    org_id: int
    user_id: int
    role: str  # owner|coordinator


class Teen:
    """A volunteer aged 14 to 17, and what their parent or guardian said. No row: an adult.
    A table of its own, so the release before it still reads this database. Deleted with
    the account (data.delete_account)."""

    user_id: int
    age_group: str  # choices.AGE_GROUPS key; never a date of birth
    parent_email: str  # private: never shown to a nonprofit
    status: str  # waiting|agreed|refused|withdrawn; only "agreed" may like
    parent_name: str  # as the parent typed it when agreeing
    nonce: str  # in the parent's signed link: a corrected address ends the old link
    asked_at: str  # UTC
    decided_at: str  # UTC; the parent's last answer


class SavedLike:
    """An opening a student picked while their parent hasn't answered. Sent as a like, and
    deleted, when the parent says yes; deleted at a no (data.parent_agree, parent_stop).
    Only the student and their parent see it, never the nonprofit."""

    volunteer_id: int
    opening_id: int
    starts_at: str  # the opening's as they saw it: changed since, it isn't sent
    created_at: str  # UTC


class OpeningAge:
    """The minimum age of an opening that welcomes students. No row: 18."""

    opening_id: int
    min_age: int  # 14|16
    set_by: int  # the coordinator who confirmed the rules for minors
    set_at: str  # UTC


class LoginToken:
    token_hash: str  # SHA-256 of the emailed token; the token itself is never stored
    user_id: int  # a staff link's profile; NULL for a volunteer's link
    email: str  # a volunteer's link (/login): the lowercased address it signs in or up
    channel: str  # a volunteer's link: where a new account came from (choices.CHANNELS)
    expires_at: str
    used_at: str
    # a like from before signing in, as JSON (migration 0030, data.create_email_token);
    # gone once the link is used or has expired
    wish: str


class ClaimRequest:
    id: int
    ein: str  # nine digits as typed; may match no org
    org_name: str  # as typed
    name: str
    email: str
    phone: str  # E.164 or empty
    status: str  # pending|approved|rejected
    org_id: int  # set on approval
    created_at: str
    decided_at: str
    decided_by: int


class Swipe:
    volunteer_id: int
    opening_id: int
    liked: bool
    created_at: str


class Match:
    id: int
    opening_id: int
    volunteer_id: int
    status: str  # pending|accepted|declined|withdrawn
    created_at: str
    decided_at: str
    decided_by: int
    withdrawn_at: str
    # UTC; a coordinator's Decline stays undoable until then, and the volunteer is shown
    # nothing of it before (data.decide, undo_decline)
    undo_until: str
    org_blind: bool  # liked after the org blocked this volunteer: the org never sees it
    urgent_call_id: (
        int  # a like on an open UrgentCall's card: it counts toward that call
    )
    # pending: accepted on an opening that needs the nonprofit's own screening, its first
    # shift held until a coordinator confirms (data.confirm_screening); cleared after;
    # NULL when none was asked (migration 0023)
    screening_status: str


class Message:
    id: int
    match_id: int
    sender_id: int
    body: str  # plain text, 1-2000 characters
    created_at: str


class Shift:
    id: int
    match_id: int
    # America/Los_Angeles wall clock, like Opening.starts_at. In the fall-back hour the
    # strings are ambiguous and not monotonic; a 01:30 shift may read "not started" for 15
    # minutes after it first did.
    starts_at: str
    status: str  # scheduled|completed|no_show|cancelled
    kind: str  # accept (made when the match was accepted) | added (by a coordinator)
    created_by: int  # the coordinator who accepted or added it
    marked_at: str  # UTC; when a coordinator first marked it
    marked_by: int
    corrected_at: str  # UTC; the one correction allowed within 7 days of marked_at
    corrected_by: int
    cancelled_at: str  # UTC; set when a coordinator or the volunteer cancels it (a withdraw leaves it null)
    cancelled_by: int  # the coordinator, or the volunteer ("Can't make this one")
    created_at: str
    confirmed_at: str  # UTC; the volunteer answered "Still coming?" with yes
    duration_minutes: int  # copied from the opening; NULL: no length known
    # The hours a coordinator confirmed when marking it attended (choices.SHIFT_HOURS);
    # NULL: not attended, or attended with the hours unknown
    confirmed_minutes: int
    # The hours the volunteer sent for it (data.send_hours): shown to the coordinator
    # until the shift is marked, and never counted in a total or a certificate
    claimed_minutes: int
    claimed_at: str  # UTC; when they last sent them


class Screening:
    """A coordinator's confirmation that a volunteer cleared their nonprofit's own screening
    (data.confirm_screening). Only the fact, its kind and when: never a document or a
    result, which the app never sees."""

    id: int
    volunteer_id: int
    org_id: int
    kind: str  # choices.SCREENING_KINDS key, the opening's at the time
    cleared_at: str  # UTC
    cleared_by: int  # the coordinator who confirmed
    created_at: str  # UTC


class Certificate:
    """A volunteer's record of the hours one nonprofit confirmed, for a period (app/data.py
    issue_certificate). The snapshot is what it says, frozen when it was issued so it never
    changes with a profile; the signature (app/signing.py) makes it checkable."""

    id: str  # 22 random URL-safe characters (16 random bytes): the future check link's code
    volunteer_id: int
    org_id: int
    period: str  # "2026-10" (a month) or "all"
    minutes: int  # the total
    issued_at: str  # UTC
    withdrawn_at: str  # UTC; the volunteer withdrew it, or deleted their account
    snapshot: (
        str  # JSON: names, nonprofit, coordinators, shifts, total; NULL once scrubbed
    )
    signature: str  # HMAC-SHA256 hex of the snapshot and id


class Notification:
    id: int
    kind: str  # accepted|message|org-message|likes|reminder|urgent|auto|cancel|withdrawn|thanks|place|added|off|ended|parent
    key: str  # unique per logical event, so a repeat or a throttled send is a no-op
    recipient_id: int  # the volunteer's profile id; for data._ORG_KINDS, the org id
    sent_at: str  # UTC; when this stream's last send was claimed
    status: str  # pending|sent|failed|skipped|cancelled|deferred (held back; tried again)|unknown (a timeout: may have been delivered)
    attempts: (
        int  # tries of the current send, capped so a dead number is not retried forever
    )


class Report:
    id: int
    reporter_id: int
    target_user_id: int  # set when a coordinator reported a volunteer
    target_org_id: int  # set when a volunteer reported an org
    match_id: int
    reason: str  # harassment|no_show_pattern|unsafe|inappropriate_profile|spam|other
    details: str  # up to 1000 characters
    status: str  # open|dismissed|actioned
    created_at: str
    resolved_by: int
    resolved_at: str


class Block:
    id: int
    blocker_id: int  # the volunteer, or the coordinator who blocked for their org
    blocked_user_id: int  # set when a coordinator blocked a volunteer
    blocked_org_id: int  # the org blocked by a volunteer; for a coordinator's block, the org it covers
    created_at: str


causes = db.create(Cause, pk="slug")
orgs = db.create(Org, pk="id")
orgs.create_index(["ein"], unique=True, if_not_exists=True)  # NULLs allowed
openings = db.create(Opening, pk="id")
profiles = db.create(Profile, pk="id")
identities = db.create(Identity, pk="id")
identities.create_index(["user_id"], if_not_exists=True)
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS identity_provider_subject "
    "ON identity(provider, subject)"
)
org_members = db.create(OrgMember, pk="id")
org_members.create_index(["org_id", "user_id"], unique=True, if_not_exists=True)
login_tokens = db.create(LoginToken, pk="token_hash")
swipes = db.create(Swipe, pk=["volunteer_id", "opening_id"])
matches = db.create(Match, pk="id")
matches.create_index(["opening_id", "volunteer_id"], unique=True, if_not_exists=True)
matches.create_index(
    ["volunteer_id", "status"], if_not_exists=True
)  # a volunteer's own
messages = db.create(Message, pk="id")
messages.create_index(["match_id", "created_at"], if_not_exists=True)
shifts = db.create(Shift, pk="id")
certificates = db.create(Certificate, pk="id")
certificates.create_index(["volunteer_id", "issued_at"], if_not_exists=True)
teens = db.create(Teen, pk="user_id")
opening_ages = db.create(OpeningAge, pk="opening_id")
saved_likes = db.create(SavedLike, pk=("volunteer_id", "opening_id"))
screenings = db.create(Screening, pk="id")
screenings.create_index(["volunteer_id", "org_id"], if_not_exists=True)
notifications = db.create(Notification, pk="id")
notifications.create_index(["key"], unique=True, if_not_exists=True)


class RetainedPhoneHash:
    """A keyed hash of a deleted account's phone, kept only when a block, a report, a
    suspension, a parent's no or having been a student must survive deleting the account.
    Never the number itself."""

    hash: str  # HMAC-SHA256(PHONE_HASH_KEY, E.164), hex
    profile_id: int  # the deleted profile this was taken from
    reason: str
    blocks_json: str  # JSON [[blocker_id, org_id], ...] to re-apply on sign-up
    suspended: bool
    created_at: str


class RetainedIdentityHash:
    """A keyed hash of a deleted account's sign-in with a provider, kept on the same terms
    as RetainedPhoneHash. Never the subject or the email."""

    hash: str  # HMAC-SHA256(PHONE_HASH_KEY, "provider:subject"), hex
    profile_id: int  # the deleted profile this was taken from
    reason: str
    blocks_json: str  # JSON [[blocker_id, org_id], ...] to re-apply on sign-up
    suspended: bool
    created_at: str


reports = db.create(Report, pk="id")
retained_phones = db.create(RetainedPhoneHash, pk="hash")
retained_identities = db.create(RetainedIdentityHash, pk="hash")
retained_identities.create_index(["profile_id"], if_not_exists=True)
blocks = db.create(Block, pk="id")
claim_requests = db.create(ClaimRequest, pk="id")


class RateEvent:
    """One counted action (a code sent, a link sent, ...) for app/security.py's limits."""

    id: int
    key: str  # limit name + HMAC of the phone, email or IP: never the value itself
    at: float  # unix seconds


rate_events = db.create(RateEvent, pk="id")
rate_events.create_index(["key", "at"], if_not_exists=True)


class DeckEmpty:
    """One view of an empty deck, for the pilot metrics (app/metrics_rows.py)."""

    id: int
    volunteer_id: int
    today: bool  # with "Free in the next 48h" on
    at: str  # UTC


deck_empties = db.create(DeckEmpty, pk="id")


class DailyCount:
    """How many times one thing happened on one day (app/counts.py): nothing about who."""

    day: str  # LA date, ISO
    name: str  # app/counts.py NAMES
    n: int


daily_counts = db.create(DailyCount, pk=["day", "name"])


class Place:
    """Where a volunteer helps from (up to 2), private: never shown to anyone else. A ZIP or
    neighborhood centroid, or a device location rounded to 2 decimals; never an address."""

    id: int
    user_id: int
    label: str  # Home | Work | the volunteer's own, up to 20 characters
    lat: float
    lon: float
    area: str  # shown back to the volunteer only: "Mar Vista", "90066", "My location"
    mode: str  # car|transit|bike|walk (app/match.py MODE_KMH)
    max_minutes: int  # 0: any distance


places = db.create(Place, pk="id")
places.create_index(["user_id"], if_not_exists=True)


class Photo:
    """A picture app/photos.py re-encoded. Bytes live here, so Litestream's copy of the
    database is their backup too (about 70 KB a volunteer)."""

    key: str  # 22 random URL-safe characters (photos.new_key); its URL
    owner_kind: str  # volunteer | org_logo | org_photo | opening
    owner_id: int
    full: bytes  # JPEG with no metadata, sized by its kind (photos.process)
    thumb: bytes  # JPEG, 160 px square
    sha256: str  # of full: the ETag
    created_at: str


photos = db.create(Photo, pk="key")


class UrgentCall:
    """A nonprofit short of people for a shift in the next 48 hours: "need 2 more for
    tomorrow 9 am" on one of its openings (app/data.py post_urgent_call). Likes made while
    it is open carry its id (Match.urgent_call_id); it fills at `needed` accepted ones."""

    id: int
    opening_id: int
    org_id: int
    starts_at: (
        str  # the shift, LA wall clock, naive ISO minutes (like Opening.starts_at)
    )
    needed: int  # how many more people
    auto_accept: bool  # the first `needed` likes are accepted without a decision
    status: (
        str  # open|filled|closed (closed by the org, expired, or its opening closed)
    )
    created_by: int  # the coordinator
    created_at: str  # UTC
    ended_at: str  # UTC, when it stopped being open
    waves: int  # notification waves sent (app/notify.py send_urgent_waves), up to 2
    wave_at: str  # UTC, when the last wave went out
    refill: (
        bool  # posted by a volunteer's late cancel (app/data.py _refill), not the org
    )


urgent_calls = db.create(UrgentCall, pk="id")
urgent_calls.create_index(["org_id", "created_at"], if_not_exists=True)


class DatabaseEpoch:
    """One row (id 1): a random value made when this database first needs it and written
    into every session at sign-in (app/data.py session_epoch). A database built afresh (a
    preview's cold start, redeploy or reset) gets a new one, so a cookie from before
    signs nobody in, though the profile ids it names are taken again."""

    id: int
    value: str  # secrets.token_urlsafe(16)
    created_at: str


database_epochs = db.create(DatabaseEpoch, pk="id")


class AdminFactor:
    """An admin's authenticator (app/totp.py), set up at their first sign-in. No row: not
    set up yet, or reset."""

    user_id: int
    secret: str  # base32; the server must recompute codes, so it can't be hashed
    last_step: int  # the newest code used: it and older ones don't work again
    recovery_json: str  # SHA-256 of each unused recovery code
    created_at: str  # UTC


admin_factors = db.create(AdminFactor, pk="user_id")
# One volunteer-side block per volunteer and org; one coordinator-side block per volunteer and
# org however many coordinators of it pressed the button.
db.execute("DROP INDEX IF EXISTS block_once")
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS block_once_v2 ON block"
    "(coalesce(blocked_user_id, 0), coalesce(blocked_org_id, 0), "
    "CASE WHEN blocked_user_id IS NULL THEN blocker_id ELSE 0 END)"
)
# One live shift per match and start; a cancelled one frees its time.
db.execute("DROP INDEX IF EXISTS idx_shift_match_id_starts_at")
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS shift_match_start_live "
    "ON shift(match_id, starts_at) WHERE status != 'cancelled'"
)
# One live profile per phone; a soft-deleted profile frees its number.
db.execute("DROP INDEX IF EXISTS idx_profile_phone")
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS profile_phone_live ON profile(phone) WHERE deleted_at IS NULL"
)
# One live coordinator per email, however the address is cased.
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS coordinator_email_live ON profile(lower(email)) "
    "WHERE role = 'coordinator' AND deleted_at IS NULL"
)
db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS admin_email_live ON profile(lower(email)) "
    "WHERE role = 'admin' AND deleted_at IS NULL"
)
# Every table above against its class: a column only the class has stops the app here.
# The index statements run first, so a missing column one of them names stops it there
# instead, with SQLite's bare "no such column" (all such columns date from the baseline).
migrations.check(
    db.conn,
    {
        t.name: [f.name for f in fields(t.cls)]
        for t in list(globals().values())
        if isinstance(t, Table) and hasattr(t, "cls")
    },
)

CAUSES = [
    Cause("food-insecurity", "Food insecurity", "utensils", 1, True),
    Cause("environment-parks", "Environment & parks", "tree-pine", 2, True),
    Cause("animal-shelters", "Animal shelters", "paw-print", 3, True),
    Cause("homelessness-services", "Homelessness services", "house", 4, True),
]


def _soon(days, hhmm):
    """Local wall-clock start `days` from today, so demo openings never go stale."""
    return f"{(datetime.now(LA) + timedelta(days=days)).date()}T{hhmm}"


# All names, places and openings below are invented.
ORGS = [
    ("Westside Pantry Collective", ["food-insecurity"], 34.0522, -118.4437),
    (
        "Downtown Harvest Kitchen",
        ["food-insecurity", "homelessness-services"],
        34.0407,
        -118.2468,
    ),
    ("Arroyo Trail Keepers", ["environment-parks"], 34.1478, -118.1445),
    ("Eastside Paws Rescue", ["animal-shelters"], 34.0195, -118.1900),
    ("Valley Street Outreach", ["homelessness-services"], 34.1867, -118.4486),
    (
        "Baldwin Green Spaces",
        ["environment-parks", "food-insecurity"],
        34.0100,
        -118.3500,
    ),
]

# What each invented org's page says about it.
ORG_ABOUT = {
    "Westside Pantry Collective": (
        "A neighborhood pantry that packs and delivers groceries to families on the "
        "Westside every week."
    ),
    "Downtown Harvest Kitchen": (
        "A community kitchen serving hot meals downtown to anyone who walks in."
    ),
    "Arroyo Trail Keepers": (
        "Neighbors who keep the arroyo trail clean, weeded and open to walkers."
    ),
    "Eastside Paws Rescue": (
        "A small shelter that walks, fosters and finds homes for dogs and cats on the "
        "Eastside."
    ),
    "Valley Street Outreach": (
        "An outreach team that brings hygiene kits and a friendly face to people "
        "living on Valley streets."
    ),
    "Baldwin Green Spaces": (
        "A community garden where neighbors grow vegetables and paint the walls "
        "together."
    ),
}

# (org index, title, causes, skills, neighborhood, lat, lon, starts_at, slots, minutes, status)
OPENINGS = [
    (
        0,
        "Sort and pack pantry boxes",
        ["food-insecurity"],
        ["physical"],
        "Sawtelle",
        34.0386,
        -118.4457,
        _soon(7, "09:00"),
        6,
        180,
        "open",
    ),
    (
        1,
        "Serve a weekend lunch line",
        ["food-insecurity"],
        ["food_handling"],
        "Downtown LA",
        34.0407,
        -118.2468,
        _soon(8, "11:00"),
        4,
        180,
        "open",
    ),
    (
        2,
        "Trail cleanup along the arroyo",
        ["environment-parks"],
        ["physical"],
        "Highland Park",
        34.1114,
        -118.1925,
        _soon(14, "08:30"),
        10,
        240,
        "open",
    ),
    (
        3,
        "Walk dogs at the shelter",
        ["animal-shelters"],
        ["animals"],
        "Boyle Heights",
        34.0335,
        -118.2087,
        _soon(9, "10:00"),
        5,
        120,
        "open",
    ),
    (
        5,
        "Community garden planting day",
        ["environment-parks", "food-insecurity"],
        ["physical"],
        "Baldwin Hills",
        34.0100,
        -118.3500,
        _soon(15, "09:30"),
        8,
        240,
        "open",
    ),
    (
        3,
        "Foster-home photo day for adoptable cats",
        ["animal-shelters"],
        ["media"],
        "Echo Park",
        34.0782,
        -118.2606,
        _soon(21, "13:00"),
        2,
        120,
        "open",
    ),
    (
        4,
        "Pack hygiene kits for outreach",
        ["homelessness-services"],
        ["physical"],
        "Van Nuys",
        34.1867,
        -118.4486,
        _soon(10, "14:00"),
        6,
        180,
        "open",
    ),
    (
        1,
        "Play a set at the Sunday community lunch",
        ["food-insecurity"],
        ["music"],
        "Little Tokyo",
        34.0500,
        -118.2400,
        _soon(12, "12:00"),
        2,
        90,
        "open",
    ),
    (
        5,
        "Paint the garden's mural with neighbors",
        ["environment-parks"],
        ["arts", "physical"],
        "Baldwin Hills",
        34.0105,
        -118.3490,
        _soon(18, "10:00"),
        4,
        180,
        "open",
    ),
    (
        0,
        "Holiday pantry drive",
        ["food-insecurity"],
        [],
        "Sawtelle",
        34.0386,
        -118.4457,
        _soon(1, "09:00"),
        0,
        180,
        "closed",
    ),
]


# More invented openings, added only beside a seed file (seed_demo_org): there the
# invented org is the only one that confirms hours, so "I need proof of my volunteer hours" shows
# its openings alone, and its first two hold the demo's match and its urgent call.
MORE_OPENINGS = [
    (
        1,
        "Prep vegetables for the evening meal",
        ["food-insecurity"],
        ["food_handling"],
        "Downtown LA",
        34.0412,
        -118.2475,
        _soon(11, "15:00"),
        4,
        150,
        "open",
    ),
    (
        1,
        "Restock the pantry shelves",
        ["food-insecurity"],
        ["physical"],
        "Downtown LA",
        34.0401,
        -118.2460,
        _soon(13, "10:00"),
        3,
        120,
        "open",
    ),
]

# title -> (about, notes) of each invented opening: what the card and its sheet show
ABOUT = {
    "Sort and pack pantry boxes": (
        (
            "Sort donated cans and fresh produce, then pack boxes for families picking up "
            "that afternoon."
        ),
        "Closed-toe shoes. We have gloves and coffee.",
    ),
    "Serve a weekend lunch line": (
        (
            "Plate hot lunches and hand them out to about 200 guests. A cook shows you the "
            "line first."
        ),
        "Hair tied back; we give you an apron and a hairnet.",
    ),
    "Trail cleanup along the arroyo": (
        "Pick up litter and pull invasive weeds along a mile of trail, in small teams.",
        "Bring water and a hat. Parking at the Avenue 43 lot.",
    ),
    "Walk dogs at the shelter": (
        "Take shelter dogs on 20-minute walks so they are calmer when families visit.",
        "A 15-minute safety talk the first time.",
    ),
    "Community garden planting day": (
        "Turn the beds, plant winter vegetables and mulch the paths with neighbors.",
        "",
    ),
    "Foster-home photo day for adoptable cats": (
        (
            "Take bright, friendly photos of cats in foster homes for their adoption pages. "
            "A phone camera is enough."
        ),
        "",
    ),
    "Pack hygiene kits for outreach": (
        (
            "Pack soap, socks and toothbrushes into kits the outreach team hands out that "
            "week."
        ),
        "",
    ),
    "Play a set at the Sunday community lunch": (
        "Play or sing for guests while they eat. Bring your own instrument; 45 minutes is plenty.",
        "We have a small speaker and a mic. Acoustic is fine.",
    ),
    "Prep vegetables for the evening meal": (
        "Wash, peel and chop vegetables for the evening's soup, alongside the kitchen crew.",
        "Hair tied back; we give you an apron and a knife lesson.",
    ),
    "Restock the pantry shelves": (
        "Unload the morning delivery and restock the shelves guests choose from.",
        "Closed-toe shoes. Some lifting.",
    ),
    "Paint the garden's mural with neighbors": (
        "Sketch and paint a mural on the garden wall, one panel each.",
        "Wear clothes that can get paint on them. We supply paint and brushes.",
    ),
    "Holiday pantry drive": (
        "Collect and sort holiday food donations at the pantry.",
        "",
    ),
}


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def ensure_causes():
    """Insert any cause slug the table lacks; never overwrites an edited row."""
    have = {c.slug for c in causes()}
    for c in CAUSES:
        if c.slug not in have:
            causes.insert(c)


def seed_demo():
    """Invented orgs and openings, in one transaction; only into an empty DB."""
    if orgs.count or openings.count:
        return
    with db.conn:
        _seed_demo()


def _seed_demo():
    ids = [_demo_org(*entry).id for entry in ORGS]
    for row in OPENINGS:
        _demo_opening(ids[row[0]], row)


def seed_demo_org(name):
    """One of the invented orgs and its openings, MORE_OPENINGS' too, added alone to a
    database that holds others (app/demo_seed.py, beside a seed file's real nonprofits):
    (org, [openings])."""
    index = next(i for i, entry in enumerate(ORGS) if entry[0] == name)
    with db.conn:
        org = _demo_org(*ORGS[index])
        rows = [r for r in OPENINGS + MORE_OPENINGS if r[0] == index]
        return org, [_demo_opening(org.id, r) for r in rows]


def _demo_org(name, cs, lat, lon):
    return orgs.insert(
        Org(
            name=name,
            causes=json.dumps(cs),
            lat=lat,
            lon=lon,
            about=ORG_ABOUT[name],
            intro="cold",
            created_at=now(),
            verified_at=now() if is_dev() else None,
        )
    )


def _demo_opening(org_id, row):
    _, title, cs, skills, hood, lat, lon, starts, slots, minutes, status = row
    return openings.insert(
        Opening(
            org_id=org_id,
            title=title,
            about=ABOUT[title][0],
            notes=ABOUT[title][1],
            causes=json.dumps(cs),
            skills=json.dumps(skills),
            lat=lat,
            lon=lon,
            neighborhood=hood,
            remote=False,
            starts_at=starts,
            duration_minutes=minutes,
            recurrence="",
            slots=slots,
            orientation_required="",
            status=status,
            created_at=now(),
        )
    )
