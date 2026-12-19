"""Read-only Auto Update dry-run. No repository mutation or package builds."""
import datetime as dt
import difflib
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import zipfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, Request

import maintenance as m

NUMERIC = re.compile(r"[0-9]+(?:\.[0-9]+)+")
GITHUB_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/"
    r"(?:archive/refs/tags/[^/?#]+\.(?:tar\.gz|zip)|releases/download/[^/?#]+/[^/?#]+)")
ERRORS = {"network_error", "not_detected", "only_older", "missed_release", "uncertain", "error"}
REPORT = "auto-update-report"
RUN_TITLE = "Auto Update dry-run"
WRITE_TITLE = "Auto Update write"
MAX_HISTORY = 3


def source_packages(root):
    if not root.exists():
        return []
    m.require(root.is_dir() and not root.is_symlink(), "Invalid source directory")
    packages = []
    for path in sorted(root.iterdir()):
        if path.is_symlink():
            continue
        template = path / "template"
        m.require(m.match(m.NAME, path.name) and path.is_dir()
                  and template.is_file() and not template.is_symlink(), "Invalid source package")
        packages.append(path.name)
    return packages


def cmpver(pkg, left, right):
    code, _ = m.command_output(["xbps-uhelper", "cmpver",
                               f"{pkg}-{left}_1", f"{pkg}-{right}_1"], allow_failure=True)
    m.require(code in (0, 1, 255), "Unexpected cmpver result")
    return -1 if code == 255 else code


def highest(pkg, versions):
    best = None
    for version in versions:
        if best is None or cmpver(pkg, best, version) < 0:
            best = version
    return best


def get_https(url, limit=4 * 1024 * 1024, headers=None):
    """TLS verified, no credentials. Restrict redirects to HTTPS."""
    opener = build_opener(m.NoRedirect())
    for _ in range(5):
        parsed = urlsplit(url)
        m.require(parsed.scheme == "https" and parsed.hostname and not parsed.username
                  and not parsed.password, "Unexpected source URL")
        try:
            with opener.open(Request(url, headers=headers or {}), timeout=20) as response:
                data = response.read(limit + 1)
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                url = exc.headers.get("Location", "")
                exc.close()
                continue
            code = exc.code
            exc.close()
            raise URLError(f"HTTPS request failed: HTTP {code}") from None
        m.require(len(data) <= limit, "Source response too large")
        return data
    raise ValueError("Too many redirects")


def releases(repo):
    rows = []
    for page in range(1, 11):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        data = json.loads(get_https(url, headers={"Accept": "application/vnd.github+json",
                                                  "User-Agent": "void-overlay-maintenance"}))
        m.require(isinstance(data, list), "Invalid Releases response")
        rows.extend(data)
        if len(data) < 100:
            return rows
    raise ValueError("Release listing incomplete")


def url_tag(url):
    m.require(GITHUB_URL.fullmatch(url), "Only predictable HTTPS GitHub release URLs eligible")
    path = urlsplit(url).path.split("/")
    return path[5] if path[3:5] == ["releases", "download"] else re.sub(
        r"\.(?:tar\.gz|zip)$", "", path[-1])


def channel(urls, version):
    """Derive one unambiguous tag mapping from existing pinned URLs."""
    m.require(urls and m.match(NUMERIC, version), "Complex source/version mapping")
    repos, tags = set(), set()
    for url in urls:
        match = GITHUB_URL.fullmatch(url)
        m.require(match, "No supported independently confirmed stable channel")
        repos.add(match[1])
        tags.add(url_tag(url))
    m.require(len(repos) == len(tags) == 1, "Multiple source repositories or tag mapping")
    tag = tags.pop()
    m.require(tag.count(version) == 1, "Ambiguous release tag")
    prefix, suffix = tag.split(version)
    m.require(not suffix and re.fullmatch(r"[A-Za-z_-]*", prefix), "Complex release tag mapping")
    return repos.pop(), prefix


