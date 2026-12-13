# void-packages-extra

Experimental source-built XBPS packages for Void Linux. A small overlay, not a fork or a binary mirror of void-packages.

## Build

CI uses the official Void architecture matrix, containers and the upstream
common/travis scripts from the revision pinned in ci/void-packages-revision.
It selects packages whose templates or supporting files changed; changes
to CI rebuild all overlay packages. Draft PRs and PRs containing
`[ci skip]` in their title or body do not run the build or lint jobs.
Remove the marker or mark a draft ready for review to enable CI.
Manual workflow dispatch builds all packages on the selected ref.

All GitHub Actions run on the Ubuntu host, including artifact transfers;
only linting and building run in official Void containers. The build evaluates
template restrictions for the target, uses xbps-src dependency sorting and
strict build flags, and requires every expected source/subpackage XBPS file
at its exact version. Unexpected nonzero exit codes or missing files fail CI.
The workflow uploads unsigned XBPS files and SHA256SUMS.
The clean shallow upstream checkout is cached by its pinned commit SHA.
A single plan job restores or fetches it and shares an archive with all
lint/build jobs; overlay files, sources and build outputs are not cached.
A new upstream revision creates a new cache. GitHub cache scope and eviction
rules apply; a cache miss causes a fresh shallow fetch.

Infrastructure tests run with Python unittest in the planning job, without
building a real package. Run locally with `python3 -m unittest discover -s ci/tests -v`.
The final Verify build job requires all applicable lint/build jobs to pass.

## Upstream updates

The Update upstream workflow checks upstream master daily at 04:00 UTC
(or on manual dispatch from main). If the pinned SHA changes, it opens
or updates a single PR from the reserved automation/update-upstream
branch. Only ci/void-packages-revision is changed. The workflow explicitly
dispatches Check build on that branch to test all overlay packages; the
ordinary PR checks may separately require GitHub approval. Merge upstream
update automatically merges the automation PR after the dispatched build
succeeds, only if the verified SHA still matches the PR, its parent is
current main, and its sole change is the revision file. Failed or stale
builds are not merged. Normal package and CI PRs still require manual
merge. No automatic publishing. Repository branch rules are respected.

Enable Settings > Actions > General > Workflow permissions >
Allow GitHub Actions to create and approve pull requests for the updater.
It uses the built-in GITHUB_TOKEN with job-scoped write permissions;
no personal access token or other secret is needed.

An empty overlay or unsupported architecture
does not require a package artifact.

For local builds, check out the pinned void-packages revision, copy the
source-package directory and any subpackage symlinks into srcpkgs, run
`./xbps-src binary-bootstrap`, then `./xbps-src pkg <package>`.

See [AGENTS.md](AGENTS.md) for common packaging and contribution rules.
