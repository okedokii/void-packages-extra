# void-packages-extra

Experimental source-built XBPS packages for Void Linux. A small overlay, not a fork or a binary mirror of void-packages.

## Build

CI uses the official Void architecture matrix, containers and the upstream
common/travis scripts from the current upstream master SHA resolved once
per build run.
It selects packages whose templates or supporting files changed; changes
to CI rebuild all overlay packages. Draft PRs and PRs containing
`[ci skip]` in their title or body do not run the build or lint jobs.
Remove the marker or mark a draft ready for review to enable CI.
Use `[ci arch=x86_64]` (or comma-separated architectures) on its own line
in the PR body to limit the matrix. Manual workflow dispatch accepts
`packages` and `architectures`, each defaulting to `all`.

All GitHub Actions run on the Ubuntu host, including artifact transfers;
only linting and building run in official Void containers. The build evaluates
template restrictions for the target, uses xbps-src dependency sorting and
strict build flags with standard dependency resolution, and requires every
expected source/subpackage XBPS file
at its exact version. Unexpected nonzero exit codes or missing files fail CI.
The workflow uploads unsigned XBPS files and SHA256SUMS.
The clean shallow upstream checkout is cached by its resolved commit SHA.
A single plan job restores or fetches it and shares an archive with all
lint/build jobs; overlay files, sources and build outputs are not cached.
A new upstream revision creates a new cache. GitHub cache scope and eviction
rules apply; a cache miss causes a fresh shallow fetch.

Infrastructure tests run with Python unittest in the planning job, without
building a real package. Run locally with `python3 -m unittest discover -s ci/tests -v`.
The final Verify build job requires all applicable lint/build jobs to pass.
Partial runs report Verify selected build instead.

An empty overlay or unsupported architecture
does not require a package artifact.

For local builds, check out the current void-packages master, copy the
source-package directory and any subpackage symlinks into srcpkgs, run
`./xbps-src binary-bootstrap`, then `./xbps-src pkg <package>`.

See [AGENTS.md](AGENTS.md) for common packaging and contribution rules.
