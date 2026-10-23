#!/usr/bin/env bash
# Create a private repository and push the prepared source without force-pushing.
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
command -v gh >/dev/null || { echo 'Install GitHub CLI first.' >&2; exit 1; }
command -v git >/dev/null || { echo 'Install Git first.' >&2; exit 1; }
# Authentication happens through GitHub CLI; do not put tokens in this script.
owner="$(gh api user --jq .login)"
repository="${1:-$owner/DigiStoreTracker}"
if [[ ! "$repository" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    echo 'Use owner/repository for the repository name.' >&2
    exit 1
fi
checkout="${2:-}"
if [[ -z "$checkout" ]]; then
    checkout="$(python3 "$project_root/scripts/prepare-github.py")"
fi
checkout="$(cd -- "$checkout" && pwd)"
git -C "$checkout" rev-parse --verify HEAD >/dev/null
api_error="$(mktemp)"
trap 'rm -f -- "$api_error"' EXIT
if privacy="$(gh api "repos/$repository" --jq .private 2>"$api_error")"; then
    [[ "$privacy" == true ]] || { echo 'Stopped: the destination repository is not private.' >&2; exit 1; }
else
    if [[ "$(cat "$api_error")" == *'HTTP 404'* ]]; then
        gh repo create "$repository" --private --description 'DigiBytes inventory and finance apps for Linux, Windows, and Android'
    else
        echo 'Cannot verify repository access; nothing was pushed.' >&2
        cat "$api_error" >&2
        exit 1
    fi
fi
# Verify privacy again immediately before attaching the remote and pushing.
[[ "$(gh api "repos/$repository" --jq .private)" == true ]] || exit 1
if git -C "$checkout" remote get-url origin >/dev/null 2>&1; then
    existing_origin="$(git -C "$checkout" remote get-url origin)"
    if [[ "$existing_origin" != "https://github.com/$repository.git" && "$existing_origin" != "git@github.com:$repository.git" ]]; then
        echo 'Stopped: origin does not match the requested repository.' >&2
        exit 1
    fi
else
    git -C "$checkout" remote add origin "https://github.com/$repository.git"
fi
# Use gh's credential helper for this push without changing global Git settings.
git -C "$checkout" -c credential.helper= -c 'credential.helper=!gh auth git-credential' push --set-upstream origin main
[[ "$(gh api "repos/$repository" --jq .private)" == true ]] || exit 1
printf 'Pushed all three app sources to private repository: https://github.com/%s\n' "$repository"
printf 'Build artifacts will appear under Actions when the platform workflows finish.\n'
