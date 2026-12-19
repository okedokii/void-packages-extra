"""PR maintenance: trusted request/result handling; isolated Void computation."""
import base64
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import re
import resource
import selectors
import shlex
import signal
import time
import subprocess
import sys
import tempfile
from urllib.parse import quote, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]{0,127}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+~-]{0,127}")
SHA = re.compile(r"[0-9a-f]{40}")
SUM = re.compile(r"[0-9a-f]{64}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ACTOR = re.compile(r"[A-Za-z0-9_-]+(?:\[bot\])?")
ARCHES = ("x86_64", "i686", "x86_64-musl", "aarch64", "aarch64-musl",
          "armv7l", "armv6l-musl")
OPS = ("checksum", "update-check")
LIMIT = 65536
SETUP_LOG_LIMIT = 16384
MAX_FILES = 32
BOT_ID = 41898282  # GitHub Actions bot on github.com


def require(condition, message):
    if not condition:
        raise ValueError(message)


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def number(value):
    require(isinstance(value, (str, int)) and not isinstance(value, bool)
            and re.fullmatch(r"[1-9][0-9]{0,18}", str(value)), "Invalid PR number")
    return int(value)


def command(body):
    lines = [line.strip() for line in body.splitlines()
             if re.match(r"^\s*/(?:checksum|update-check)(?:\s|$)", line)]
    if not lines:
        return None
    require(len(lines) == 1, "Use exactly one maintenance command on its own line")
    words = lines[0].split()
    require(len(words) <= 3, "Use /checksum or /update-check [package] [architecture]")
    return words[0][1:], *(words[1:] + [""] * (3 - len(words)))


def valid_options(op, package, arch, previous):
    require(op in OPS, "Unknown operation")
    require(not package or match(NAME, package), "Invalid package")
    require(arch in ARCHES, "Unsupported architecture")
    require(not previous or (op == "update-check" and match(VERSION, previous)),
            "Invalid previous version")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class APIError(RuntimeError):
    """Failed GitHub API operation, without headers or response contents."""


class API:
    def __init__(self):
        self.opener = build_opener(NoRedirect())
        self.token = os.environ["GH_TOKEN"]
        self.repo = os.environ["GITHUB_REPOSITORY"]
        require(match(REPO, self.repo), "Invalid repository")

    def get(self, path, body=None, method="GET"):
        req = Request("https://api.github.com" + path,
                      data=None if body is None else json.dumps(body).encode(),
                      method=method, headers={
                          "Authorization": "Bearer " + self.token,
                          "Accept": "application/vnd.github+json",
                          "Content-Type": "application/json",
                          "X-GitHub-Api-Version": "2022-11-28",
                      })
        try:
            with self.opener.open(req, timeout=30) as response:
                data = response.read(16 * 1024 * 1024 + 1)
        except HTTPError as exc:
            # Never log headers, bodies, query strings or redirect URLs.
            route = re.sub(r"[^A-Za-z0-9_./%:-]", "?", urlsplit(path).path)[:240]
            request_id = (exc.headers or {}).get("X-GitHub-Request-Id", "")
            detail = (f" (request {request_id})"
                      if re.fullmatch(r"[A-Za-z0-9:-]{1,100}", request_id) else "")
            exc.close()
            raise APIError(f"GitHub API {method} {route}: HTTP {exc.code}{detail}") from None
        require(len(data) <= 16 * 1024 * 1024, "API response too large")
        return json.loads(data)

    def pages(self, path):
        for page in range(1, 31):
            items = self.get(f"{path}?per_page=100&page={page}")
            require(isinstance(items, list), "Invalid paginated response")
            yield from items
            if len(items) < 100:
                return
        raise ValueError("Too many API items; manual maintenance required")

    def pr(self, pr):
        return self.get(f"/repos/{self.repo}/pulls/{pr}")

    def comments(self, pr):
        return self.pages(f"/repos/{self.repo}/issues/{pr}/comments")


def authorized(api, actor, sender_id):
    require(match(ACTOR, actor) and type(sender_id) is int and sender_id > 0,
            "Invalid actor identity")
    require(actor != "github-actions[bot]", "Workflow bot cannot request maintenance")
    permission = api.get(f"/repos/{api.repo}/collaborators/{quote(actor, safe='')}/permission")
    user = permission.get("user") or {}
    require(user.get("id") == sender_id and user.get("login", "").lower() == actor.lower()
            and permission.get("permission") in ("write", "maintain", "admin"),
            "Actor has no verified write permission")


def pr_identity(api, pr, data):
    require(data.get("state") == "open" and data.get("number") == pr
            and data["base"]["repo"]["full_name"] == api.repo
            and data["base"]["ref"] == "main", "Expected an open PR targeting main")
    repo = data["head"]["repo"]["full_name"]
    sha = data["head"]["sha"]
    require(match(REPO, repo) and match(SHA, sha), "Invalid PR head")
    return repo, sha


def tree(api, repo, sha):
    require(match(REPO, repo) and match(SHA, sha), "Invalid tree reference")
    data = api.get(f"/repos/{repo}/git/trees/{sha}")
    require(not data.get("truncated"), "Truncated source tree")
    return {entry["path"]: entry for entry in data["tree"]}


def changed_packages(api, pr, data, repo, sha):
    base = f"/repos/{repo}/git"
    commit = api.get(f"{base}/commits/{sha}")
    root = tree(api, repo, commit["tree"]["sha"])
    src = root.get("srcpkgs")
    require(src and src["type"] == "tree", "PR has no source package directory")
    entries = tree(api, repo, src["sha"])
    changed = set()
    count = 0
    for item in api.pages(f"/repos/{api.repo}/pulls/{pr}/files"):
        count += 1
        for path in (item["filename"], item.get("previous_filename", "")):
            parts = path.split("/")
            if len(parts) >= 2 and parts[0] == "srcpkgs" and match(NAME, parts[1]):
                changed.add(parts[1])
    require(count == data["changed_files"], "PR file list incomplete or changed")
    packages = set()
    for name in sorted(changed):
        entry = entries.get(name)
        if entry and entry["mode"] == "120000":
            blob = api.get(f"{base}/blobs/{entry['sha']}")
            require(blob.get("encoding") == "base64" and blob.get("size", 999) <= 128,
                    "Invalid subpackage link")
            name = base64.b64decode(blob["content"]).decode("ascii")
            require(match(NAME, name), "Unsafe subpackage link")
            entry = entries.get(name)
        if entry and entry["type"] == "tree":
            template = tree(api, repo, entry["sha"]).get("template", {})
            if template.get("mode") in ("100644", "100755"):
                packages.add(name)
    return packages


def validate_request(req):
    require(isinstance(req, dict) and set(req) == {
        "pr", "repo", "sha", "package", "arch", "op", "previous"}, "Invalid request schema")
    require(type(req["pr"]) is int and number(req["pr"]) == req["pr"]
            and match(REPO, req["repo"]) and match(SHA, req["sha"])
            and match(NAME, req["package"]), "Invalid request identity")
    valid_options(req["op"], req["package"], req["arch"], req["previous"])
    require(isinstance(req["previous"], str), "Invalid previous version")
    return req


def key(req):
    return hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()


def marker(req, ok):
    return f"<!-- void-maintenance:{key(req)}:{'ok' if ok else 'error'} -->"


def existing(api, req):
    for comment in api.comments(req["pr"]):
        user = comment.get("user") or {}
        if user.get("id") != BOT_ID or user.get("login") != "github-actions[bot]":
            continue
        body = comment.get("body") or ""
        if body.startswith(marker(req, True)):
            # An update observation is time-sensitive; checksum is a snapshot.
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(
                comment["updated_at"].replace("Z", "+00:00"))
            if req["op"] == "checksum" or age < dt.timedelta(hours=24):
                return comment, True
            return comment, False
        if body.startswith(marker(req, False)):
            return comment, False
    return None, False


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for name, value in values.items():
            value = json.dumps(value, separators=(",", ":")) if isinstance(value, dict) else str(value)
            require("\n" not in value and "\r" not in value, "Invalid workflow output")
            print(f"{name}={value}", file=out)


def resolve():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    kind = os.environ["GITHUB_EVENT_NAME"]
    api = API()
    if kind == "issue_comment":
        if not event.get("issue", {}).get("pull_request"):
            return
        raw = event["comment"]["body"]
        if not re.search(r"(?m)^\s*/(?:checksum|update-check)(?:\s|$)", raw):
            return
        pr = number(event["issue"]["number"])
    elif kind == "workflow_dispatch":
        pr = number(event["inputs"]["pr"])
    else:
        raise ValueError("Unexpected event")
    sender = event["sender"]
    authorized(api, sender["login"], sender["id"])
    require(sender["login"].lower() == os.environ["GITHUB_ACTOR"].lower()
            and os.environ["GITHUB_TRIGGERING_ACTOR"].lower() == sender["login"].lower(),
            "Actor mismatch; submit a new request instead of a rerun")
    data = api.pr(pr)
    repo, sha = pr_identity(api, pr, data)
    output(pr=pr, sha=sha)
    try:
        if kind == "issue_comment":
            op, package, arch = command(raw)
            previous = expected = ""
        else:
            inputs = event["inputs"]
            op, package, arch = (inputs["operation"], inputs.get("package", ""),
                                 inputs.get("architecture", ""))
            expected, previous = inputs.get("sha", ""), inputs.get("previous_version", "")
        arch = arch or "x86_64"
        valid_options(op, package, arch, previous)
        require(not expected or (match(SHA, expected) and expected == sha),
                "Expected SHA is not the current PR head")
        packages = changed_packages(api, pr, data, repo, sha)
        if not package:
            require(len(packages) == 1,
                    "Select one changed source package explicitly: " +
                    (", ".join(sorted(packages))[:512] or "(none)"))
            package = next(iter(packages))
        require(package in packages, "Package is not a changed source package of this PR")
        current = api.pr(pr)
        require(pr_identity(api, pr, current) == (repo, sha)
                and current["base"]["sha"] == data["base"]["sha"], "PR changed; request again")
        req = validate_request(dict(pr=pr, repo=repo, sha=sha, package=package,
                                    arch=arch, op=op, previous=previous))
        _, cached = existing(api, req)
        output(request=req, repo=repo, package=package, arch=arch, request_key=key(req),
               cached="true" if cached else "false")
    except (ValueError, KeyError) as exc:
        # Only authorized open PRs get a diagnostic comment.
        output(notice=str(exc)[:700].replace("\n", " ").replace("\r", " "))


def validate_url(url):
    require(isinstance(url, str) and 1 <= len(url) <= 2048
            and all(33 <= ord(c) <= 126 for c in url), "Invalid distfile URL")
    source, sep, rename = url.partition(">")
    parsed = urlsplit(source)
    require(parsed.scheme in ("https", "http", "ftp") and parsed.hostname
            and not parsed.username and not parsed.password and not parsed.fragment
            and "<" not in source and ">" not in source and "\\" not in source,
            "Unsupported distfile URL")
    require(not sep or (rename and ">" not in rename), "Invalid distfile rename")
    return source, rename


def file_identity(url):
    source, rename = validate_url(url)
    name = rename or source.rsplit("/", 1)[-1]
    require(match(NAME, name) and not name.endswith(".part"), "Ambiguous distfile filename")
    return name


def metadata(text, package, checksum=True):
    fields = {}
    for line in text.splitlines():
        m = re.fullmatch(r"(pkgname|version|distfiles|checksum):\s+([^\r\n]+)", line)
        if m:
            fields.setdefault(m[1], []).append(m[2])
    require(fields.get("pkgname") == [package] and len(fields.get("version", [])) == 1
            and match(VERSION, fields["version"][0]), "Invalid xbps-src show metadata")
    urls = fields.get("distfiles", [])
    require(len(urls) <= MAX_FILES, "Too many distfiles")
    for url in urls:
        validate_url(url)
    if checksum:
        names = [file_identity(url) for url in urls]
        require(len(names) == len(set(names)), "Duplicate distfile filenames; manual handling")
    return fields["version"][0], urls, fields.get("checksum", [])


def command_output(args, timeout=120, allow_failure=False, env=None, limit=LIMIT):
    data = bytearray()
    deadline = time.monotonic() + timeout
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          start_new_session=True, env=env) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    require(remaining > 0 and selector.select(remaining),
                            "Command timed out")
                    chunk = os.read(proc.stdout.fileno(), min(8192, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    require(len(data) <= limit, "Command output exceeded limit")
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    report = data.decode("utf-8", errors="replace")
    if proc.returncode and not allow_failure:
        raise ValueError(f"{args[0]} failed (exit {proc.returncode}): " + report[-1800:])
    return proc.returncode, report


def run_container(args, directory, timeout=17 * 60):
    """Drain both Docker streams to EOF without logging untrusted output."""
    directory.mkdir(exist_ok=True)
    result = bytearray()
    setup = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ, "result")
                    selector.register(proc.stderr, selectors.EVENT_READ, "setup")
                    while selector.get_map():
                        remaining = deadline - time.monotonic()
                        ready = selector.select(max(0, remaining))
                        require(remaining > 0 and ready, "Container timed out")
                        for event, _ in ready:
                            chunk = os.read(event.fd, 8192)
                            if not chunk:
                                selector.unregister(event.fileobj)
                            elif event.data == "result":
                                # Keep a byte beyond the limit to detect overflow.
                                result.extend(chunk[:max(0, LIMIT + 1 - len(result))])
                            else:
                                # Keep the diagnostic tail; drain all earlier bytes.
                                setup.extend(chunk)
                                del setup[:-SETUP_LOG_LIMIT]
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except BaseException:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise
    finally:
        (directory / "result.json").write_bytes(result)
        (directory / "setup.log").write_bytes(setup)
    if proc.returncode:
        # Preserve the actual process exit status, including a signal.
        print(f"Container command failed (exit {proc.returncode}); see setup.log",
              file=sys.stderr)
        return proc.returncode if proc.returncode > 0 else 128 - proc.returncode
    require(0 < len(result) <= LIMIT, "Container result missing or oversized")
    return 0


def arch_args(arch):
    return ["-A" if arch.startswith(("x86_64", "i686")) else "-a", arch]


def checksum_files(directory, urls, sums):
    require(len(sums) == len(urls) and all(match(SUM, s) for s in sums),
            "Incomplete or non-SHA256 checksum list")
    names = [file_identity(url) for url in urls]
    require(directory.is_dir() and not directory.is_symlink()
            and set(p.name for p in directory.iterdir()) == set(names),
            "Missing, partial or unexpected downloaded files")
    rows = []
    for name, url, expected in zip(names, urls, sums):
        path = directory / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0,
                "Invalid downloaded file")
        _, digest = command_output(["xbps-digest", str(path)])
        require(digest.strip() == expected, "Downloaded SHA256 does not match xgensum")
        rows.append(dict(url=url, filename=name, sha256=expected))
    return rows


