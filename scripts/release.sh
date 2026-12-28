#!/usr/bin/env bash
# Record a production deploy as a GitHub release, public like the repo.
#
#   scripts/release.sh [REVISION]     (scripts/deploy_production.sh runs it after a deploy)
#
# The tag is the day in Los Angeles, 2026-12-27, then 2026-12-27.2 for a second deploy that
# day. The notes are the titles of the pull requests merged since the last release, so write
# those titles for people. Only main's own commits: anything else is refused, as is a
# checkout with changes. A commit already released gets no second release. DRY_RUN=1 prints
# the release instead of making it.
set -euo pipefail
cd "$(dirname "$0")/.."

revision="${1:-}"
if [ -n "$(git status --porcelain)" ]; then
	echo "release: this checkout has changes that main doesn't" >&2
	exit 1
fi
git fetch -q --tags origin main
sha="$(git rev-parse HEAD)"
if ! git merge-base --is-ancestor "$sha" origin/main; then
	echo "release: $sha is not on main" >&2
	exit 1
fi
done_as="$(git tag --points-at "$sha" --list '20*' | head -n 1)"
if [ -n "$done_as" ]; then
	echo "release: this commit is already $done_as"
	exit 0
fi

day="$(TZ=America/Los_Angeles date +%F)"
tag="$day"
n=2
while git rev-parse -q --verify "refs/tags/$tag" >/dev/null; do
	tag="$day.$n"
	n=$((n + 1))
done
last="$(git describe --tags --abbrev=0 --match '20*' "$sha" 2>/dev/null || true)"

notes="On the live site since $day."
[ -z "$revision" ] || notes="$notes Cloud Run revision \`$revision\`."
set -- "$tag" --target "$sha" --title "$tag" --latest --notes "$notes"
# no earlier release: GitHub would list every pull request since the start
[ -z "$last" ] || set -- "$@" --generate-notes --notes-start-tag "$last"
if [ "${DRY_RUN:-}" = 1 ]; then
	echo "gh release create $*"
	exit 0
fi
gh release create "$@"
