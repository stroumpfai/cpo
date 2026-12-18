#!/usr/bin/env bash
# Run the SonarQube analysis for the CPO project.
# Usage:  SONAR_TOKEN=<your token> bash scripts/sonar.sh
#
# SONAR_TOKEN is required and has no default: a token must never be committed.
# Create one in SonarQube under My Account -> Security, then export it from your
# shell profile (or a gitignored .env you source yourself).
#
# Optional overrides:
#   SONAR_HOST_URL  (default: http://localhost:9000)
#   SONAR_PROJECT   (default: cpo)

set -euo pipefail

if [[ -z "${SONAR_TOKEN:-}" ]]; then
  echo "error: SONAR_TOKEN is not set." >&2
  echo "Create a token in SonarQube (My Account -> Security) and run:" >&2
  echo "  SONAR_TOKEN=<your token> bash scripts/sonar.sh" >&2
  exit 1
fi

export SONAR_HOST_URL="${SONAR_HOST_URL:-http://localhost:9000}"
SONAR_PROJECT="${SONAR_PROJECT:-cpo}"

# pysonar reads SONAR_TOKEN and SONAR_HOST_URL from the environment itself, so the
# token is not passed as an argument (arguments are visible to other users via ps).
pysonar --sonar-project-key="$SONAR_PROJECT"