def compute(req):
    pkg, arch = req["package"], req["arch"]
    template = Path("srcpkgs") / pkg / "template"
    opts = ["./xbps-src", *arch_args(arch)]
    original = template.read_text()
    _, text = command_output([*opts, "show", pkg])
    version, urls, sums = metadata(text, pkg, checksum=req["op"] == "checksum")
    result = dict(request=req, version=version, urls=urls, files=[], diagnostics="",
                  status="error", observed_version=version)
    try:
        return calculate(req, result, template, original, opts, sums, text)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result["status"] = "error"
        result["files"] = []
        result["diagnostics"] = str(exc)[-12000:]
        return result


def fetch_probe(package, version, urls, sums):
    """A disposable native bootstrap template for ordinary, resolved distfiles.

    Only fetch is invoked. No package build, target sysroot, nested namespace,
    or execution of the original template's build/fetch functions is needed.
    """
    require(match(NAME, package) and match(VERSION, version), "Invalid probe identity")
    require(urls and (not sums or len(sums) == len(urls)), "Invalid probe distfiles")
    for url in urls:
        file_identity(url)
    require(all(match(SUM, s) for s in sums), "Invalid probe checksum")
    return "\n".join((
        "pkgname=" + package, "version=" + version, "revision=1",
        "short_desc='Temporary checksum probe'",
        "homepage=https://example.invalid", "license=MIT",
        "bootstrap=yes", "do_install() { :; }",
        "distfiles=" + shlex.quote(" ".join(urls)),
        "checksum=" + shlex.quote(" ".join(sums or ["0" * 64] * len(urls))),
        "",
    ))


