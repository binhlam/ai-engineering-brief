#!/usr/bin/env bash
# Copies the Claude API key from a local env file to the SSM parameter the ECS task reads, and
# blanks the parameter of the removed Gemini adapter if it still exists.
#
#   infra/set_model_key.sh [env-file]        default: .env of this repository
#
# The key goes to the AWS CLI on stdin: it is never printed and never part of a command line.
# Needs AWS credentials that may write /ai-brief/* parameters in eu-central-1.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="${1:-$root/.env}"
region="${AWS_REGION:-eu-central-1}"
[ -f "$env_file" ] || { echo "No env file at $env_file" >&2; exit 1; }

# Accepts an optional "export", quotes and surrounding spaces; a value with a space or a "#" in
# it is refused instead of being stored as a broken key.
key="$(sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?ANTHROPIC_API_KEY=//p' "$env_file" | tail -n 1 \
  | tr -d '"'"'"'\r' | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//')"
[ -n "$key" ] || { echo "ANTHROPIC_API_KEY is empty in $env_file" >&2; exit 1; }
case "$key" in *[[:space:]]*|*'#'*)
  echo "ANTHROPIC_API_KEY in $env_file contains a space or a comment; put the key alone on its line" >&2; exit 1 ;;
esac

printf '%s' "$key" | aws ssm put-parameter --region "$region" --name /ai-brief/ANTHROPIC_API_KEY \
  --type SecureString --overwrite --value file:///dev/stdin --query Version --output text >/dev/null
echo "Stored /ai-brief/ANTHROPIC_API_KEY (${#key} characters). The next task start reads it."

# The old provider's key is blanked in the same step on purpose: once this script has run, no
# deployed revision can call that provider again.
if old="$(aws ssm get-parameter --region "$region" --name /ai-brief/GEMINI_API_KEY --query Parameter.Name --output text 2>&1)"; then
  aws ssm put-parameter --region "$region" --name /ai-brief/GEMINI_API_KEY --type SecureString \
    --overwrite --value UNSET --query Version --output text >/dev/null
  echo "Overwrote /ai-brief/GEMINI_API_KEY with UNSET. Run terraform apply to delete the parameter."
elif ! printf '%s' "$old" | grep -q ParameterNotFound; then
  echo "Could not check /ai-brief/GEMINI_API_KEY; it was not changed. AWS said: $old" >&2
  exit 1
fi
