#!/usr/bin/env python3
"""Generate the README catalog without executing package templates."""
from pathlib import Path
import re
import shlex
import sys
from urllib.parse import urlsplit

FIELDS = ("pkgname", "short_desc", "version", "homepage")
HEADER = """# void-packages-extra

Additional source-built packages for Void Linux.

## Packages

| Package | Description | Version | Homepage |
|---|---|---|---|
"""


def metadata(template):
    values = {}
    for line in template.read_text().splitlines():
        match = re.match(r"^(pkgname|short_desc|version|homepage)=(.*)$", line)
        if not match:
            continue
        key, raw = match.groups()
        if key in values or "$" in raw or "\x60" in raw:
            raise ValueError(f"{template}: {key} must have one literal assignment")
        words = shlex.split(raw, comments=True, posix=True)
        if len(words) != 1 or not words[0]:
            raise ValueError(f"{template}: invalid {key}")
        values[key] = words[0]
    if set(values) != set(FIELDS):
        raise ValueError(f"{template}: missing catalog metadata")
    if values["pkgname"] != template.parent.name or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9+_.-]*", values["pkgname"]):
        raise ValueError(f"{template}: invalid package name")
    url = values["homepage"]
    parsed = urlsplit(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or re.search(
            r"[\s<>|\\]", url):
        raise ValueError(f"{template}: invalid homepage")
    return values


def cell(value):
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\|*_\[\]\x60])", r"\\\1", value)


def render(root):
    rows = []
    for template in sorted((root / "srcpkgs").glob("*/template"),
                           key=lambda path: path.parent.name.casefold()):
        if template.parent.is_symlink() or not template.is_file():
            continue
        data = metadata(template)
        name = data["pkgname"]
        rows.append(f"| [{cell(name)}](srcpkgs/{name}/template) | "
                    f"{cell(data['short_desc'])} | {cell(data['version'])} | "
                    f"[Website](<{data['homepage']}>) |\n")
    return HEADER + "".join(rows)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    try:
        (root / "README.md").write_text(render(root))
    except ValueError as error:
        sys.exit(str(error))