def check_fetch_hooks(original, shown):
    # A probe must not silently bypass a custom fetch implementation from
    # the proposed template, its declared build style or its build helpers.
    scripts = [original]
    for line in shown.splitlines():
        m = re.fullmatch(r"(build_style|build_helper):\s+(\S+)", line)
        if not m:
            continue
        kind, name = m.groups()
        require(match(NAME, name), "Invalid fetch-related metadata")
        dirs = (("common/environment/build-style", "common/build-style")
                if kind == "build_style" else ("common/build-helper",))
        for directory in dirs:
            path = Path(directory) / (name + ".sh")
            if path.is_file():
                scripts.append(path.read_text())
    require(not any(re.search(r"\b(?:pre_fetch|do_fetch|post_fetch)\b", script)
                    for script in scripts), "Custom fetch hooks require manual handling")


def calculate(req, result, template, original, opts, sums, shown=""):
    pkg, arch = req["package"], req["arch"]
    version, urls = result["version"], result["urls"]
    if req["op"] == "update-check":
        if req["previous"]:
            require(req["previous"] != version, "Previous version equals current version")
            new, count = re.subn(r"(?m)^version=[^\s'\"$]+$",
                                 "version=" + req["previous"], original)
            require(count == 1, "Previous-version trial needs a literal version assignment")
            template.write_text(new)
            _, text = command_output([*opts, "show", pkg])
            observed, _, _ = metadata(text, pkg, checksum=False)
            require(observed == req["previous"], "Previous-version override did not take effect")
            result["observed_version"] = observed
        code, diagnostic = command_output(
            [*opts, "update-check", pkg], timeout=180, allow_failure=True,
            env={**os.environ, "XBPS_UPDATE_CHECK_VERBOSE": "1"})
        result["diagnostics"] = diagnostic[-12000:]
        if not code and "update-check DISABLED" in diagnostic:
            result["status"] = "disabled"
        elif not code and re.search(r"found version \S+", diagnostic):
            result["status"] = "observed"
        else:
            result["status"] = "error"
        return result

    require(urls, "No distfiles; manual handling required")
    require(not sums or (len(sums) == len(urls) and all(match(SUM, s) for s in sums)),
            "Contents checksums, mixed or ambiguous lists require manual handling")
    check_fetch_hooks(original, shown)
    require(len(re.findall(r"(?m)^checksum=", original)) == 1,
            "Expected one checksum assignment; manual handling required")
    # Resolve using the requested architecture above; downloading those
    # exact URLs is architecture-independent. Stock host fetch for a temporary
    # bootstrap template needs no base-chroot or user namespace. Use a fresh
    # native masterdir/hostdir; no build or dependency installation.
    probe = fetch_probe(pkg, version, urls, sums)
    template.unlink()
    template.write_text(probe)
    with Path("etc/conf").open("a") as conf:
        conf.write('\nXBPS_DISTFILES_MIRROR=""\nXBPS_DISTFILES_FALLBACK=""\n')
    native_opts = ["./xbps-src"]
    with tempfile.TemporaryDirectory(prefix="maintenance-") as host:
        _, log = command_output(["xgensum", "-i", "-H", host, pkg], timeout=480)
        for url in urls:
            require(f"fetching distfile '{file_identity(url)}' from '{url}'" in log,
                    "No fresh fetch evidence for expected distfile")
        _, text = command_output([*native_opts, "show", pkg])
        after, after_urls, generated = metadata(text, pkg)
        require((after, after_urls) == (version, urls), "Version or distfiles changed")
        directory = Path(host) / "sources" / f"{pkg}-{version}"
        rows = checksum_files(directory, urls, generated)
        # Clear the upstream fetch-done marker before normal verification.
        # Clean preserves the downloaded distfiles in hostdir.
        command_output([*native_opts, "-H", host, "-I", "clean", pkg], timeout=60)
        command_output([*native_opts, "-H", host, "-I", "fetch", pkg], timeout=120)
        require(checksum_files(directory, urls, generated) == rows,
                "Downloads changed during verification")
        result["files"] = rows
        result["status"] = "verified"
        result["diagnostics"] = ("Old pin differs; do not accept a changed archive for "
                                 "the same version without independent verification."
                                 if sums and sums != generated else
                                 "Resolved distfiles verified with xgensum, xbps-digest and native xbps-src fetch in a temporary bootstrap template (no build).")
    return result


