"""Deterministic, package-agnostic job partitioning shared with publication."""

ARCHES = ("x86_64", "i686", "aarch64", "armv7l", "x86_64-musl",
          "armv6l-musl", "aarch64-musl")
COLLECT_JOB = "Collect x86_64 packages"


def package_groups(arch, packages):
    # Native publication builds run tests and have hit the six-hour job limit.
    # Isolate each source on x86_64; keep smaller batches elsewhere.
    size = 1 if arch == "x86_64" else 4
    return [packages[i:i + size] for i in range(0, len(packages), size)]


def job_name(arch, group):
    return f"Build packages ({arch}, group {group})"


def full_job_names(count):
    packages = range(count)
    return {job_name(arch, index)
            for arch in ARCHES
            for index in range(1, len(package_groups(arch, packages)) + 1)}
