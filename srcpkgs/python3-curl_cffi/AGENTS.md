# Maintainer notes

- When updating, verify the upstream curl-impersonate version specified in
  scripts/build.py against the packaged libcurl-impersonate and test the
  dynamic link/API compatibility with the packaged headers.
- The full upstream unit suite depends on external servers and test
  packages absent from Void (litestar and proxy.py). Run the packaging tests
  and local HTTP/impersonation smoke test via do_check; runtime acceptance
  should additionally cover HTTPS, HTTP/2 and HTTP/3.
