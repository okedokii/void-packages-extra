# Maintainer notes

- Review upstream curl-impersonate releases manually: update the pinned
  dependency versions/checksums from CMakeLists.txt and rebase the patches.
- Maintain the shlibs fragment when the library SONAME or required minimum
  version changes. Rebuild and test python3-curl_cffi with each ABI change.
- Keep system c-ares, libidn2, zlib and zstd shared. The private static
  dependencies are required for upstream's patched browser fingerprints.
- Keep the installed headers and symbol version namespace separate from
  ordinary libcurl. Validate the public WebCrypto and curl APIs.
