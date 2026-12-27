"""Owner-approved x86_64 snapshots; never run package code or build packages."""
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
import publish as gate

require, api, digest = gate.require, gate.api, gate.digest
INDEX = "x86_64-repodata"
PUBLIC_KEY = "repository-public.pem"
MANIFEST = "snapshot.json"
SIGNATURE = MANIFEST + ".sig"
TAG = re.compile(r"xbps-[0-9]+-[0-9]+")
# The build and its manifest writer must be byte-identical. Allow only these
# non-build paths between the accepted main run and the current main checkout.
PUBLICATION_ONLY = {
    "README.md", "AGENTS.md", ".github/workflows/publish.yml",
    ".github/workflows/publish-fixture.yml", "ci/publish-fixture.py",
    "ci/tests/test_publish.py", "publication/release.py", "publication/README.md",
}
NON_BUILD = PUBLICATION_ONLY | {
    ".github/workflows/maintenance.yml", ".github/workflows/update-readme.yml",
    "ci/auto_update.py", "ci/auto_update_write.py", "ci/maintenance.py",
    "ci/update-readme.py", "ci/tests/test_maintenance.py",
    "ci/tests/test_auto_update_write.py", "ci/tests/test_update_readme.py",
    "ci/tests/test_infrastructure.py", "ci/select-packages.sh",
}


def run(*args, **kw):
    return subprocess.run(args, check=True, **kw)


def git(*args):
    return subprocess.check_output(["git", *args])


def changed(base, head):
    return {p.decode() for p in git("diff", "--name-only", "--no-renames",
                                     "-z", base, head).split(b"\0") if p}


def ancestor(base, head):
    require(gate.SHA.fullmatch(base) and gate.SHA.fullmatch(head) and
            subprocess.run(["git", "merge-base", "--is-ancestor", base, head],
                           check=False).returncode == 0,
            "Build/snapshot commit is not an ancestor of current main")


def equivalent(base, head):
    ancestor(base, head)
    require(changed(base, head) <= PUBLICATION_ONLY,
            "Main package/build inputs changed; select a current accepted build")


def source_tree(commit):
    """Fingerprint each complete source directory and its subpackage links."""
    sources, links = {}, []
    for item in git("ls-tree", "-r", "-z", commit, "--", "srcpkgs").split(b"\0"):
        if not item:
            continue
        meta, rawpath = item.split(b"\t", 1)
        mode, _, sha = meta.decode().split()
        path = rawpath.decode()
        parts = path.split("/")
        require(len(parts) >= 2 and gate.SOURCE.fullmatch(parts[1]),
                "Invalid source path")
        if len(parts) == 2:
            require(mode == "120000", "Unexpected top-level srcpkgs file")
            links.append((parts[1], git("cat-file", "blob", sha).decode(), item))
        else:
            sources.setdefault(parts[1], set()).add(item)
    for name, entries in sources.items():
        require(any(e.endswith(("\tsrcpkgs/" + name + "/template").encode())
                    for e in entries), "Source without template")
    for name, source, item in links:
        require(source in sources and name not in sources, "Invalid subpackage link")
        sources[source].add(item)
    return sources


def required_sources(previous, current):
    current_sources = source_tree(current)
    if previous is None:
        return set(current_sources)
    ancestor(previous, current)
    old = source_tree(previous)
    # Shared build changes require fresh coverage of all current sources.
    if any(p not in NON_BUILD and not p.startswith(("srcpkgs/", "ci/tests/fixtures/auto-update/"))
           and p.startswith(("ci/", ".github/workflows/"))
           for p in changed(previous, current)):
        return set(current_sources)
    return {name for name, tree in current_sources.items() if old.get(name) != tree}


def validate_publication_run(build, jobs, workflow, repo, commit, run_id):
    # Manual package selection changes the verifier label even when every
    # architecture ran. Keep the build-time manifest writer unchanged and
    # delegate exact job-set, success and provenance checks to the gate.
    if build["event"] == "workflow_dispatch":
        jobs = [{**job, "name": "Verify build"}
                if job["name"] == "Verify selected build" else job for job in jobs]
    return gate.validate_run(build, jobs, workflow, repo, commit, run_id)


