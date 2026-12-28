<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo/causematch-logo-dark.svg">
    <img alt="Causematch" src="docs/assets/logo/causematch-logo-light.svg" height="72">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/slegroux/causematch/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/slegroux/causematch/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB">
  <img alt="FastHTML" src="https://img.shields.io/badge/FastHTML-MonsterUI-1F1F22">
  <img alt="SQLite" src="https://img.shields.io/badge/SQLite-1F1F22">
  <img alt="Cloud Run" src="https://img.shields.io/badge/Cloud%20Run-1F1F22">
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/badge/licence-MIT-1F1F22"></a>
  <img alt="LA County pilot" src="https://img.shields.io/badge/LA%20County-pilot-C0452A">
</p>

<p align="center">
  <a href="https://slegroux.github.io/causematch/">Website</a> ·
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/OPERATIONS.md">Operations</a> ·
  <a href="docs/GETTING_STARTED.md">Getting started</a> ·
  <a href="docs/ADMIN_GUIDE.md">Admin guide</a> ·
  <a href="docs/OPERATIONS.md#security">Security</a>
</p>

<p align="center"><em>Swipe to volunteer.</em></p>

<p align="center">
  <img alt="Causematch on a phone: the swipe deck, a match chat and the coordinator inbox" src="docs/assets/hero.png" width="880"><br>
  <em>The volunteer's deck, a match chat, and the nonprofit's inbox (demo data, invented organizations).</em>
</p>

<p align="center">
  <a href="https://slegroux.github.io/causematch/#demo"><img alt="Play the 3-minute walkthrough on the Causematch website" src="docs/assets/demo-video.jpg" width="640"></a><br>
  <em>Watch the 3-minute walkthrough: a nonprofit and a volunteer, from joining to confirmed hours (narrated, with captions).</em>
</p>

Follow one person through the app, one short narrated video for each:

<table><tr><td align="center" width="25%"><a href="https://slegroux.github.io/causematch/#tour-volunteer"><img alt="Play the video for volunteers" src="docs/assets/tour-volunteer.jpg"></a><br><b>For volunteers</b><br>4:08</td> <td align="center" width="25%"><a href="https://slegroux.github.io/causematch/#tour-nonprofit"><img alt="Play the video for nonprofits" src="docs/assets/tour-nonprofit.jpg"></a><br><b>For nonprofits</b><br>4:08</td> <td align="center" width="25%"><a href="https://slegroux.github.io/causematch/#tour-student"><img alt="Play the video for high school students" src="docs/assets/tour-student.jpg"></a><br><b>For high school students</b><br>1:54</td> <td align="center" width="25%"><a href="https://slegroux.github.io/causematch/#tour-admin"><img alt="Play the video for the people who run it" src="docs/assets/tour-admin.jpg"></a><br><b>For the people who run it</b><br>2:01</td></tr></table>

