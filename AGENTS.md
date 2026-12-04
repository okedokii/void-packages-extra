# Repository rules
- Maintain a small source-packaging overlay; never vendor the void-packages repository or repackage upstream RPM/DEB/AppImage binaries for open-source applications.
- Pin upstream versions and archive SHA256; preserve dependency lockfiles. The initial checksum discovery is a temporary CI-only exception, never a release.
- Use GitHub-hosted CI, official Void containers and xbps-src. Do not execute public PRs on personal runners.
- Keep package-specific files under srcpkgs/<package>; use shared CI where possible.
- Keep Vulkan enabled for Handy, use Node.js instead of Bun, and preserve the upstream resource layout.
- Do not silently disable features, weaken permissions or claim runtime acceptance from compilation alone.
- Require green CI and runtime acceptance before publication. No credentials, signing keys or binaries in git. No automatic release or merge.
- Keep documentation and acceptance status current; increment revision after a published package changes.