def trusted_build(repo, head, run_id):
    require(os.environ["GITHUB_REF"] == "refs/heads/main" and run_id > 0,
            "Publication requires main and a build run ID")
    gate.assert_main(repo, head)
    prefix = f"repos/{repo}/actions"
    build = api(f"{prefix}/runs/{run_id}")
    commit = build["head_sha"]
    equivalent(commit, head)
    workflow = api(f"{prefix}/workflows/build.yml")
    attempt = build["run_attempt"]
    jobs = api(f"{prefix}/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]), "Incomplete job listing")
    validate_publication_run(build, jobs["jobs"], workflow, repo, commit, run_id)
    return build


def prepare(run_id, output):
    """Reuse the original trusted-run, manifest, ZIP and ownership validators."""
    repo, head = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    build = trusted_build(repo, head, run_id)
    commit, attempt = build["head_sha"], build["run_attempt"]
    prefix = f"repos/{repo}/actions"
    artifacts = api(f"{prefix}/runs/{run_id}/artifacts?per_page=100")
    require(artifacts["total_count"] == len(artifacts["artifacts"]),
            "Incomplete artifact listing")
    matches = [a for a in artifacts["artifacts"] if a["name"] == "packages-x86_64"]
    require(len(matches) == 1 and not matches[0]["expired"], "Missing current artifact")
    asset = matches[0]
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "artifact.zip"
        with archive.open("wb") as stream:
            run("gh", "api", f"{prefix}/artifacts/{asset['id']}/zip", stdout=stream)
        require(asset.get("digest") == "sha256:" + digest(archive),
                "Artifact archive digest mismatch")
        manifest = gate.extract_artifact(archive, output, repo, commit, build, attempt)
    gate.validate_overlay(manifest["sources"])
    owner = owner_lookup()
    require(all(owner(name) == source for source, record in manifest["sources"].items()
                for name in record["packages"]), "Unknown package or subpackage")
    gate.assert_main(repo, head)
    print(json.dumps({"main": head, "build": manifest}, indent=2, sort_keys=True))


def read_json(path):
    require(path.is_file() and 0 < path.stat().st_size <= gate.MAX_MANIFEST,
            "Missing/oversized manifest")
    return gate.strict_json(path.read_bytes())


def package_map(sources):
    files = {}
    for record in sources.values():
        for name, checksum in record["packages"].items():
            require(name not in files, "Duplicate active package")
            files[name] = checksum
    return files


def flat_retained(retained):
    result = {}
    for source, files in retained.items():
        require(gate.SOURCE.fullmatch(source) and isinstance(files, dict),
                "Invalid retained source")
        for name, checksum in files.items():
            require(gate.ASSET.fullmatch(name) and gate.DIGEST.fullmatch(checksum)
                    and name not in result, "Invalid retained package")
            result[name] = checksum
    return result


def plan(incoming, previous, current, required, owners):
    """Merge only current sources; carry one previous active version, never restricted."""
    old = previous["sources"] if previous else {}
    new = incoming["sources"]
    require(set(new) <= current and required <= set(new),
            "Build lacks required source coverage")
    sources = {name: new[name] if name in new else old[name] for name in sorted(current)}
    for record in sources.values():
        require(record["status"] in {"built", "restricted", "unsupported"},
                "Invalid source status")
    active = package_map(sources)
    historic = package_map(old)
    if previous:
        historic.update(flat_retained(previous["retained"]))
    for name in active.keys() & historic.keys():
        require(active[name] == historic[name], "Immutable filename changed: " + name)
    retained = {}
    for source, record in old.items():
        if source not in sources or sources[source]["status"] != "built":
            continue
        active_names = {name.rsplit("-", 1)[0]
                        for name in sources[source]["packages"]}
        for name, checksum in record["packages"].items():
            if (name not in active and owners(name) == source and
                    name.rsplit("-", 1)[0] in active_names):
                retained.setdefault(source, {})[name] = checksum
    require(active, "Refusing an empty XBPS repository")
    require(2 * (len(active) + len(flat_retained(retained))) + 4 <= 1000,
            "GitHub Releases asset limit exceeded")
    return sources, retained


def owner_lookup():
    owners = {}
    for entry in Path("srcpkgs").iterdir():
        if entry.is_symlink():
            owners[entry.name] = os.readlink(entry)
        elif (entry / "template").is_file():
            owners[entry.name] = entry.name
    # XBPS pkgver uses the last hyphen as the package/version separator.
    return lambda filename: owners.get(filename.rsplit("-", 1)[0])


def latest(repo):
    result = subprocess.run(["gh", "api", f"repos/{repo}/releases/latest"],
                            capture_output=True)
    if result.returncode:
        require(b"HTTP 404" in result.stderr, "Cannot read latest release")
        api(f"repos/{repo}/releases?per_page=1")  # distinguish access/API failure
        return None
    return gate.strict_json(result.stdout)


def assets(repo, release):
    result = {}
    for page in range(1, 12):
        batch = api(f"repos/{repo}/releases/{release['id']}/assets"
                    f"?per_page=100&page={page}")
        for asset in batch:
            name = asset["name"]
            require(name not in result and asset["state"] == "uploaded",
                    "Duplicate or incomplete release asset")
            require(0 < asset["size"] < gate.MAX_ASSET and
                    re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""),
                    "Invalid release asset size/digest")
            result[name] = asset
        if len(batch) < 100:
            return result
    raise ValueError("Too many release assets")


