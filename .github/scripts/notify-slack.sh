#!/usr/bin/env bash
# Post one CI/CD event to Slack. Every stage has its own icon and colour bar, so the channel
# reads as a timeline (same layout as the run notice of the container, src/brief/notify.py):
#   ci-started      checks are running for a pull request or for a push to main
#   ci-result       the checks passed or failed
#   deploying       the deployment to AWS has started
#   deploy-result   the deployment succeeded, failed or was cancelled
#   deploy-skipped  the AWS side is not configured (no AWS_DEPLOY_ROLE_ARN); nothing was deployed
# Icons are the workspace's shared custom emoji for deployment channels, the same set the Portfolio
# repository uses: :ci-running: :ci-passed: :ci-failed: :ci-skipped: :pr-merged: :deploy-live:
# :deploy-failed: (only :rocket: is built in). Use this set in every deployment channel.
# Usage: notify-slack.sh <stage>. Reads SLACK_BOT_TOKEN and SLACK_CHANNEL; without them it skips.
# A Slack problem never fails the pipeline.
set -u
stage="${1:?stage}"

if [ -z "${SLACK_BOT_TOKEN:-}" ] || [ -z "${SLACK_CHANNEL:-}" ]; then
  echo "SLACK_BOT_TOKEN or SLACK_CHANNEL is not configured. Skipping the Slack notification."
  exit 0
fi

event="${GITHUB_EVENT_NAME:-}"
branch="${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}}"
target="${GITHUB_BASE_REF:-${GITHUB_REF_NAME:-}}"
sha="${COMMIT_SHA:-${GITHUB_SHA:-}}"
subject="$(printf '%s' "${COMMIT_MESSAGE:-}" | head -n 1 | cut -c1-150)"
pr_number="${PR_NUMBER:-}"
pr_title="${PR_TITLE:-}"
pr_url="${PR_URL:-}"

# A merge commit names its pull request; its title is the third line of the message.
if [ -z "$pr_number" ] && printf '%s' "$subject" | grep -Eq '^Merge pull request #[0-9]+'; then
  pr_number="$(printf '%s' "$subject" | sed -E 's/^Merge pull request #([0-9]+).*/\1/')"
  pr_title="$(printf '%s' "${COMMIT_MESSAGE:-}" | sed -n '3p' | cut -c1-150)"
  pr_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/pull/${pr_number}"
fi
what="${pr_title:-$subject}"
if [ -n "$pr_number" ]; then label="PR #${pr_number}"; else label="${sha:0:7}"; fi

# One line per check, as in the checks list of a pull request.
line() {
  case "$2" in
    success) echo ":ci-passed:  *$1*  passed" ;;
    failure) echo ":ci-failed:  *$1*  failed" ;;
    cancelled) echo ":ci-skipped:  *$1*  cancelled" ;;
    skipped) echo ":ci-skipped:  *$1*  skipped" ;;
    running) echo ":ci-running:  *$1*  running" ;;
    *) echo ":ci-skipped:  *$1*  waiting" ;;
  esac
}
checks() {
  printf '%s\n%s\n%s\n%s' "$(line lint "$1")" "$(line test "$2")" "$(line ui "$3")" "$(line prompt-check "$4")"
}

YELLOW="#d4a72c"; GREEN="#1f883d"; RED="#cf222e"; PURPLE="#8250df"; BLUE="#0969da"; GREY="#6e7781"
case "$stage" in
  ci-started)
    lines="$(checks running running running running)"
    if [ "$event" = "pull_request" ]; then
      icon=":ci-running:"; color="$YELLOW"; headline="CI is running for ${label}"
      sub="Nothing is deployed from a pull request."
    else
      icon=":pr-merged:"; color="$PURPLE"; headline="${label} merged into ${target}"
      [ -z "$pr_number" ] && headline="${label} pushed to ${target}"
      sub="Checks run on ${target}. The deployment starts when they pass."
      lines="${lines}
$(line deploy waiting)"
    fi ;;
  ci-result)
    lines="$(checks "${LINT:-}" "${TEST:-}" "${UI:-}" "${PROMPT:-}")"
    checks_ok=false
    [ "${LINT:-}" = "success" ] && [ "${TEST:-}" = "success" ] && [ "${UI:-}" = "success" ] && [ "${PROMPT:-}" = "success" ] && checks_ok=true
    # A run replaced by a newer push is cancelled, not failed: say so in grey instead of raising a red alarm.
    any_failed=false; any_cancelled=false
    for r in "${LINT:-}" "${TEST:-}" "${UI:-}" "${PROMPT:-}"; do
      [ "$r" = "failure" ] && any_failed=true
      [ "$r" = "cancelled" ] && any_cancelled=true
    done
    if ! $checks_ok && ! $any_failed && $any_cancelled; then
      icon=":ci-skipped:"; color="$GREY"; headline="CI run cancelled for ${label}"; sub="Usually replaced by a newer push; see the newer run."
    elif [ "$event" = "pull_request" ]; then
      if $checks_ok; then
        icon=":ci-passed:"; color="$GREEN"; headline="CI passed for ${label}"; sub="The pull request is ready to review and merge."
      else
        icon=":ci-failed:"; color="$RED"; headline="CI failed for ${label}"; sub="Open the workflow run to see the failing check."
      fi
    elif $checks_ok; then
      icon=":ci-passed:"; color="$GREEN"; headline="CI passed on ${target} for ${label}"; sub="The deployment job starts now."
    else
      icon=":ci-failed:"; color="$RED"; headline="Checks failed on ${target}, nothing was deployed"; sub="AWS still runs the previous image."
    fi ;;
  deploying)
    icon=":rocket:"; color="$BLUE"; headline="Deploying ${label} to AWS"
    sub="Building the arm64 image, pushing it to ECR and registering a new task definition revision."
    lines="$(line deploy running)" ;;
  deploy-result)
    lines="$(line deploy "${DEPLOY:-}")"
    [ -n "${IMAGE_TAG:-}" ] && lines="${lines}
