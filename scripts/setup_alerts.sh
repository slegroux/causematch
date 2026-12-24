#!/usr/bin/env bash
# Production's alerts in Cloud Monitoring, all emailed to one address:
#
#   ALERT_EMAIL=<address> scripts/setup_alerts.sh          # says what it would create
#   ALERT_EMAIL=<address> scripts/setup_alerts.sh --apply  # creates what is missing
#
# - email limit reached: sign-ups, notices or sign-in links are being dropped
# - Gmail refused to send: a revoked app password, or Google's own daily limit
# - server errors: a 5xx answer from the service
# - site down: /login fails from several places (an uptime check every 5 minutes)
#
# What each means and what to do: docs/OPERATIONS.md, Alerts. Safe to run again: anything
# that exists under its name is left as it is, so to change one, delete it in the console
# first. The monthly budget is separate (billing, not monitoring).
#
# PROJECT [causematch-la], REGION [us-west1] and SERVICE [causematch] as in
# deploy_production.sh.
set -euo pipefail

PROJECT="${PROJECT:-causematch-la}"
REGION="${REGION:-us-west1}"
SERVICE="${SERVICE:-causematch}"
ALERT_EMAIL="${ALERT_EMAIL:-}"
APPLY=0
case "${1:-}" in
--apply) APPLY=1 ;;
"") ;;
*)
	echo "unknown argument $1 (only --apply)" >&2
	exit 1
	;;
esac
case "$ALERT_EMAIL" in
*[\ \",]* | "")
	echo "set ALERT_EMAIL, the one address alerts go to" >&2
	exit 1
	;;
*@*.*) ;;
*)
	echo "ALERT_EMAIL is not an address" >&2
	exit 1
	;;
esac

name="$(gcloud projects describe "$PROJECT" --format 'value(name)' 2>/dev/null)" || name=""
if [ "$name" != "Causematch" ]; then
	echo "project $PROJECT is not the one named Causematch (got '$name'): refusing" >&2
	exit 1
fi
url="$(gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" \
	--format 'value(status.url)')"
host="${url#https://}"

CHANNEL="Causematch alerts"
CHECK="$SERVICE-login"
channel="$(gcloud beta monitoring channels list --project "$PROJECT" \
	--filter "displayName=\"$CHANNEL\"" --format 'value(name)')"
if [ -z "$channel" ]; then
	echo "create: email channel '$CHANNEL'"
	if [ "$APPLY" = 1 ]; then
		channel="$(gcloud beta monitoring channels create --project "$PROJECT" --type email \
			--display-name "$CHANNEL" --channel-labels "email_address=$ALERT_EMAIL" \
			--format 'value(name)')"
	fi
fi

check="$(gcloud monitoring uptime list-configs --project "$PROJECT" \
	--filter "displayName=\"$CHECK\"" --format 'value(name)')"
if [ -z "$check" ]; then
	echo "create: uptime check '$CHECK' on /login"
	if [ "$APPLY" = 1 ]; then
		check="$(gcloud monitoring uptime create "$CHECK" --project "$PROJECT" \
			--resource-type uptime-url --resource-labels "host=$host,project_id=$PROJECT" \
			--protocol https --path /login --period 5 --timeout 30 \
			--format 'value(name)')"
	fi
fi
check_id="${check##*/}"

existing="$(gcloud monitoring policies list --project "$PROJECT" --format 'value(displayName)')"

policy() { # policy NAME DOCUMENTATION CONDITION_JSON STRATEGY_JSON
	if printf '%s\n' "$existing" | grep -qxF "$1"; then
		echo "exists: alert '$1'"
		return
	fi
	echo "create: alert '$1'"
	[ "$APPLY" = 1 ] || return 0
	json="{
		\"displayName\": \"$1\", \"combiner\": \"OR\", \"enabled\": true,
		\"documentation\": {\"content\": \"$2 See docs/OPERATIONS.md, Alerts.\", \"mimeType\": \"text/markdown\"},
		\"notificationChannels\": [\"$channel\"],
		\"alertStrategy\": $4,
		\"conditions\": [$3]}"
	# on one line: gcloud reads it as YAML, which refuses the tabs above
	gcloud monitoring policies create --project "$PROJECT" --format 'value(name)' \
		--policy "$(printf '%s' "$json" | tr '\t\n' '  ')"
}

# The app's own log lines. At most one email an hour for each.
LOGS='resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"'"$SERVICE"'\"'
closes='{"autoClose": "1800s"}'
hourly='{"autoClose": "1800s", "notificationRateLimit": {"period": "3600s"}}'

policy "Causematch: email limit reached" \
	"Emails are being dropped: sign-ups, notices or sign-in links." \
	"{\"displayName\": \"an email ceiling in the log\", \"conditionMatchedLog\": {\"filter\":
	\"$LOGS AND textPayload:\\\"rate limit reached\\\" AND (textPayload:\\\"email-smtp\\\" OR textPayload:\\\"signup-all\\\")\"}}" \
	"$hourly"

policy "Causematch: Gmail refused to send" \
	"Gmail refused the app password or a message." \
	"{\"displayName\": \"an SMTP refusal in the log\", \"conditionMatchedLog\": {\"filter\":
	\"$LOGS AND (textPayload:\\\"SMTPAuthenticationError\\\" OR textPayload:\\\"SMTPSenderRefused\\\" OR textPayload:\\\"SMTPDataError\\\")\"}}" \
	"$hourly"

policy "Causematch: server errors" \
	"Visitors got a 5xx page." \
	"{\"displayName\": \"any 5xx in 5 minutes\", \"conditionThreshold\": {\"filter\":
	\"$LOGS AND metric.type=\\\"run.googleapis.com/request_count\\\" AND metric.labels.response_code_class=\\\"5xx\\\"\",
	\"aggregations\": [{\"alignmentPeriod\": \"300s\", \"perSeriesAligner\": \"ALIGN_DELTA\", \"crossSeriesReducer\": \"REDUCE_SUM\"}],
	\"comparison\": \"COMPARISON_GT\", \"thresholdValue\": 0, \"duration\": \"0s\"}}" \
	"$closes"

policy "Causematch: site down" \
	"/login did not answer from more than one place." \
	"{\"displayName\": \"/login fails\", \"conditionThreshold\": {\"filter\":
	\"resource.type=\\\"uptime_url\\\" AND metric.type=\\\"monitoring.googleapis.com/uptime_check/check_passed\\\" AND metric.labels.check_id=\\\"$check_id\\\"\",
	\"aggregations\": [{\"alignmentPeriod\": \"600s\", \"perSeriesAligner\": \"ALIGN_NEXT_OLDER\", \"crossSeriesReducer\": \"REDUCE_COUNT_FALSE\", \"groupByFields\": [\"resource.label.host\"]}],
	\"comparison\": \"COMPARISON_GT\", \"thresholdValue\": 1, \"duration\": \"300s\"}}" \
	"$closes"

[ "$APPLY" = 1 ] || echo "nothing changed: run again with --apply"