def download(repo, asset, target):
    with target.open("xb") as stream:
        run("gh", "api", "-H", "Accept: application/octet-stream",
            f"repos/{repo}/releases/assets/{asset['id']}", stdout=stream)
    require(target.stat().st_size == asset["size"] and
            "sha256:" + digest(target) == asset["digest"], "Release asset mismatch")


def verify_signature(public, file, signature):
    run("openssl", "dgst", "-sha256", "-verify", str(public),
        "-signature", str(signature), str(file), stdout=subprocess.DEVNULL)


def read_previous(repo, release, directory, fingerprints, head):
    require(not release["draft"] and not release["prerelease"] and
            TAG.fullmatch(release["tag_name"]), "Latest is not an XBPS snapshot")
    listing = assets(repo, release)
    require(0 < listing[MANIFEST]["size"] <= gate.MAX_MANIFEST and
            0 < listing[PUBLIC_KEY]["size"] <= 8192 and
            0 < listing[SIGNATURE]["size"] <= 8192, "Invalid snapshot metadata size")
    for name in (PUBLIC_KEY, MANIFEST, SIGNATURE):
        download(repo, listing[name], directory / name)
    public = directory / PUBLIC_KEY
    require(digest(public) in fingerprints, "Previous public key fingerprint mismatch")
    verify_signature(public, directory / MANIFEST, directory / SIGNATURE)
    snapshot = read_json(directory / MANIFEST)
    require(set(snapshot) == {"schema", "repository", "commit", "build",
                              "sources", "retained", "assets"} and
            snapshot["schema"] == 1 and snapshot["repository"] == repo,
            "Unknown snapshot format")
    ancestor(snapshot["commit"], head)
    require(set(snapshot["sources"]) == set(source_tree(snapshot["commit"])),
            "Incomplete previous snapshot")
    build = snapshot["build"]
    all_sources = {**build, "sources": snapshot["sources"]}
    active = gate.validate_manifest(all_sources, repo, build["commit"],
                                    {"event": build["event"], "id": build["run_id"]},
                                    build["attempt"])
    retained = flat_retained(snapshot["retained"])
    require(not (active.keys() & retained.keys()), "Overlapping previous assets")
    files = {**active, **retained}
    expected = set(files) | {name + ".sig2" for name in files} | {INDEX, PUBLIC_KEY}
    require(set(snapshot["assets"]) == expected and
            set(listing) == expected | {MANIFEST, SIGNATURE}, "Incomplete previous assets")
    for name, checksum in snapshot["assets"].items():
        require(gate.DIGEST.fullmatch(checksum) and
                listing[name]["digest"] == "sha256:" + checksum,
                "Previous asset digest mismatch: " + name)
    require(all(snapshot["assets"][name] == checksum for name, checksum in files.items()),
            "Previous package digest mismatch")
    return snapshot, listing