def release_candidates(rows, prefix):
    accepted, excluded = {}, []
    for row in rows:
        tag = row["tag_name"]
        m.require(type(row["draft"]) is bool and type(row["prerelease"]) is bool,
                  "Incomplete release metadata")
        version = tag[len(prefix):] if tag.startswith(prefix) else ""
        if row["draft"] or row["prerelease"] or not m.match(NUMERIC, version):
            excluded.append(str(tag)[:128])
            continue
        m.require(version not in accepted, "Duplicate stable version")
        accepted[version] = row
    return accepted, excluded


def ignored_versions(update, diagnostic):
    # Native diagnostic supplies actual ignored versions. Only infer unseen
    # ignored versions from simple literal shell glob declarations.
    observed = set(re.findall(r"(?m)\bignored (\S+) due to ", diagnostic))
    if not update.exists():
        return observed, []
    raw = update.read_text()
    m.require(not re.search(r"(?m)^\s*version\s*=", raw), "Version override requires manual mapping")
    m.require(not re.search(r"(?m)^\s*(?:export|readonly|local)\s+(?:ignore|version)\b", raw),
              "Complex update policy")
    assignments = re.findall(r"(?m)^\s*ignore=(.*)$", raw)
    if not assignments:
        return observed, []
    m.require(len(assignments) == 1, "Complex ignore policy")
    literal = assignments[0].strip()
    if len(literal) >= 2 and literal[0] == literal[-1] and literal[0] in "'\"":
        literal = literal[1:-1]
    m.require(re.fullmatch(r"[A-Za-z0-9.*?+_~\- ]*", literal), "Complex ignore policy")
    return observed, literal.split()


def is_ignored(version, observed, patterns):
    return version in observed or any(fnmatch.fnmatchcase(version, p) for p in patterns)


def observation(pkg, current, diagnostic, code, accepted, ignored, patterns):
    found = set(re.findall(r"(?m)\bfound version (\S+)", diagnostic))
    eligible = {v: row for v, row in accepted.items() if not is_ignored(v, ignored, patterns)}
    newer = [v for v in eligible if cmpver(pkg, current, v) < 0]
    best = highest(pkg, newer)
    if code:
        return "uncertain", None
    if best and best not in found:
        return "missed_release", best
    if current not in eligible:
        return "uncertain", best
    if best:
        # The native checker must actually propose this exact version; its
        # verbose observations alone may include ignored or mapped versions.
        if f"{pkg}-{current} -> {pkg}-{best}" not in diagnostic.splitlines():
            return "uncertain", best
        return "new_release", best
    if current in found:
        return "current", None
    if not found:
        return "not_detected", None
    allowed_found = found & eligible.keys()
    if not allowed_found:
        return "only_excluded", None
    if all(cmpver(pkg, current, v) > 0 for v in allowed_found):
        return "only_older", None
    return "uncertain", None


def show_all(pkg, original=None, revision=None):
    values = []
    for arch in m.ARCHES:
        _, shown = m.command_output(["./xbps-src", *m.arch_args(arch), "show", pkg])
        if original is not None:
            m.check_fetch_hooks(original, shown)
        if revision is not None:
            m.require(re.findall(r"(?m)^revision:\s+(\S+)$", shown) == [revision],
                      "Unexpected resolved revision")
        values.append((m.metadata(shown, pkg), shown))
    m.require(all(values[0][0] == value[0] for value in values),
              "Architecture-dependent version/distfiles/checksums")
    return values[0]


def replace_assignment(template, field, value, pattern):
    regex = re.compile(r"(?m)^" + field + "=" + pattern + r"$")
    updated, count = regex.subn(lambda _: field + "=" + value, template)
    m.require(count == 1 and len(re.findall(r"(?m)^\s*" + field + "=", template)) == 1,
              f"Complex {field} assignment")
    return updated


def candidate_template(original, version):
    updated = replace_assignment(original, "version", version, r"[0-9]+(?:\.[0-9]+)+")
    return replace_assignment(updated, "revision", "1", r"[0-9]+")


def checksum_template(original, sums):
    # Ordinary quoted multiline Void checksum or one bare SHA256.
    value = sums[0] if len(sums) == 1 else '"' + "\n ".join(sums) + '"'
    return replace_assignment(original, "checksum", value,
                              r'(?:[0-9a-f]{64}|"[0-9a-f]{64}(?:[ \t\n]+[0-9a-f]{64})*")')