def validate_result(data, req):
    require(isinstance(data, dict) and set(data) == {
        "request", "version", "observed_version", "urls", "files",
        "diagnostics", "status"}, "Invalid result schema")
    require(validate_request(data["request"]) == req, "Result request mismatch")
    require(match(VERSION, data["version"]) and match(VERSION, data["observed_version"]),
            "Invalid result version")
    require(data["observed_version"] == (req["previous"] or data["version"])
            or (data["status"] == "error" and data["observed_version"] == data["version"]),
            "Unexpected observed version")
    require(isinstance(data["diagnostics"], str) and len(data["diagnostics"]) <= 12000,
            "Invalid diagnostics")
    require(isinstance(data["urls"], list) and len(data["urls"]) <= MAX_FILES,
            "Invalid URL list")
    for url in data["urls"]:
        validate_url(url)
    require(isinstance(data["files"], list), "Invalid files")
    if req["op"] == "checksum":
        if data["status"] == "error":
            require(not data["files"] and data["diagnostics"], "Invalid checksum error")
            return data
        names = [file_identity(url) for url in data["urls"]]
        require(len(names) == len(set(names)), "Ambiguous result filenames")
        require(data["status"] == "verified" and names and len(data["files"]) == len(names),
                "Checksum result is incomplete")
        for entry, name, url in zip(data["files"], names, data["urls"]):
            require(isinstance(entry, dict) and set(entry) == {"url", "filename", "sha256"}
                    and entry["url"] == url and entry["filename"] == name
                    and match(SUM, entry["sha256"]), "Invalid checksum entry")
    else:
        require(not data["files"] and data["status"] in ("observed", "disabled", "error"),
                "Invalid update-check result")
        if data["status"] == "observed":
            require(re.search(r"found version \S+", data["diagnostics"]),
                    "No observed version evidence")
        if data["status"] == "disabled":
            require("update-check DISABLED" in data["diagnostics"], "No disabled evidence")
    return data


