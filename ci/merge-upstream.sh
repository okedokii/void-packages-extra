#!/bin/bash
set -euo pipefail

pin=ci/void-packages-revision
branch=automation/update-upstream
repo="${GITHUB_REPOSITORY:?}"
sha="${VERIFIED_SHA:?}"
run="${VERIFIED_RUN_ID:?}"
[[ "$sha" =~ ^[0-9a-f]{40}$ && "$run" =~ ^[0-9]+$ ]]

# Never execute code or consume artifacts from the branch being merged.
# Recheck the successful run through the API, not just the event payload.
gh api "repos/$repo/actions/runs/$run" | jq -e \
    --arg repo "$repo" --arg branch "$branch" --arg sha "$sha" \
    '.conclusion == "success" and .event == "workflow_dispatch"
     and .path == ".github/workflows/build.yml"
     and .head_repository.full_name == $repo
     and .head_branch == $branch and .head_sha == $sha' >/dev/null

# A successful workflow alone is insufficient if its real jobs were skipped.
gh api --paginate "repos/$repo/actions/runs/$run/jobs?filter=latest&per_page=100" --slurp |
    jq -e 'map(.jobs) | add |
        any(.name == "Verify build" and .conclusion == "success")' >/dev/null

pr=$(gh pr list --repo "$repo" --base main --head "$branch" --state open \
    --json number,headRefOid,isCrossRepository,isDraft \
    --jq '[.[] | select(.isCrossRepository == false and .isDraft == false)][0] // empty')
if [[ -z "$pr" ]]; then
    echo "No open automation PR."
    exit 0
fi
number=$(jq -r '.number' <<< "$pr")
if [[ "$(jq -r '.headRefOid' <<< "$pr")" != "$sha" ]]; then
    echo "Automation PR changed after the verified build; not merging."
    exit 0
fi

# The only allowed difference is a new pin, on top of current main.
git fetch --no-tags origin refs/heads/main
base=$(git rev-parse FETCH_HEAD)
git fetch --no-tags origin "refs/heads/$branch"
if [[ "$(git rev-parse FETCH_HEAD)" != "$sha" ]]; then
    echo "Automation branch moved; not merging."
    exit 0
fi
if [[ "$(git show -s --format=%P "$sha")" != "$base" ]]; then
    echo "Main changed after the build; the next updater run must rebase and test."
    exit 0
fi
test "$(git diff --name-only "$base" "$sha")" = "$pin"
old=$(git show "$base:$pin")
new=$(git show "$sha:$pin")
[[ "$old" =~ ^[0-9a-f]{40}$ && "$new" =~ ^[0-9a-f]{40}$ && "$old" != "$new" ]]
test "$(git cat-file -s "$sha:$pin")" = 41
test "$(git ls-tree "$base" -- "$pin" | cut -d ' ' -f1)" = 100644
test "$(git ls-tree "$sha" -- "$pin" | cut -d ' ' -f1)" = 100644

# Recheck the base immediately before merging. Do not bypass repository rules.
if [[ "$(git ls-remote origin refs/heads/main | cut -f1)" != "$base" ]]; then
    echo "Main moved; not merging a stale build."
    exit 0
fi
gh pr merge "$number" --repo "$repo" --merge --match-head-commit "$sha"