def expected_urls(old_urls, new_urls, old, new, repo, prefix):
    m.require(len(old_urls) == len(new_urls) and old_urls, "Distfile count changed")
    for before, after in zip(old_urls, new_urls):
        m.require(old in before and before.replace(old, new) == after
                  and GITHUB_URL.fullmatch(after) and GITHUB_URL.fullmatch(after)[1] == repo
                  and url_tag(after) == prefix + new, "Unexpected source URL/version change")
        m.file_identity(after)


def upstream_digests(release, urls):
    """Use published asset SHA256 and checksum manifests when available.
    Generated GitHub tag archives usually have no published digest.
    """
    assets = release.get("assets")
    m.require(isinstance(assets, list), "Release asset metadata unavailable")
    by_url = {a["browser_download_url"]: a for a in assets}
    manifests = [a for a in assets if re.fullmatch(
        r"(?i)(?:sha256sums?(?:\.txt)?|checksums(?:\.txt)?|sha256sum\.txt)", a["name"])]
    found = {}
    for url in urls:
        if "/releases/download/" in url:
            m.require(url in by_url, "Expected archive not published as release asset")
        name = m.file_identity(url)
        asset = by_url.get(url)
        digest = (asset or {}).get("digest")
        if digest:
            m.require(digest.startswith("sha256:") and m.match(m.SUM, digest[7:]),
                      "Unknown published digest")
            found[url] = digest[7:]
        if any(a["name"] in {name + s for s in (".asc", ".sig", ".minisig", ".sigstore",
                                                 ".intoto.jsonl", ".attestation")} for a in assets):
            raise ValueError("Published signature/attestation requires manual verification")
    for manifest in manifests:
        manifest_url = manifest["browser_download_url"]
        m.require(manifest_url.startswith(
            "https://github.com/" + urlsplit(urls[0]).path.split("/")[1] + "/" +
            urlsplit(urls[0]).path.split("/")[2] + "/releases/download/"),
            "Unexpected manifest origin")
        raw = get_https(manifest_url, limit=512 * 1024)
        digest = manifest.get("digest")
        if digest:
            m.require(digest == "sha256:" + hashlib.sha256(raw).hexdigest(),
                      "Published manifest digest mismatch")
        for line in raw.decode("utf-8").splitlines():
            match = re.fullmatch(r"([0-9A-Fa-f]{64})\s+\*?([^\s]+)", line.strip())
            if not match:
                continue
            for url in urls:
                if match[2] == m.file_identity(url):
                    value = match[1].lower()
                    m.require(url not in found or found[url] == value, "Conflicting published digests")
                    found[url] = value
    return found


