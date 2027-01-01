"""Select packages and architecture jobs for the build workflow."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from build_matrix import package_groups

CONFIGS = [
    dict(arch="x86_64", host="x86_64", libc="glibc", platform="linux/amd64", test=1),
    dict(arch="i686", host="i686", libc="glibc", platform="linux/386", test=1),
    dict(arch="aarch64", host="x86_64", libc="glibc", platform="linux/amd64", test=0),
    dict(arch="armv7l", host="x86_64", libc="glibc", platform="linux/amd64", test=0),
    dict(arch="x86_64-musl", host="x86_64-musl", libc="musl", platform="linux/amd64", test=1),
    dict(arch="armv6l-musl", host="x86_64-musl", libc="musl", platform="linux/amd64", test=0),
    dict(arch="aarch64-musl", host="x86_64-musl", libc="musl", platform="linux/amd64", test=0),
]


def parse_list(value, allowed, label):
    if value == "all":
        return list(allowed)
    names = [name.strip() for name in value.split(",")]
    if not all(name in allowed for name in names):
        raise ValueError(f"Unknown or empty {label}: {value!r}")
    if len(set(names)) != len(names):
        raise ValueError(f"Duplicate {label}: {value!r}")
    return [name for name in allowed if name in names]


def pr_architectures(body):
    markers = [line.strip() for line in (body or "").splitlines()
               if re.search(r"\[ci\s+arch", line, re.IGNORECASE)]
    if not markers:
        return "all"
    if len(markers) != 1:
        raise ValueError("Use only one [ci arch=...] marker")
    match = re.fullmatch(r"\[ci arch=([^\[\]]+)\]", markers[0])
    if not match:
        raise ValueError("Use [ci arch=x86_64,...] on its own line")
    return match.group(1).strip()


def select(event, payload, packages_for_base):
    arch_value = package_value = "all"
    base = ""
    if event == "pull_request":
        pr = payload["pull_request"]
        base = pr["base"]["sha"]
        arch_value = pr_architectures(pr.get("body"))
    elif event == "push":
        base = payload["before"]
    elif event == "workflow_dispatch":
        inputs = payload.get("inputs") or {}
        arch_value = inputs.get("architectures", "all").strip()
        package_value = inputs.get("packages", "all").strip()
    else:
        raise ValueError(f"Unsupported event: {event}")
    partial = arch_value != "all" or package_value != "all"
    names = parse_list(arch_value, [c["arch"] for c in CONFIGS], "architecture")
    packages = parse_list(package_value, packages_for_base(base), "package")
    matrix = [
        {**config, "group": index, "packages": group}
        for config in CONFIGS if config["arch"] in names
        for index, group in enumerate(package_groups(config["arch"], packages), 1)
    ]
    if len(matrix) > 256:
        raise ValueError("Build plan exceeds the GitHub Actions matrix limit")
    return {
        "packages": packages,
        "has_packages": bool(packages),
        "matrix": {"config": matrix},
        "has_x86_64": bool(packages) and "x86_64" in names,
        "partial": partial,
    }


def packages_for_base(base):
    script = Path(__file__).with_name("select-packages.sh")
    return subprocess.check_output(["bash", str(script), base], text=True).splitlines()


def main():
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    plan = select(os.environ["GITHUB_EVENT_NAME"], payload, packages_for_base)
    print(json.dumps(plan, indent=2))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        for key, value in plan.items():
            output.write(f"{key}={json.dumps(value, separators=(',', ':'))}\n")


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        sys.exit(str(error))
