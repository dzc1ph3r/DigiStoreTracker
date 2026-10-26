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
if [[ "$(git -C "$checkout" branch --show-current)" != main ]]; then
    echo 'Stopped: switch the prepared checkout to main before pushing.' >&2
    exit 1
fi
if [[ -n "$(git -C "$checkout" status --porcelain)" ]]; then
    echo 'Stopped: commit or resolve local changes in the prepared checkout before pushing.' >&2
    exit 1
fi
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
if git -C "$checkout" config --get remote.origin.url >/dev/null 2>&1; then
    existing_origin="$(git -C "$checkout" config --get remote.origin.url)"
    if [[ "$existing_origin" != "https://github.com/$repository.git" && "$existing_origin" != "git@github.com:$repository.git" ]]; then
        echo 'Stopped: origin does not match the requested repository.' >&2
        exit 1
    fi
else
    git -C "$checkout" remote add origin "https://github.com/$repository.git"
fi
# Keep remote commits, including repositories initialized from another snapshot.
# Credential settings apply only to these commands, never global Git settings.
authenticated_git() {
    git -C "$checkout" -c credential.helper= -c 'credential.helper=!gh auth git-credential' "$@"
}
remote_main="$(authenticated_git ls-remote --heads origin refs/heads/main)"
if [[ -n "$remote_main" ]]; then
    authenticated_git fetch origin refs/heads/main:refs/remotes/origin/main
    if ! git -C "$checkout" merge --no-edit --allow-unrelated-histories refs/remotes/origin/main; then
        # This checkout is a freshly prepared snapshot of the working project.
        # When its files conflict with the remote (often add/add conflicts
        # caused by independently initialized histories), keep the prepared
        # project version. Git still merges remote-only files and non-conflicting
        # changes, preserving the remote history without recurring manual work.
        mapfile -d '' -t conflicts < <(
            git -C "$checkout" diff --name-only --diff-filter=U -z
        )
        if [[ ${#conflicts[@]} -eq 0 ]]; then
            echo 'Merge failed without file conflicts; nothing was pushed.' >&2
            git -C "$checkout" merge --abort || true
            exit 1
        fi
        printf 'Resolving %s conflicting path(s) in favor of the prepared project snapshot.\n' "${#conflicts[@]}"
        for path in "${conflicts[@]}"; do
            git -C "$checkout" checkout --ours -- "$path"
            git -C "$checkout" add -- "$path"
        done
        if [[ -n "$(git -C "$checkout" ls-files -u)" ]]; then
            echo 'Some merge conflicts remain; nothing was pushed.' >&2
            exit 1
        fi
        git -C "$checkout" -c user.name='DigiBytes Push Script' \
            -c user.email='digibytes-push@users.noreply.github.com' \
            commit --no-edit -m "Merge remote-tracking branch 'refs/remotes/origin/main'"
    fi
fi
[[ "$(gh api "repos/$repository" --jq .private)" == true ]] || exit 1
authenticated_git push --set-upstream origin main
[[ "$(gh api "repos/$repository" --jq .private)" == true ]] || exit 1
printf 'Pushed all three app sources to private repository: https://github.com/%s\n' "$repository"
printf 'Build artifacts will appear under Actions when the platform workflows finish.\n'