def dry_package(pkg, blocked):
    template = Path("srcpkgs") / pkg / "template"
    original = template.read_text()
    update = template.with_name("update")
    row = dict(package=pkg, status="uncertain", candidate=None, version=None,
               trusted_source=None, evidence="", diff=None, files=[], attempts=1)
    try:
        # Discovery needs only show and stock update-check, not all-arch resolution.
        code, diagnostic = m.command_output(
            ["./xbps-src", "update-check", pkg], timeout=180, allow_failure=True,
            env={**os.environ, "XBPS_UPDATE_CHECK_VERBOSE": "1"})
        row["evidence"] = diagnostic[-4000:]
        if not code and "update-check DISABLED" in diagnostic:
            row["status"] = "disabled"
            return row
        _, shown = m.command_output(["./xbps-src", "show", pkg])
        current, urls, sums = m.metadata(shown, pkg, checksum=False)
        row["version"] = current
        repo, prefix = channel(urls, current)
        row["trusted_source"] = f"https://api.github.com/repos/{repo}/releases"
        accepted, excluded = release_candidates(releases(repo), prefix)
        row["evidence"] += "\nExcluded release tags: " + ", ".join(excluded)[:1000]
        row["evidence"] += "\nConfirmed stable releases: " + ", ".join(accepted)[:1000]
        ignored, patterns = ignored_versions(update, diagnostic)
        status, candidate = observation(pkg, current, diagnostic, code, accepted, ignored, patterns)
        row.update(status=status, candidate=candidate)
        if status in ("current", "new_release"):
            pins = upstream_digests(accepted[current], urls)
            m.require(len(sums) == len(urls) and all(m.match(m.SUM, s) for s in sums),
                      "Invalid current pin")
            m.require(all(pins.get(u, s) == s for u, s in zip(urls, sums)),
                      "Same version published digest changed; never repin")
        if status != "new_release":
            return row
        if blocked:
            row.update(status="open_pr", evidence=row["evidence"] + "\nExisting PR changes package")
            return row
        (old, old_urls, old_sums), shown = show_all(pkg, original)
        m.require((old, old_urls, old_sums) == (current, urls, sums)
                  and len(sums) == len(urls) and all(m.match(m.SUM, s) for s in sums),
                  "Invalid or architecture-dependent original pin")
        checksum_template(original, sums)  # Reject complex checksum before downloading.
        proposed = candidate_template(original, candidate)
        template.write_text(proposed)
        (new, new_urls, new_sums), new_shown = show_all(pkg, proposed, "1")
        m.require(new == candidate and new_sums == sums, "Unexpected candidate metadata")
        expected_urls(urls, new_urls, current, candidate, repo, prefix)
        pins = upstream_digests(accepted[candidate], new_urls)
        # Reuse stage 1 native temporary fetch probe, freshness and verification.
        result = dict(version=new, urls=new_urls, files=[], status="error")
        req = dict(package=pkg, arch="x86_64", op="checksum")
        m.calculate(req, result, template, proposed, ["./xbps-src"], sums, new_shown)
        m.require(result["status"] == "verified", "Checksum not verified")
        generated = [entry["sha256"] for entry in result["files"]]
        m.require(all(pins.get(u, s) == s for u, s in zip(new_urls, generated)),
                  "Published SHA256 mismatch")
        final = checksum_template(proposed, generated)
        template.write_text(final)
        m.require(show_all(pkg, final, "1")[0] == (candidate, new_urls, generated),
                  "Final candidate metadata mismatch")
        diff = "".join(difflib.unified_diff(original.splitlines(True), final.splitlines(True),
                       fromfile=f"a/srcpkgs/{pkg}/template", tofile=f"b/srcpkgs/{pkg}/template"))
        m.require(diff and len(diff) <= 10000, "Invalid candidate diff")
        row.update(status="candidate", diff=diff, files=result["files"],
                   evidence=row["evidence"] + "\nVerified fresh xgensum/fetch and " +
                   (f"{len(pins)} published SHA256 value(s)" if pins else
                    "TLS-confirmed release; no applicable published digest"))
    except URLError as exc:
        row.update(status="network_error", evidence=row["evidence"] + "\n" + str(exc)[:500])
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        row.update(status="uncertain", evidence=row["evidence"] + "\n" + str(exc)[:1000])
    finally:
        if not template.is_file() or template.is_symlink() or template.read_text() != original:
            if template.is_symlink():
                template.unlink()
            template.write_text(original)
    return row


def compute():
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * 1024**3, 2 * 1024**3))
    packages = json.loads(os.environ["PACKAGES"])
    blocked = json.loads(os.environ["BLOCKED"])
    m.require(packages == sorted(set(packages)) and all(m.match(m.NAME, p) for p in packages),
              "Invalid package list")
    m.require(isinstance(blocked, list) and all(m.match(m.NAME, p) for p in blocked),
              "Invalid PR list")
    rows = [dry_package(p, p in blocked) for p in packages]
    print(json.dumps(rows, ensure_ascii=True))


