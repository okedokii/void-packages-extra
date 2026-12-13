#!/bin/bash
set -euo pipefail

pin=ci/void-packages-revision
branch=automation/update-upstream
upstream=https://github.com/void-linux/void-packages.git
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"

# This job must run from trusted main, never from a pull request.
test "$(git symbolic-ref --short HEAD)" = main
base=$(git rev-parse HEAD)
current=$(cat "$pin")
latest=$(git ls-remote --exit-code "$upstream" refs/heads/master | cut -f1)
[[ "$current" =~ ^[0-9a-f]{40}$ && "$latest" =~ ^[0-9a-f]{40}$ ]]

if [[ "$latest" == "$current" ]]; then
    echo "Upstream is already current: $current"
    exit 0
fi

pr=$(gh pr list --repo "$repo" --base main --head "$branch" --state open \
    --json number,isCrossRepository --jq '[.[] | select(.isCrossRepository == false)][0].number // empty')
remote=$(git ls-remote --heads origin "refs/heads/$branch" | cut -f1)
head=
if [[ -n "$remote" ]]; then
    git fetch --no-tags origin "refs/heads/$branch"
    head=$(git rev-parse FETCH_HEAD)
    test "$head" = "$remote"
    # This branch is reserved for automation. Refuse to overwrite other edits.
    ancestor=$(git merge-base "$base" "$head")
    changed=$(git diff --name-only "$ancestor" "$head")
    if [[ -n "$changed" && "$changed" != "$pin" ]]; then
        echo "Unexpected changes on $branch; refusing to overwrite." >&2
        exit 1
    fi
fi

if [[ -z "$head" ]] ||
   [[ "$(git show "$head:$pin")" != "$latest" ]] ||
   [[ "$(git rev-parse "$head^")" != "$base" ]]; then
    git config user.name "github-actions[bot]"
    git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
    git switch -C "$branch" "$base"
    printf '%s\n' "$latest" > "$pin"
    git add -- "$pin"
    git commit -m "ci: update pinned void-packages revision"
    head=$(git rev-parse HEAD)
    git push --force-with-lease="refs/heads/$branch:$remote" origin "HEAD:refs/heads/$branch"
fi

body=$(printf 'Update the pinned upstream void-packages revision.\n\n- Previous: %s\n- Proposed: %s\n- Upstream comparison: https://github.com/void-linux/void-packages/compare/%s...%s\n\nAll overlay packages are selected for CI. Automatically merged only after the verified build succeeds.' "$current" "$latest" "$current" "$latest")
if [[ -z "$pr" ]]; then
    gh pr create --repo "$repo" --base main --head "$branch" \
        --title "ci: update pinned void-packages revision" --body "$body"
else
    gh pr edit "$pr" --repo "$repo" --body "$body"
fi

# GITHUB_TOKEN-generated PR events can require approval. Explicitly dispatch
# the read-only build workflow on the update branch. Do not duplicate runs
# for an unchanged head (and retry on a subsequent day if dispatch failed).
runs=$(gh run list --repo "$repo" --workflow build.yml --branch "$branch" \
    --commit "$head" --event workflow_dispatch --limit 1 \
    --json databaseId --jq 'length')
if [[ "$runs" == 0 ]]; then
    gh workflow run build.yml --repo "$repo" --ref "$branch"
fi
