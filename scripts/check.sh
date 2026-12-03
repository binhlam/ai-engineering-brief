#!/usr/bin/env bash
# Runs the checks that CI runs, on this machine. Docker is the only requirement.
#
#   scripts/check.sh          everything: workflow lint, tests with the coverage gate, prompt
#                             guard tests, the runtime image and the email layout tests
#   scripts/check.sh --quick  tests with the coverage gate only. For use while editing; it does
#                             not replace the full run.
#
# No check calls the model, reads a key or sends mail.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
quick=0
[ "${1:-}" = "--quick" ] && quick=1
docker info >/dev/null 2>&1 || { echo "Docker is not running." >&2; exit 2; }

# One run at a time on a machine: the images below have fixed names.
lock="${TMPDIR:-/tmp}/ai-engineering-brief-check.lock"
if ! mkdir "$lock" 2>/dev/null; then
  echo "Another scripts/check.sh is running (lock: $lock). Wait for it; remove the folder only if no run is active." >&2
  exit 3
fi
trap 'rmdir "$lock"' EXIT

step() { printf '\n== %s\n' "$1"; }

step "test image"
docker build -q --target test -t ai-engineering-brief:test . >/dev/null

step "tests with coverage (at least 90 %)"
docker run --rm ai-engineering-brief:test pytest -q --cov=brief --cov-fail-under=90 -p no:cacheprovider

if [ "$quick" = 1 ]; then
  printf '\nQuick checks passed. Run scripts/check.sh without --quick before opening a pull request.\n'
  exit 0
fi

step "workflow lint"
docker run --rm -v "$root:/repo" --workdir /repo rhysd/actionlint:1.7.7 -color
bash -n .github/scripts/notify-slack.sh
bash -n .github/scripts/check-state-updated.sh
for script in bin/brief scripts/*.sh; do bash -n "$script"; done

step "prompt versions and guard tests"
docker run --rm ai-engineering-brief:test python -c "from brief import prompts; [print(prompts.load(t)[2]) for t in prompts.SCHEMAS]"
docker run --rm ai-engineering-brief:test pytest -q tests/test_injection.py -p no:cacheprovider

step "runtime image"
docker build -q --target runtime -t ai-engineering-brief:check . >/dev/null
docker run --rm ai-engineering-brief:check run --help >/dev/null
docker run --rm --entrypoint python ai-engineering-brief:check -c "import anthropic, brief.llm.anthropic_api, boto3, langfuse, brief.mail.ses, brief.store, brief.notify, brief.observe"

step "email layout tests"
docker build -q --target uitest -t ai-engineering-brief:uitest . >/dev/null
mkdir -p artifacts/ui
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$root/artifacts/ui:/artifacts" ai-engineering-brief:uitest

printf '\nAll checks passed.\n'