def stage(repo, head, directory, input_dir, fingerprint):
    require(gate.DIGEST.fullmatch(fingerprint), "Set the trusted public PEM SHA256")
    fingerprints = {fingerprint}
    previous_key = os.environ.get("XBPS_PREVIOUS_PUBLIC_KEY_SHA256", "")
    if previous_key:
        require(gate.DIGEST.fullmatch(previous_key), "Invalid rotation fingerprint")
        fingerprints.add(previous_key)
    gate.assert_main(repo, head)
    incoming = read_json(input_dir / "publication.json")
    equivalent(incoming["commit"], head)
    gate.validate_overlay(incoming["sources"])
    build = trusted_build(repo, head, incoming["run_id"])
    incoming_files = gate.validate_manifest(incoming, repo, build["head_sha"],
                                            build, build["run_attempt"])
    require(set(p.name for p in input_dir.iterdir()) ==
            set(incoming_files) | {"publication.json"}, "Unexpected input files")
    for name, checksum in incoming_files.items():
        require(digest(input_dir / name) == checksum, "Prepared package mismatch")
    previous_release = latest(repo)
    directory.mkdir()
    active_dir, retained_dir, old_dir = (directory / n for n in ("active", "retained", "old"))
    for d in (active_dir, retained_dir, old_dir):
        d.mkdir()
    previous, listing = None, {}
    if previous_release:
        previous, listing = read_previous(repo, previous_release, old_dir, fingerprints, head)
    else:
        require(not any(not r["draft"] and TAG.fullmatch(r["tag_name"])
                        for r in api(f"repos/{repo}/releases?per_page=100")),
                "Published snapshots exist but latest is missing")
    current = set(source_tree(head))
    sources, retained = plan(incoming, previous, current,
                             required_sources(previous["commit"] if previous else None, head),
                             owner_lookup())
    gate.validate_overlay(sources)
    owner = owner_lookup()
    require(all(owner(name) == source for source, record in sources.items()
                for name in record["packages"]), "Unknown package or subpackage")
    for folder, files in ((active_dir, package_map(sources)),
                          (retained_dir, flat_retained(retained))):
        for name, checksum in files.items():
            target = folder / name
            if name in incoming_files:
                shutil.copyfile(input_dir / name, target)
            else:
                download(repo, listing[name], target)
            require(digest(target) == checksum, "Staged package mismatch")
    metadata = {"schema": 1, "repository": repo, "commit": head, "build": incoming,
                "sources": sources, "retained": retained}
    (directory / "metadata.json").write_text(json.dumps(metadata, sort_keys=True) + "\n")
    (directory / "previous.json").write_text(json.dumps(
        previous_release["id"] if previous_release else None) + "\n")
    gate.assert_main(repo, head)
    print("Staged active:", len(package_map(sources)), "retained:", len(flat_retained(retained)))


SIGN_COMMANDS = """
xbps-rindex -a "$REPO"/*.xbps
xbps-rindex --sign --signedby void-packages-extra --privkey "$KEY" "$REPO"
for file in "$RETAINED"/*.xbps; do
    [ -f "$file" ] || continue
    cp "$file" "$REPO/"
done
xbps-rindex --sign-pkg --privkey "$KEY" "$REPO"/*.xbps
"""