def prior_report(api, run, artifact):
    # API authorization is used only on the trusted runner, never in the container.
    opener = build_opener(m.NoRedirect())
    url = f"https://api.github.com/repos/{api.repo}/actions/artifacts/{artifact}/zip"
    try:
        with opener.open(Request(url, headers={"Authorization": "Bearer " + api.token}),
                         timeout=30) as response:
            data = response.read(m.LIMIT + 1)
    except HTTPError as exc:
        if exc.code != 302:
            exc.close()
            return None
        location = exc.headers.get("Location", "")
        exc.close()
        data = get_https(location, limit=m.LIMIT)
    m.require(len(data) <= m.LIMIT, "Oversized historical report archive")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.infolist()
        m.require(len(info) == 1 and info[0].filename == "report.json"
                  and info[0].file_size <= m.LIMIT, "Invalid historical report archive")
        report = json.loads(archive.read(info[0]), object_pairs_hook=m.unique_object)
    m.require(report["run"] == run["id"] and report["main_sha"] == run["head_sha"]
              and report["fixture"] is False, "Historical report identity mismatch")
    m.require(isinstance(report["packages"], list) and all(
        isinstance(r, dict) and m.match(m.NAME, r.get("package"))
        and isinstance(r.get("status"), str) and "version" in r and "candidate" in r
        for r in report["packages"]), "Invalid history rows")
    return report


def history(api, current):
    path = f"/repos/{api.repo}/actions/workflows/maintenance.yml/runs"
    runs = api.get(path + "?event=workflow_dispatch&branch=main&per_page=100")["workflow_runs"]
    previous = [r for r in runs if r["id"] < current and r["display_title"] == RUN_TITLE]
    result = []
    for run in previous[:MAX_HISTORY]:
        try:
            artifacts = api.get(f"/repos/{api.repo}/actions/runs/{run['id']}/artifacts")["artifacts"]
            matches = [a for a in artifacts if a["name"] == REPORT and not a["expired"]]
            result.append(prior_report(api, run, matches[0]["id"]) if len(matches) == 1 else None)
        except (ValueError, KeyError, TypeError, OSError, m.APIError, zipfile.BadZipFile):
            result.append(None)
    return result


def possible_auto_pr(pr, repo, package):
    # This is only a compute filter. The writer must prove actual App
    # ownership and the exact previous head before mutating anything.
    head = pr.get("head") or {}
    return ((head.get("repo") or {}).get("full_name") == repo
            and head.get("ref") == f"auto-update/{package}"
            and (pr.get("user") or {}).get("type") == "Bot")


def prep():
    write = os.environ.get("WRITE_MODE") == "true"
    fixture = os.environ["FIXTURE"] == "true"
    source = Path("ci/tests/fixtures/auto-update") if fixture else Path("srcpkgs")
    packages = source_packages(source)
    blocked = set()
    histories = []
    if not fixture and packages:
        api = m.API()
        for pr in api.pages(f"/repos/{api.repo}/pulls"):
            if pr["state"] != "open" or pr["base"]["ref"] != "main":
                continue
            files = list(api.pages(f"/repos/{api.repo}/pulls/{pr['number']}/files"))
            if len(files) != api.pr(pr["number"])["changed_files"]:
                raise ValueError("Incomplete open PR file listing")
            for item in files:
                for path in (item["filename"], item.get("previous_filename", "")):
                    parts = path.split("/")
                    if len(parts) >= 2 and parts[0] == "srcpkgs":
                        name = parts[1]
                        alias = source / name
                        if alias.is_symlink():
                            name = os.readlink(alias)
                        if name in packages and not (write and possible_auto_pr(pr, api.repo, name)):
                            blocked.add(name)
        histories = history(api, int(os.environ["GITHUB_RUN_ID"]))
    Path("history.json").write_text(json.dumps(histories))
    m.output(packages=json.dumps(packages), blocked=json.dumps(sorted(blocked)),
             has_packages=str(bool(packages)).lower(), source=str(source))


def annotate(row, histories, threshold, suppress_repeat=True):
    streak = int(row["status"] in ERRORS)
    complete = bool(histories)
    fingerprint = hashlib.sha256(row["diff"].encode()).hexdigest() if row["diff"] else None
    row["candidate_fingerprint"] = fingerprint
    for report in histories:
        if report is None:
            complete = False
            break
        matches = [r for r in report["packages"] if r["package"] == row["package"]
                   and r["version"] == row["version"]]
        if len(matches) != 1:
            complete = False
            break
        prior = matches[0]
        if (suppress_repeat and fingerprint and prior.get("candidate_fingerprint") == fingerprint
                and prior["candidate"] == row["candidate"]):
            row["status"] = "repeat_candidate"
            row["diff"] = None
            row["files"] = []
            break
        if streak and prior["status"] in ERRORS:
            streak += 1
        else:
            break
    row.update(consecutive_errors=streak, history_known=complete,
               persistent_error=streak >= threshold)