def safe_pre(text):
    # No markdown delimiters, HTML tags, mentions, workflow commands or clickable URLs.
    return "<pre>" + html.escape("".join(
        c if c in "\n\t" or (c.isprintable() and c not in "\r") else "?"
        for c in text)).replace("@", "&#64;") + "</pre>"


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "Duplicate JSON field")
        obj[key] = value
    return obj


def publish():
    api = API()
    pr = number(os.environ["TARGET_PR"])
    sha = os.environ["TARGET_SHA"]
    require(match(SHA, sha), "Invalid target SHA")
    repo, current = pr_identity(api, pr, api.pr(pr))
    run = number(os.environ["GITHUB_RUN_ID"])
    link = f"https://github.com/{api.repo}/actions/runs/{run}"
    if sha != current:
        print("PR head changed; not publishing a stale result")
        return
    notice = os.environ.get("NOTICE", "")
    if notice:
        api.get(f"/repos/{api.repo}/issues/{pr}/comments",
                {"body": f"Maintenance request rejected for `{sha}`. [Run]({link})\n\n"
                         + safe_pre(notice)}, "POST")
        raise ValueError("Maintenance request rejected")
    req = validate_request(json.loads(os.environ["REQUEST"]))
    require((req["pr"], req["sha"], req["repo"]) == (pr, sha, repo), "Target mismatch")
    old, cached = existing(api, req)
    if cached:
        print("Valid result reused; no duplicate comment")
        return
    data = None
    try:
        require(os.environ["COMPUTE_RESULT"] == "success", "Computation job failed")
        path = Path("result/result.json")
        require(path.is_file() and not path.is_symlink() and path.stat().st_size <= LIMIT,
                "Missing or oversized result artifact")
        data = validate_result(json.loads(path.read_text(), object_pairs_hook=unique_object), req)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        problem = str(exc)[:500]
    ok = data is not None and data["status"] != "error"
    body = (marker(req, ok) + f"\n**{req['op']}** — "
            + ("result" if ok else "failed / requires manual review") +
            f"\n\nPackage: `{req['package']}` | architecture: `{req['arch']}`"
            f"\nHead: `{sha}` | [Run]({link})\n")
    if data:
        body += (f"\nTemplate version: `{data['version']}` | "
                 f"Checked version: `{data['observed_version']}`\n")
        if data["files"]:
            body += safe_pre("\n".join(f"{r['sha256']}  {r['url']}" for r in data["files"]))
        elif data["urls"]:
            body += safe_pre("\n".join(data["urls"]))
        body += "\n" + safe_pre(data["diagnostics"])
        if req["op"] == "update-check":
            body += ("\n\nDiagnostic only: verify stable/ignored versions independently "
                     "against TLS-verified upstream releases; no output does not prove currency.")
    else:
        body += "\n" + safe_pre(problem)
    body += "\n\nNo changes pushed; no package build requested."
    # Recheck after reading the artifact; comments are explicitly SHA-bound.
    if pr_identity(api, pr, api.pr(pr)) != (repo, sha):
        return
    if old:
        api.get(f"/repos/{api.repo}/issues/comments/{number(old['id'])}",
                {"body": body}, "PATCH")
    else:
        api.get(f"/repos/{api.repo}/issues/{pr}/comments", {"body": body}, "POST")
    require(ok, "Maintenance did not produce a verified/observed result")


def main():
    mode = sys.argv[1]
    if mode == "resolve":
        resolve()
    elif mode == "publish":
        publish()
    elif mode == "run-container":
        sys.exit(run_container(sys.argv[2:], Path("result")))
    elif mode == "compute":
        # Bound child output and archives per file, plus runner/container timeout.
        resource.setrlimit(resource.RLIMIT_FSIZE, (2 * 1024**3, 2 * 1024**3))
        req = validate_request(json.loads(os.environ["REQUEST"]))
        try:
            result = compute(req)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            # No untrusted text on GitHub runner stdout; structured error only.
            result = dict(request=req, version="unknown", observed_version=req["previous"] or "unknown",
                          urls=[], files=[], diagnostics=str(exc)[-12000:], status="error")
        print(json.dumps(result, ensure_ascii=True))
    else:
        raise ValueError("Unknown maintenance role")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, APIError) as exc:
        # One bounded line, with a fixed prefix, never a workflow command.
        sys.exit("Maintenance failed: " + str(exc).replace("\n", " ").replace("\r", " ")[:500])
    except Exception as exc:
        sys.exit("Maintenance failed: " + type(exc).__name__)