Causematch matches people with nonprofits across Los Angeles County that need a hand: food insecurity, environment and parks, animal shelters, homelessness services. Volunteers swipe through openings ranked for them, the nonprofit says yes too, and a chat opens. Open source, built with [FastHTML](https://fastht.ml), [MonsterUI](https://monsterui.answer.ai) and SQLite. Status: pre-launch; a password-protected preview is live.

## Features

| | |
|---|---|
| **Volunteers** | Type a ZIP code and see what is open nearby, with no account. Like one, give a first name, an age and an email, and confirm from one emailed link. Then swipe on a phone. No phone number is asked for: volunteers are reached by email. Each card says why it is shown; "Free in the next 48h" and filters (travel time, causes, hours for CalFresh or Medi-Cal) narrow the deck. |
| **Match preferences** | Places you help from (never an address), causes, the days you're free, the kind of work and languages. Private. Causes, distance, timing and kind of work can each rank openings or hide the ones that don't fit; languages only rank. |
| **Nonprofits** | A dashboard to post openings anywhere in the county, accept volunteers (or let an opening book them at once) and mark shifts done, with chat and shifts once matched and a reminder the day before. |
| **High school students** | Ages 14 to 17 join the same app once a parent or guardian says yes by email. A nonprofit sets each opening's minimum age (18, 16 or 14) and confirms how students are looked after, and the parent hears about every shift. |
| **Last-minute calls** | Short of people in the next 48 hours? An urgent call emails nearby volunteers who are free, with caps so nobody is spammed. |
| **Privacy by design** | A nonprofit sees a volunteer as "Sam L." until it says yes, and only the fields the app lists as shared. Photos are re-encoded with no metadata, and sign-ins are rate-limited. |

## Quick start

```sh
uv sync
uv run python scripts/demo.py     # throwaway database, invented demo data
uv run playwright install chromium  # once, for the browser tests
uv run pytest                     # the test suite
```

The demo prints how to sign in as a volunteer, a coordinator and an admin. As a volunteer, tap "Try it as a volunteer" on `/login`: each tap gets its own copy of Sam, with matches, a chat and shifts, one shift already completed with its hours confirmed (so a certificate is ready to issue), and nonprofits that say yes to a like a few seconds later. "Try it as a nonprofit" signs in the demo coordinator. Any email address signs up at `/login` too and starts at onboarding (the link is in the demo's log). `/login` and `/org/login` also offer Google, through a fake consent page where you type the account's details. It never runs in production, and `scripts/screenshots.py --out DIR` screenshots every page of it.

## How it works

The server renders HTML with FastHTML and MonsterUI, htmx swaps the parts that change, and one SQLite database holds everything. Volunteers sign in with an emailed link, Google or Apple, and coordinators with an emailed link or a Google or Apple account on the same email. A volunteer without a phone number gets match news, messages and reminders by email. Ranking turns each volunteer's preferences into a score per opening, and a match is two likes: the volunteer's, then the nonprofit's. Reminders and urgent waves run when Cloud Scheduler calls two endpoints, since the host scales to zero. The full picture is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Safety and screening

Volunteers say at onboarding whether they are 18 or older. High school students aged 14 to 17 can join once a parent or guardian says yes, and see only the openings a nonprofit has opened to their age; every other opening is for adults (`CAUSEMATCH_TEENS=1`; see [docs/OPERATIONS.md](docs/OPERATIONS.md#volunteers-aged-14-to-17)). The homelessness-services cause is for group shifts, not one-to-one work.

A nonprofit that needs more can post a screening-required opening (a background check, Live Scan or a training). The nonprofit runs and confirms its own screening; the first shift is held until a coordinator confirms it in the inbox. Causematch stores only the fact, its kind and its date, never documents or results, and remembers a confirmation per nonprofit so a volunteer isn't asked twice. Deleting a volunteer account deletes it. Details in [docs/OPERATIONS.md](docs/OPERATIONS.md#safety-and-screening).

## Project layout

```
main.py          app entry point (uvicorn flags match the Procfile)
app/             data, ranking, security, UI components
app/routes/      volunteer, nonprofit and admin pages
static/          htmx, Franken UI, compiled Tailwind, theme tokens, Nunito
scripts/         demo, demo video (scripts/video), screenshots, admin and import tools, CSS build
tests/           pytest suite
docs/            architecture, operations and the admin guide
```

## Deploying

Causematch runs on Google Cloud Run; a password-protected preview is live, and production adds an email service (also the volunteers' emailed link; Google, Apple and Twilio texts are optional), Cloud Scheduler for the two timed jobs and a persistent database. Configuration, the scheduler setup, the security model and the password-protected preview deploy are in [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Contributing

- Lint with `uv run ruff check` and `uv run ruff format`, and add a test with every change.
- CI runs lint, the secret scan and the tests on pushes to main and on every pull request; run `uv run pytest` before you open one.
- `scripts/secret_scan.sh` runs gitleaks over the history; never commit real nonprofit data or secrets.

## License

[MIT](LICENSE)
