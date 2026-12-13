# Packaging and contribution rules

## Source packages
- Follow the upstream Void Linux [CONTRIBUTING.md](https://github.com/void-linux/void-packages/blob/master/CONTRIBUTING.md) and [Manual.md](https://github.com/void-linux/void-packages/blob/master/Manual.md).
- Keep this repository a small overlay. Do not vendor the void-packages tree or repackage upstream RPM, DEB or AppImage binaries of open-source applications.
- Each source package is self-contained under srcpkgs/<package>, with standard Void template, files/ and patches/ as needed; use the standard top-level subpackage symlinks.
- Prefer upstream build styles and helpers, system libraries and distribution dependencies. Avoid duplicate bundled libraries and unnecessary patches.
- For compiled applications, do not duplicate shared-library runtime dependencies in depends when XBPS shlib scanning resolves them automatically from the linked libraries. A build dependency on a -devel package alone is not proof of a runtime dependency; declare runtime-only tools, dynamically loaded libraries not detected by scanning, and other non-inferred requirements explicitly.
- Sort dependencies alphabetically within each dependency variable (hostmakedepends, makedepends, depends, checkdepends, and subpackage dependency lists), using case-insensitive ordering consistently.
- Prefer official versioned release tags or release archives over raw commit SHAs when a release tag exists. Use commit snapshots only when justified and document the reason.
- Keep the original upstream distfile name. Do not use the >filename rename syntax unless there is a concrete technical need, such as a filename collision or an unusable download name; document the exception.
- Do not set wrksrc when the default extraction directory suffices; use an explicit wrksrc only for a genuine upstream directory-name mismatch, not merely to accommodate a commit snapshot.
- Pin source versions and SHA256 in templates; preserve dependency lockfiles and verify downloads. CI must never generate or substitute template checksums. Avoid unpinned network access during builds; document temporary reproducibility limitations before upstream submission.
- Preserve upstream features unless a documented technical reason prevents them. Aim for glibc, musl and cross compilation; use standard archs, nocross and broken declarations only when justified.
- Use standard Void conventions for package metadata, licenses, dependencies, revision, install paths, permissions and tests. Do not weaken permissions or disable tests silently.
- Package-specific build logic belongs in the template, files or patches, not CI. If needed, put package-specific maintenance instructions in srcpkgs/<package>/AGENTS.md; omit these local instructions when submitting upstream. Do not create redundant local rule files.

## CI and workflow
- Keep the workflow and shared scripts package-agnostic. No hardcoded package names, versions, package-specific checks or dependencies.
- Use official Void containers, the pinned upstream tree, xbps-src and upstream common/travis scripts where compatible with an overlay. Use GitHub-hosted runners for public PRs, never personal runners.
- Keep GitHub Actions and artifact transfers on the Ubuntu runner; run Void build and lint commands inside official containers. Explicitly honor declared template restrictions; fail on every unexpected build error or missing expected XBPS package. Test CI logic without requiring a real package build.
- Cache only the pristine pinned upstream tree, keyed by its commit SHA. Apply the overlay only after extraction; never cache modified trees or build outputs in this cache.
- Check upstream master daily at 04:00 UTC; propose pin updates in a single reserved automation PR changing only ci/void-packages-revision. Build all overlay packages and automatically merge only this reserved PR after successful CI of the exact head on current main, with only the pin changed. Never bypass repository rules, automatically update package templates or publish packages.
- Keep CI and package changes in independent PRs and commits. Follow the commit formats in upstream CONTRIBUTING.md (Committing your changes). Make one commit per package, including its subpackages and supporting files; amend or squash review fixes before updating the existing PR with force-with-lease. Keep a single-package PR title identical to its commit subject, in English, with no extra prefixes or suffixes. Use `New package: <pkgname>-<version>` for new packages, `<pkgname>: update to <version>.` for version updates, `<pkgname>: <reason>` for modifications without a version change, and `<pkgname>: remove package` for removals (include the reason in the commit body). Keep CI deferral markers in the PR body, not the title. For necessary multi-package changes such as SONAME bumps, follow upstream's one-commit-per-package rule.
- Draft PRs and the [ci skip] marker defer CI; do not remove the marker or launch a build until authorized when the operator requests deferral.
- Require green CI and appropriate runtime acceptance before publication. A successful build alone is not runtime acceptance.
- Never commit credentials, signing keys or binary artifacts; do not publish automatically or automatically merge ordinary package/infrastructure PRs. Increment revision for packaging changes after release.
