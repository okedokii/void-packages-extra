# Maintainer notes

- The June 2026 tg_owt source is used privately because AyuGram 7.2.9
  does not support Void's December 2026 WebRTC API. This is the last
  system tg_owt version used by the successful original package build.
- Remove the private WebRTC build and restore the system tg_owt dependency
  when a stable upstream release supports the current WebRTC API.
- Verify voice/video calls and screen sharing during runtime acceptance.
