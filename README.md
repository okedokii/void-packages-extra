# void-packages-extra

Experimental source-built XBPS packages for Void Linux. This is a small overlay, not a fork or a binary mirror of void-packages.

| Package | Version | Initial target | Status |
| --- | --- | --- | --- |
| handy | 0.10.2 | x86_64 glibc, Vulkan | Experimental; first CI build pending |

## Build

GitHub Actions uses the official Void glibc container, a pinned void-packages commit and xbps-src. It uploads unsigned XBPS artifacts and checksums for testing; it does not publish releases.

The first Handy build is a checksum-discovery build: CI downloads the archive of the exact pinned upstream commit, prints its SHA256 and inserts it only into the temporary overlay. Replace the placeholder in the committed template with the observed checksum before treating the package as ready. Normal builds must use the committed checksum.

For local builds, after the checksum is committed, copy srcpkgs/handy into a checkout of the pinned void-packages tree, bootstrap with ./xbps-src binary-bootstrap, and run ./xbps-src pkg handy.

See docs/handy.md for the packaging decisions and acceptance checklist.
