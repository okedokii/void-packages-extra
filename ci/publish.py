"""Build provenance and read-only input gate for x86_64 publication."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

ARCH = "x86_64"
ARCHES = ("x86_64", "i686", "aarch64", "armv7l", "x86_64-musl",
          "armv6l-musl", "aarch64-musl")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]*")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.~-]*_[0-9]+\.(?:x86_64|noarch)\.xbps")
MAX_ASSET = 2 * 1024**3
MAX_MANIFEST = 1024**2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest_records(path, planned):
    require(isinstance(planned, list) and planned and
            len(planned) == len(set(planned)) and
            all(SOURCE.fullmatch(name) for name in planned),
            "Invalid build plan")
    require(path.stat().st_size <= MAX_MANIFEST, "Oversized manifest")
    sources = {}
    files = set()
    for line in path.read_text().splitlines():
        source, kind, filename, checksum = line.split("\t")
        require(source in planned, "Unexpected source package")
        if kind in {"built", "restricted", "unsupported"}:
            require(source not in sources and filename == checksum == "-",
                    "Duplicate or invalid source state")
            sources[source] = {"status": kind, "packages": {}}
        elif kind == "package":
            require(source in sources and sources[source]["status"] == "built",
                    "Package from excluded source")
            require(ASSET.fullmatch(filename) and DIGEST.fullmatch(checksum),
                    "Invalid filename or checksum")
            require(filename not in files, "Duplicate package file")
            files.add(filename)
            sources[source]["packages"][filename] = checksum
        else:
            raise ValueError("Unknown manifest record")
    require(set(sources) == set(planned), "Incomplete build plan")
    for record in sources.values():
        require(bool(record["packages"]) == (record["status"] == "built"),
                "Missing selected package")
    return sources


def validate_overlay(sources, root=Path("srcpkgs")):
    owners = {}
    for entry in root.iterdir():
        if entry.is_symlink():
            target = os.readlink(entry)
            require(SOURCE.fullmatch(target) and (root / target / "template").is_file(),
                    "Invalid overlay subpackage link")
            owners[entry.name] = target
        elif (entry / "template").is_file():
            owners[entry.name] = entry.name
    require(all(owners.get(name) == name for name in sources),
            "Manifest source is not an overlay source package")
    names = sorted(owners, key=len, reverse=True)
    for source, record in sources.items():
        for filename in record["packages"]:
            name = next((name for name in names if filename.startswith(name + "-")),
                        None)
            require(name is not None and owners[name] == source,
                    "Manifest package is not owned by its overlay source: " + filename)


def write_manifest(directory, env):
    sources = manifest_records(directory / "publication.tsv",
                               json.loads(env["PACKAGES"]))
    validate_overlay(sources)
    for record in sources.values():
        for name, checksum in record["packages"].items():
            file = directory / name
            require(file.is_file() and not file.is_symlink() and
                    0 < file.stat().st_size < MAX_ASSET and
                    digest(file) == checksum, "Missing or changed " + name)
    require(env["ARCH"] == ARCH and SHA.fullmatch(env["GITHUB_SHA"]) and
            SHA.fullmatch(env["UPSTREAM_REVISION"]), "Invalid build identity")
    result = {
        "schema": 1, "architecture": ARCH, "repository": env["GITHUB_REPOSITORY"],
        "commit": env["GITHUB_SHA"], "event": env["GITHUB_EVENT_NAME"],
        "run_id": int(env["GITHUB_RUN_ID"]), "attempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "upstream": env["UPSTREAM_REVISION"], "sources": sources,
    }
    (directory / "publication.json").write_text(json.dumps(result, sort_keys=True) + "\n")
    (directory / "publication.tsv").unlink()


def api(path):
    return strict_json(subprocess.check_output(["gh", "api", path]))


def validate_run(run, jobs, workflow, repository, commit, run_id):
    require(run["id"] == run_id and run["workflow_id"] == workflow["id"] and
            run["head_branch"] == "main" and run["head_sha"] == commit and
            run["head_repository"]["full_name"] == repository and
            run["repository"]["full_name"] == repository and
            run["event"] in {"push", "workflow_dispatch"} and
            run["status"] == "completed" and run["conclusion"] == "success",
            "Not a successful trusted main build")
    names = {"Select packages", "Lint templates", "Verify build"}
    names.update("Build packages (" + arch + ")" for arch in ARCHES)
    require(len(jobs) == len(names) and {j["name"] for j in jobs} == names and
            all(j["status"] == "completed" and j["conclusion"] == "success"
                for j in jobs), "Not a successful full build matrix")
    return run["run_attempt"]


def validate_manifest(manifest, repository, commit, run, attempt):
    require(isinstance(manifest, dict) and set(manifest) ==
            {"schema", "architecture", "repository", "commit", "event",
             "run_id", "attempt", "upstream", "sources"}, "Invalid manifest schema")
    require(manifest["schema"] == 1 and manifest["architecture"] == ARCH and
            manifest["repository"] == repository and manifest["commit"] == commit and
            manifest["event"] == run["event"] and manifest["run_id"] == run["id"] and
            manifest["attempt"] == attempt and SHA.fullmatch(manifest["upstream"]),
            "Manifest does not match trusted run")
    sources = manifest["sources"]
    require(isinstance(sources, dict) and sources, "Empty source list")
    files = {}
    for source, record in sources.items():
        require(SOURCE.fullmatch(source) and isinstance(record, dict) and
                set(record) == {"status", "packages"}, "Invalid source record")
        status, packages = record["status"], record["packages"]
        require(status in {"built", "restricted", "unsupported"} and
                isinstance(packages, dict) and bool(packages) == (status == "built"),
                "Invalid source status")
        for name, checksum in packages.items():
            require(isinstance(name, str) and isinstance(checksum, str) and
                    ASSET.fullmatch(name) and DIGEST.fullmatch(checksum) and
                    name not in files, "Invalid or duplicate package")
            files[name] = checksum
    return files


def extract_artifact(archive, output, repository, commit, run, attempt):
    with zipfile.ZipFile(archive) as z:
        members = {}
        for item in z.infolist():
            name = item.filename
            require(name not in members and "/" not in name and "\\" not in name
                    and not item.is_dir() and
                    stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG),
                    "Unsafe artifact ZIP member")
            members[name] = item
        item = members["publication.json"]
        require(item.file_size <= MAX_MANIFEST, "Oversized manifest")
        manifest = strict_json(z.read(item))
        files = validate_manifest(manifest, repository, commit, run, attempt)
        # Extract only admitted filenames, never dependency or bootstrap packages.
        require(not output.exists(), "Output directory already exists")
        output.mkdir()
        for name, checksum in files.items():
            item = members[name]
            require(0 < item.file_size < MAX_ASSET, "Invalid package size")
            target = output / name
            with z.open(item) as source, target.open("xb") as dest:
                shutil.copyfileobj(source, dest)
            require(digest(target) == checksum, "Artifact checksum mismatch: " + name)
        (output / "publication.json").write_text(json.dumps(manifest, sort_keys=True) + "\n")
    return manifest


def assert_main(repository, commit):
    require(SHA.fullmatch(commit) and
            api(f"repos/{repository}/git/ref/heads/main")["object"]["sha"] == commit,
            "Main moved; select a current accepted build")


def prepare(run_id, output):
    repository, commit = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_REF"] == "refs/heads/main" and run_id > 0,
            "Publication input must be selected on main")
    prefix = f"repos/{repository}/actions"
    assert_main(repository, commit)
    run = api(f"{prefix}/runs/{run_id}")
    workflow = api(f"{prefix}/workflows/build.yml")
    attempt = run["run_attempt"]
    jobs = api(f"{prefix}/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "Incomplete job listing")
    validate_run(run, jobs["jobs"], workflow, repository, commit, run_id)
    artifacts = api(f"{prefix}/runs/{run_id}/artifacts?per_page=100")
    require(artifacts["total_count"] == len(artifacts["artifacts"]),
            "Incomplete artifact listing")
    matches = [a for a in artifacts["artifacts"] if a["name"] == "packages-x86_64"]
    require(len(matches) == 1 and not matches[0]["expired"], "Missing current artifact")
    asset = matches[0]
    expected = asset.get("digest", "")
    require(expected.startswith("sha256:") and DIGEST.fullmatch(expected[7:]),
            "Missing artifact digest")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "artifact.zip"
        with archive.open("wb") as stream:
            subprocess.run(["gh", "api", f"{prefix}/artifacts/{asset['id']}/zip"],
                           stdout=stream, check=True)
        require(digest(archive) == expected[7:], "Artifact archive digest mismatch")
        manifest = extract_artifact(archive, output, repository, commit, run, attempt)
    validate_overlay(manifest["sources"])
    assert_main(repository, commit)
    print(json.dumps({"commit": commit, "run": run_id, "attempt": attempt,
                      "sources": manifest["sources"]}, indent=2, sort_keys=True))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "manifest":
        write_manifest(Path(sys.argv[2]), os.environ)
    elif len(sys.argv) == 4 and sys.argv[1] == "prepare":
        prepare(int(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise ValueError("Use manifest DIRECTORY or prepare RUN_ID DIRECTORY")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError,
            zipfile.BadZipFile) as error:
        sys.exit(f"Publication input rejected: {error}")
