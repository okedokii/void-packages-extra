# Handy 0.10.2

Initial native x86_64 glibc experiment, with the upstream Vulkan and dynamic GGML backend features enabled. The application and transcribe-cpp are compiled from Rust and C/C++ sources, not extracted from an upstream installer.

- Source commit: a822741f9c697b6f6a00c557e4817bf59ae70867 (v0.10.2).
- Cargo uses upstream Cargo.lock, including locked Git dependencies. JS package-lock.json was mechanically derived from upstream bun.lock using the same versions and SRI digests, including nested packages and optional dependency metadata. npm ci is used with lifecycle scripts disabled. The npm build tools can include platform-specific prebuilt npm dependencies; audit and unbundle where necessary before upstream submission.
- Build uses npm and Cargo directly instead of generating RPM/DEB/AppImage.
- Upstream private libraries and resources are installed in /usr/lib/Handy; the binary has upstream RPATH.
- Self-updates must be disabled for XBPS-managed installs.
- Upstream uses an input-group udev rule for /dev/uinput. Do not install an overriding permission rule or add users to groups automatically until compatibility with existing Void rules (including dotool) has been checked.
- The first CI build obtains the archive checksum for pinning; it is not a release. No signed publishing yet.

## Acceptance checklist
- [ ] Pin verified SHA256 in the template and remove CI checksum discovery.
- [ ] Build x86_64 glibc in clean xbps-src CI.
- [ ] Verify XBPS package contents, ELF dependencies, RPATH and CPU/Vulkan backend loading.
- [ ] Install on a real Void desktop; verify startup, recording, shortcut/paste, CPU and Vulkan transcription and disabled updater.
- [ ] Test Wayland/X11 and document input permissions without broadening them unnecessarily.
- [ ] Test musl, then aarch64 cross compilation in separate steps.
- [ ] Audit bundled libraries, source policy, dependency licenses and reproducible dependency fetching before a Void upstream submission.

Related upstream packaging discussion: https://github.com/void-linux/void-packages/pull/64023