def sign_index(repo, retained, key, image):
    if image is None:
        # Only the disposable official Void compatibility fixture uses this path.
        run("/bin/sh", "-eu", "-c", SIGN_COMMANDS,
            env={**os.environ, "XBPS_ARCH": "x86_64", "REPO": str(repo),
                 "RETAINED": str(retained), "KEY": str(key)})
        return
    # No network, checkout, GitHub token or template execution while signing.
    run("docker", "run", "--rm", "--pull", "never", "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
        "-e", "XBPS_ARCH=x86_64", "-e", "REPO=/repo", "-e", "RETAINED=/retained",
        "-e", "KEY=/key", "-v", f"{repo.resolve()}:/repo",
        "-v", f"{retained.resolve()}:/retained:ro", "-v", f"{key.resolve()}:/key:ro",
        image, "/bin/sh", "-eu", "-c", SIGN_COMMANDS)


def verify_index(repo, active):
    def plist(name):
        return plistlib.loads(subprocess.check_output(
            ["tar", "-xOf", str(repo / INDEX), name]))
    index, meta = plist("index.plist"), plist("index-meta.plist")
    actual = {}
    for value in index.values():
        name = f"{value['pkgver']}.{value['architecture']}.xbps"
        require(name not in actual and value["filename-size"] == (repo / name).stat().st_size,
                "Invalid index package")
        actual[name] = value["filename-sha256"]
    require(actual == active, "Index does not exactly match active packages")
    require(meta["public-key"] == (repo / PUBLIC_KEY).read_bytes() and
            meta["signature-type"] == "rsa", "Index public key mismatch")