def validate_rows(rows, expected):
    m.require(isinstance(rows, list) and [r["package"] for r in rows] == expected,
              "Incomplete package report")
    for row in rows:
        m.require(set(row) == {"package", "status", "candidate", "version", "trusted_source",
                              "evidence", "diff", "files", "attempts"}, "Invalid report fields")
        m.require(row["status"] in ERRORS | {"disabled", "new_release", "current",
                  "only_excluded", "open_pr", "candidate"} and row["attempts"] == 1,
                  "Invalid report status")
        m.require(all(v is None or m.match(m.VERSION, v)
                      for v in (row["version"], row["candidate"])), "Invalid reported version")
        m.require(row["trusted_source"] is None or re.fullmatch(
            r"https://api\.github\.com/repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases",
            row["trusted_source"]), "Invalid trusted source")
        m.require(isinstance(row["evidence"], str) and len(row["evidence"]) <= 8000,
                  "Invalid report evidence")
        if row["status"] == "candidate":
            m.require(row["candidate"] and row["version"] != row["candidate"]
                      and isinstance(row["diff"], str) and len(row["diff"]) <= 10000
                      and row["diff"].startswith(f"--- a/srcpkgs/{row['package']}/template\n")
                      and isinstance(row["files"], list) and 0 < len(row["files"]) <= m.MAX_FILES,
                      "Invalid candidate result")
            for entry in row["files"]:
                m.require(set(entry) == {"filename", "url", "sha256"}
                          and m.file_identity(entry["url"]) == entry["filename"]
                          and m.match(m.SUM, entry["sha256"]), "Invalid candidate file")
        else:
            m.require(row["diff"] is None and row["files"] == [], "Unexpected candidate data")
    return rows


def report():
    fixture = os.environ["FIXTURE"] == "true"
    expected = json.loads(os.environ["PACKAGES"])
    raw = Path("result/result.json")
    rows = json.loads(raw.read_text(), object_pairs_hook=m.unique_object) if expected else []
    validate_rows(rows, expected)
    histories = json.loads(Path("history.json").read_text())
    threshold = int(os.environ.get("ERROR_THRESHOLD", "3"))
    m.require(1 <= threshold <= MAX_HISTORY + 1, "Invalid error threshold")
    for row in rows:
        annotate(row, histories, threshold, suppress_repeat=os.environ.get("WRITE_MODE") != "true")
    sha, upstream = os.environ["GITHUB_SHA"], os.environ["UPSTREAM_REVISION"]
    main = os.environ["MAIN_SHA"]
    m.require(all(m.match(m.SHA, value) for value in (sha, upstream, main)), "Invalid source SHA")
    result = dict(run=int(os.environ["GITHUB_RUN_ID"]), main_sha=main, source_sha=sha, upstream_sha=upstream,
                  fixture=fixture, packages=rows)
    Path("report.json").write_text(json.dumps(result, ensure_ascii=True, indent=2))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("## " + (WRITE_TITLE if os.environ.get("WRITE_MODE") == "true" else RUN_TITLE) + (" (isolated trial)" if fixture else ""), file=summary)
        print(f"Source SHA: `{sha}` — upstream: `{upstream}`", file=summary)
        if not rows:
            print("\nNo accepted source packages; no-op.", file=summary)
        for row in rows:
            print(m.safe_pre(json.dumps(row, ensure_ascii=False, indent=2)), file=summary)
    if fixture:
        m.require(len(rows) == 1 and rows[0]["status"] == "candidate",
                  "Live fixture did not produce verified candidate")


if __name__ == "__main__":
    try:
        {"prep": prep, "compute": compute, "report": report}[sys.argv[1]]()
    except Exception as exc:
        sys.exit("Auto Update failed: " + type(exc).__name__ + ": " +
                 str(exc).replace("\n", " ").replace("\r", " ")[:500])
