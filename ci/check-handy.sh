#!/bin/sh
set -eu
files="$1"
for path in /usr/bin/handy /usr/share/applications/Handy.desktop /usr/share/licenses/handy/LICENSE /usr/lib/Handy/resources/models/silero-vad-v6.2-F32.gguf /usr/lib/Handy/libggml-vulkan.so; do
    grep -Fx "$path" "$files"
done
grep -E '^/usr/lib/Handy/libtranscribe\.so\.[0-9]+' "$files"
grep -E '^/usr/lib/Handy/libggml-cpu.*\.so$' "$files"