def sign(directory, key, fingerprint, image):
    repo = directory / "active"
    retained = directory / "retained"
    metadata = read_json(directory / "metadata.json")
    active = package_map(metadata["sources"])
    old = flat_retained(metadata["retained"])
    public = repo / PUBLIC_KEY
    run("openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public))
    require(digest(public) == fingerprint, "Signing key does not match pinned public key")
    require(set(p.name for p in repo.iterdir()) == set(active) | {PUBLIC_KEY} and
            set(p.name for p in retained.iterdir()) == set(old), "Unexpected staged assets")
    for folder, files in ((repo, active), (retained, old)):
        for name, checksum in files.items():
            require(digest(folder / name) == checksum, "Package changed before signing")
    sign_index(repo, retained, key, image)
    verify_index(repo, active)
    files = {**active, **old}
    expected = set(files) | {name + ".sig2" for name in files} | {INDEX, PUBLIC_KEY}
    require(set(p.name for p in repo.iterdir()) == expected, "Unexpected signing output")
    for name, checksum in files.items():
        require(digest(repo / name) == checksum, "Package changed during signing")
        verify_signature(public, repo / name, repo / (name + ".sig2"))
    metadata["assets"] = {name: digest(repo / name) for name in sorted(expected)}
    (repo / MANIFEST).write_text(json.dumps(metadata, sort_keys=True) + "\n")
    run("openssl", "dgst", "-sha256", "-sign", str(key),
        "-out", str(repo / SIGNATURE), str(repo / MANIFEST))
    verify_signature(public, repo / MANIFEST, repo / SIGNATURE)


def gh_write(path, method, *args):
    return gate.strict_json(subprocess.check_output(
        ["gh", "api", "-X", method, path, *args]))


def verify_uploaded(repo, release, directory):
    listing = assets(repo, release)
    require(set(listing) == {p.name for p in directory.iterdir()}, "Incomplete staged release")
    for name, asset in listing.items():
        p = directory / name
        require(asset["size"] == p.stat().st_size and
                asset["digest"] == "sha256:" + digest(p), "Uploaded asset mismatch: " + name)


def public_check(repo, location, directory):
    # Fetch the signed metadata and index through the actual unauthenticated URL.
    snapshot = read_json(directory / MANIFEST)
    sample = min(package_map(snapshot["sources"]), key=lambda n: (directory / n).stat().st_size)
    for name in (INDEX, MANIFEST, SIGNATURE, PUBLIC_KEY, sample, sample + ".sig2"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            run("curl", "--fail", "--silent", "--show-error", "--location",
                "--proto", "=https", "--proto-redir", "=https", "--max-time", "120",
                f"https://github.com/{repo}/releases/{location}/download/{name}"
                if location == "latest" else
                f"https://github.com/{repo}/releases/download/{location}/{name}",
                "-o", str(path))
            require(digest(path) == digest(directory / name), "Public asset mismatch: " + name)


def release(repo, head, directory):
    files = directory / "active"
    previous = json.loads((directory / "previous.json").read_text())
    metadata = read_json(files / MANIFEST)
    require(metadata["commit"] == head and metadata["repository"] == repo and
            set(p.name for p in files.iterdir()) == set(metadata["assets"]) | {MANIFEST, SIGNATURE},
            "Snapshot identity/asset mismatch")
    require(digest(files / PUBLIC_KEY) == os.environ["PUBLIC_KEY_SHA256"],
            "Unexpected snapshot public key")
    verify_signature(files / PUBLIC_KEY, files / MANIFEST, files / SIGNATURE)
    for name, checksum in metadata["assets"].items():
        require(digest(files / name) == checksum, "Snapshot asset mismatch")
    require(len(list(files.iterdir())) <= 1000 and
            all(0 < p.stat().st_size < gate.MAX_ASSET for p in files.iterdir()),
            "GitHub Releases asset limits exceeded")
    prefix = f"repos/{repo}/releases"

    def check_latest(expected):
        value = latest(repo)
        require((value["id"] if value else None) == expected,
                "Latest release changed in parallel")

    gate.assert_main(repo, head)
    check_latest(previous)
    tag = f"xbps-{int(os.environ['GITHUB_RUN_ID'])}-{int(os.environ['GITHUB_RUN_ATTEMPT'])}"
    draft = gh_write(prefix, "POST", "-f", f"tag_name={tag}",
                     "-f", f"target_commitish={head}", "-f", f"name={tag}",
                     "-F", "draft=true", "-f", "make_latest=false",
                     "-f", f"body=Accepted main {head}; build {metadata['build']['run_id']}.")
    endpoint = f"{prefix}/{draft['id']}"
    require(draft["draft"] and draft["tag_name"] == tag, "Expected a new draft")
    # No overwrite/clobber, no changes to any previous snapshot.
    for asset in sorted(files.iterdir()):
        run("gh", "release", "upload", tag, str(asset), "--repo", repo)
    verify_uploaded(repo, draft, files)
    gate.assert_main(repo, head)
    check_latest(previous)
    published = gh_write(endpoint, "PATCH", "-F", "draft=false", "-f", "make_latest=false")
    require(not published["draft"], "Draft was not published")
    try:
        public_check(repo, tag, files)
        gate.assert_main(repo, head)
        observed = latest(repo)
        require((observed["id"] if observed else None) in
                ({previous, draft["id"]} if previous is None else {previous}),
                "Latest release changed in parallel")
        gh_write(endpoint, "PATCH", "-f", "make_latest=true")
        check_latest(draft["id"])
        public_check(repo, "latest", files)
        gate.assert_main(repo, head)
    except Exception:
        # Restore only if this run is latest; never undo an unrelated release.
        if previous is not None:
            current = latest(repo)
            if current and current["id"] == draft["id"]:
                gh_write(f"{prefix}/{previous}", "PATCH", "-f", "make_latest=true")
                check_latest(previous)
        raise
    print(f"Published https://github.com/{repo}/releases/tag/{tag}")


def main():
    args = sys.argv[1:]
    if len(args) == 3 and args[0] == "prepare":
        prepare(int(args[1]), Path(args[2]))
    elif len(args) == 4 and args[0] == "stage":
        stage(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"],
              Path(args[1]), Path(args[2]), args[3])
    elif len(args) == 5 and args[0] == "sign":
        sign(Path(args[1]), Path(args[2]), args[3], args[4])
    elif len(args) == 2 and args[0] == "release":
        release(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"], Path(args[1]))
    else:
        raise ValueError("Invalid publication command")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Publication rejected: {error}")
