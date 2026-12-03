#!/usr/bin/env bash
# Fails when a change touches src/ without touching docs/process/STATE.md.
#
#   check-state-updated.sh <base-ref> <head-ref>
#
# The comparison starts at the merge base, so commits that arrived on the base branch in the
# meantime do not count as part of the change.
set -euo pipefail

base="${1:?usage: check-state-updated.sh <base-ref> <head-ref>}"
head="${2:?usage: check-state-updated.sh <base-ref> <head-ref>}"
changed="$(git diff --name-only "$base...$head")"

if ! printf '%s\n' "$changed" | grep -q -E '^src/'; then
  echo "process-check: no application code changed; nothing to record."
  exit 0
fi
if printf '%s\n' "$changed" | grep -q -x 'docs/process/STATE.md'; then
  echo "process-check: application code changed and docs/process/STATE.md was updated."
  exit 0
fi
echo "process-check: src/ changed, but docs/process/STATE.md did not." >&2
echo "Record the change in docs/process/STATE.md, or add the label skip-state when there is nothing to record and re-run this job." >&2
exit 1