:package:  image \`${IMAGE_TAG}\`"
    [ -n "${TASK_DEFINITION:-}" ] && lines="${lines}
:page_facing_up:  task definition \`${TASK_DEFINITION}\`"
    [ "${RUN_TEST:-false}" = "true" ] && lines="${lines}
$(line "test run of the task ([AWS TEST] mail)" "${TEST_RUN:-}")"
    if [ "${DEPLOY:-}" = "success" ]; then
      icon=":deploy-live:"; color="$GREEN"; headline="${label} is deployed to AWS"
      sub="The image is in ECR and a new task definition revision is registered."
    elif [ "${DEPLOY:-}" = "cancelled" ]; then
      icon=":ci-skipped:"; color="$GREY"; headline="Deployment of ${label} was cancelled"; sub="Check which steps had already run."
    else
      icon=":deploy-failed:"; color="$RED"; headline="Deployment of ${label} failed"
      sub="The scheduled task keeps the last registered revision. Check the workflow run."
    fi ;;
  deploy-skipped)
    icon=":ci-skipped:"; color="$GREY"; headline="Deployment of ${label} skipped: AWS is not configured"
    sub="The repository variable AWS_DEPLOY_ROLE_ARN is not set. Nothing was built or deployed."
    lines="$(line deploy skipped)" ;;
  *)
    echo "Unknown stage: $stage"; exit 0 ;;
esac

run_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"
commit_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/commit/${sha}"
links="<${commit_url}|${sha:0:7}> by ${GITHUB_ACTOR:-unknown} · <${run_url}|workflow run>"
[ -n "$pr_url" ] && links="<${pr_url}|${label}> · ${links}"

# Label line and headline as in the other report channels; the details sit behind a colour bar.
# Buttons: "Open PR #N" when the event belongs to a pull request (on a phone it opens the GitHub
# app) and "Open workflow run" always.
payload="$(jq -n \
  --arg channel "$SLACK_CHANNEL" --arg text "$headline" --arg color "$color" \
  --arg kicker "AI BRIEF · $(printf '%s' "$branch" | tr '[:lower:]' '[:upper:]' | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')" \
  --arg headline "$icon  $headline" --arg sub "$sub" --arg lines "$lines" --arg what "$what" --arg links "$links" \
  --arg pr_url "$pr_url" --arg pr_label "$label" --arg run_url "$run_url" \
  '{channel:$channel, text:$text, unfurl_links:false, unfurl_media:false,
    blocks: [
      {type:"context", elements:[{type:"mrkdwn", text:$kicker}]},
      {type:"header", text:{type:"plain_text", text:$headline[0:150], emoji:true}}],
    attachments: [{color:$color, fallback:$text, blocks: (
      (if $what != "" then [{type:"section", text:{type:"mrkdwn", text:("*" + ($what | gsub("&";"&amp;") | gsub("<";"&lt;") | gsub(">";"&gt;")) + "*\n" + $sub)}}]
       else [{type:"section", text:{type:"mrkdwn", text:$sub}}] end)
      + [{type:"section", text:{type:"mrkdwn", text:$lines}},
         {type:"context", elements:[{type:"mrkdwn", text:$links}]},
         {type:"actions", elements: (
           (if $pr_url != "" then [{type:"button", action_id:"open_pr", url:$pr_url,
              text:{type:"plain_text", text:("Open " + $pr_label), emoji:true}}] else [] end)
           + [{type:"button", action_id:"open_run", url:$run_url,
              text:{type:"plain_text", text:"Open workflow run", emoji:true}}])}])}]}')"

if [ "${NOTIFY_DRY_RUN:-}" = "1" ]; then   # print the message instead of posting it (local check)
  printf '%s\n' "$payload"
  exit 0
fi

response="$(curl -sS --max-time 20 -X POST https://slack.com/api/chat.postMessage \
  -H "Authorization: Bearer $SLACK_BOT_TOKEN" -H "Content-Type: application/json; charset=utf-8" \
  --data "$payload")" || { echo "Slack was not reachable. The notification was not sent."; exit 0; }
if [ "$(printf '%s' "$response" | jq -r '.ok')" = "true" ]; then
  echo "Posted to Slack: $headline ($(printf '%s' "$response" | jq -r '.ts'))"
else
  echo "Slack refused the notification: $(printf '%s' "$response" | jq -r '.error')"
fi
exit 0
