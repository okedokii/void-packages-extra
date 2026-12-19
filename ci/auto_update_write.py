"""Privileged Auto Update: validated data only; never execute templates or PR code."""
import base64
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import auto_update as au
import maintenance as m

BODY = "#### Testing the changes\n- I tested the changes in this PR: **NO**"
MARKER = "<!-- auto-update-v1:"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))+")
ASSIGNMENT = re.compile(r'(?m)^distfiles="([A-Za-z0-9+_.:/\-\s${}]+)"$')


def version_key(version):
    m.require(m.match(VERSION, version) and len(version) <= 64,
              "Complex numeric version requires manual review")
    # Conservative numeric comparison: stock cmpver confirmed the update
    # already; do not infer a new version from trailing zeroes alone.
    parts = list(map(int, version.split(".")))
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def newer(old, new):
    before, after = version_key(old), version_key(new)
    return before < after


def path_for(package):
    m.require(m.match(m.NAME, package) and ".." not in package
              and not package.endswith((".", ".lock")), "Unsafe package/ref name")
    return f"srcpkgs/{package}/template"


def subject(package, version):
    path_for(package)
    version_key(version)
    return f"{package}: update to {version}."


def old_urls(original, package, version):
    # Do NOT evaluate shell. Only simple literal GitHub distfiles with
    # pkgname/version expansions are accepted by the writer.
    matches = ASSIGNMENT.findall(original)
    m.require(len(matches) == 1 and len(re.findall(r"(?m)^\s*distfiles=", original)) == 1,
              "Complex distfiles assignment requires manual review")
    raw = re.sub(r"\$\{(pkgname|version)\}|\$(pkgname|version)\b",
                 lambda match: {"pkgname": package, "version": version}[match[1] or match[2]],
                 matches[0])
    urls = raw.split()
    m.require(urls and len(urls) <= m.MAX_FILES and
              all(au.GITHUB_URL.fullmatch(url) for url in urls),
              "Unsupported static source mapping")
    return urls


def checksum_values(template):
    matches = re.findall(r'(?m)^checksum=(?:([0-9a-f]{64})|"([0-9a-f]{64}(?:[ \t\n]+[0-9a-f]{64})*)")$', template)
    m.require(len(matches) == 1, "Complex checksum assignment")
    return (matches[0][0] or matches[0][1]).split()


def reconstruct(original, row):
    package, old, new = row["package"], row["version"], row["candidate"]
    path = path_for(package)
    m.require(newer(old, new) and re.findall(r"(?m)^version=(.*)$", original) == [old]
              and re.findall(r"(?m)^pkgname=(.*)$", original) == [package],
              "Stale package, version or downgrade")
    urls = old_urls(original, package, old)
    repo, prefix = au.channel(urls, old)
    m.require(row["trusted_source"] == f"https://api.github.com/repos/{repo}/releases",
              "Candidate release channel changed")
    new_urls = [entry["url"] for entry in row["files"]]
    sums = [entry["sha256"] for entry in row["files"]]
    m.require(len(set(new_urls)) == len(new_urls)
              and len({entry["filename"] for entry in row["files"]}) == len(new_urls)
              and len(checksum_values(original)) == len(urls), "Unexpected checksum or URL count")
    au.expected_urls(urls, new_urls, old, new, repo, prefix)
    final = au.checksum_template(au.candidate_template(original, new), sums)
    m.require(old_urls(final, package, new) == new_urls, "Unexpected new source mapping")
    diff = "".join(difflib.unified_diff(original.splitlines(True), final.splitlines(True),
                   fromfile="a/" + path, tofile="b/" + path))
    m.require(diff == row["diff"] and hashlib.sha256(diff.encode()).hexdigest() ==
              row["candidate_fingerprint"], "Candidate diff is not exactly the allowed update")
    return final, repo, prefix, urls


def verify_release(row, original, update):
    final, repo, prefix, urls = reconstruct(original, row)
    accepted, _ = au.release_candidates(au.releases(repo), prefix)
    old, new = row["version"], row["candidate"]
    m.require(not update.is_symlink(), "Nonregular update policy")
    ignored, patterns = au.ignored_versions(update, row["evidence"])
    m.require(old in accepted and new in accepted
              and not au.is_ignored(new, ignored, patterns),
              "Release unavailable, excluded or prerelease")
    for version in accepted:
        if not au.is_ignored(version, ignored, patterns):
            m.require(version_key(version) <= version_key(new),
                      "Newer or ambiguous stable release; recalculate")
    # Independent TLS confirmation on the trusted host, no template execution.
    pinned = au.upstream_digests(accepted[old], urls)
    m.require(all(pinned.get(url, digest) == digest
                  for url, digest in zip(urls, checksum_values(original))),
              "Same-version source digest changed")
    files = row["files"]
    pinned = au.upstream_digests(accepted[new], [entry["url"] for entry in files])
    m.require(all(pinned.get(entry["url"], entry["sha256"]) == entry["sha256"]
                  for entry in files), "Published candidate digest mismatch")
    return final


def load_report(path, sha, run, packages):
    m.require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024 * 1024,
              "Missing or oversized report")
    data = json.loads(path.read_text(), object_pairs_hook=m.unique_object)
    m.require(set(data) == {"run", "main_sha", "source_sha", "upstream_sha", "fixture", "packages"}
              and type(data["run"]) is int and data["run"] == run
              and data["main_sha"] == data["source_sha"] == sha
              and m.match(m.SHA, sha) and m.match(m.SHA, data["upstream_sha"])
              and data["fixture"] is False, "Untrusted report identity")
    fields = {"candidate_fingerprint", "consecutive_errors", "history_known", "persistent_error"}
    raw = []
    for row in data["packages"]:
        m.require(fields <= set(row)
                  and type(row["consecutive_errors"]) is int
                  and type(row["history_known"]) is bool
                  and type(row["persistent_error"]) is bool, "Invalid report annotations")
        m.require(row["status"] != "repeat_candidate", "Dry-run repeat report is not writable")
        raw.append({k: v for k, v in row.items() if k not in fields})
    au.validate_rows(raw, packages)
    return [row for row in data["packages"] if row["status"] == "candidate"]


def git(*args, env=None, data=None):
    # Only Git plumbing, no checkout of a proposed branch, filters or hooks.
    if env is None:
        env = dict(os.environ)
        env.pop("GH_TOKEN", None)
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args],
                          input=data, text=True, capture_output=True, env=env, timeout=90)
    m.require(proc.returncode == 0, f"Git {args[0]} failed; stop and recalculate")
    return proc.stdout


def blob(sha, path):
    m.require(m.match(m.SHA, sha), "Invalid object SHA")
    entry = git("ls-tree", sha, "--", path).strip()
    m.require(re.fullmatch(r"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(path), entry),
              "Template is not a regular tracked file")
    content = git("show", f"{sha}:{path}")
    mode, _, object_id, _ = entry.split()
    m.require(git("hash-object", "--stdin", data=content).strip() == object_id,
              "Noncanonical template encoding or line endings")
    return content, mode


def git_env(token):
    env = dict(os.environ)
    env.pop("GH_TOKEN", None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=
               "http.https://github.com/.extraheader", GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " +
               base64.b64encode(("x-access-token:" + token).encode()).decode())
    return env


def refs(env, branch):
    paths = ["refs/heads/main", f"refs/heads/{branch}"]
    lines = git("ls-remote", "--refs", "origin", *paths, env=env).splitlines()
    result = {}
    for line in lines:
        sha, ref = line.split("\t")
        m.require(m.match(m.SHA, sha) and ref in paths and ref not in result, "Invalid remote ref")
        result[ref] = sha
    m.require(paths[0] in result, "Missing main")
    return result[paths[0]], result.get(paths[1])


def affected(api, pr, package):
    files = list(api.pages(f"/repos/{api.repo}/pulls/{pr['number']}/files"))
    fresh = api.pr(pr["number"])
    m.require(len(files) == fresh["changed_files"] and fresh["state"] == "open"
              and fresh["head"]["sha"] == pr["head"]["sha"]
              and fresh["base"]["sha"] == pr["base"]["sha"],
              "Incomplete or concurrently changed PR diff")
    aliases = {package}
    src = Path("srcpkgs")
    for path in src.iterdir():
        if path.is_symlink() and os.readlink(path) == package:
            aliases.add(path.name)
    for item in files:
        for path in (item["filename"], item.get("previous_filename", "")):
            parts = path.split("/")
            if len(parts) >= 2 and parts[0] == "srcpkgs" and parts[1] in aliases:
                return True
    return False


def find_pr(api, package, bot):
    ref = f"auto-update/{package}"
    own = []
    for pr in api.pages(f"/repos/{api.repo}/pulls"):
        if pr["state"] != "open" or pr["base"]["ref"] != "main":
            continue
        same_branch = ((pr["head"].get("repo") or {}).get("full_name") == api.repo
                       and pr["head"]["ref"] == ref)
        if not same_branch and not affected(api, pr, package):
            continue
        m.require(same_branch and pr["user"]["login"] == bot
                  and pr["user"]["type"] == "Bot", "Manual or foreign PR touches package")
        own.append(api.pr(pr["number"]))
    m.require(len(own) <= 1, "Multiple auto PRs")
    return own[0] if own else None


def marker_text(sha, parent, package, version):
    return f"{MARKER}{sha}:{parent}:{package}:{version} -->"


def owned_head(api, pr, head, package, bot, env):
    m.require(pr["state"] == "open" and not pr["draft"] and pr["head"]["sha"] == head
              and pr["head"]["ref"] == f"auto-update/{package}"
              and pr["head"]["repo"]["full_name"] == api.repo
              and pr["base"]["repo"]["full_name"] == api.repo
              and pr["base"]["ref"] == "main" and pr["user"]["login"] == bot
              and pr["user"]["type"] == "Bot" and pr["body"] == BODY,
              "Auto PR identity or body changed")
    # A Git author string is spoofable; authenticate the previous head with
    # the App's own PR comment, not merely a branch prefix or commit author.
    pattern = re.compile(re.escape(MARKER) + r"([0-9a-f]{40}):([0-9a-f]{40}):"
                         + re.escape(package) + r":([0-9.]+) -->")
    markers = []
    for comment in api.comments(pr["number"]):
        if comment["user"]["login"] == bot and comment["user"]["type"] == "Bot":
            first = (comment.get("body") or "").splitlines()
            match = pattern.fullmatch(first[0]) if first else None
            if match:
                markers.append(match.groups())
    m.require(markers and markers[-1][0] == head, "Unproven head or manual commit")
    _, parent, version = markers[-1]
    m.require(pr["title"] == subject(package, version) and pr["commits"] == 1
              and pr["changed_files"] == 1, "Foreign commit, title or diff")
    git("fetch", "--depth=2", "--no-tags", "--no-recurse-submodules", "origin", head, env=env)
    m.require(git("rev-list", "--parents", "-n", "1", head).split() == [head, parent]
              and git("show", "-s", "--format=%B", head).strip() == subject(package, version),
              "Unexpected previous commit")
    path = path_for(package)
    m.require(git("diff", "--name-only", parent, head, "--").splitlines() == [path],
              "Previous commit changed other files")
    original, mode = blob(parent, path)
    previous, oldmode = blob(head, path)
    m.require(mode == oldmode and
              au.checksum_template(au.candidate_template(original, version),
                                   checksum_values(previous)) == previous,
              "Previous commit changed disallowed template content")
    return version, previous, original


def new_commit(parent, path, mode, content, title, bot):
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ)
        env.pop("GH_TOKEN", None)
        env.update(GIT_INDEX_FILE=str(Path(tmp) / "index"), GIT_AUTHOR_NAME=bot,
                   GIT_AUTHOR_EMAIL=bot + "@users.noreply.github.com",
                   GIT_COMMITTER_NAME=bot, GIT_COMMITTER_EMAIL=bot + "@users.noreply.github.com")
        git("read-tree", parent, env=env)
        obj = git("hash-object", "-w", "--stdin", env=env, data=content).strip()
        git("update-index", "--cacheinfo", f"{mode},{obj},{path}", env=env)
        tree = git("write-tree", env=env).strip()
        commit = git("commit-tree", tree, "-p", parent, "-m", title, env=env).strip()
    m.require(m.match(m.SHA, commit) and
              git("diff", "--name-only", parent, commit, "--").splitlines() == [path],
              "Unexpected new commit")
    return commit


def push(env, branch, expected, commit):
    ref = f"refs/heads/{branch}"
    git("push", "--porcelain", f"--force-with-lease={ref}:{expected or ''}",
        "origin", f"{commit}:{ref}", env=env)


def pr_snapshot(pr):
    if pr is None:
        return None
    return tuple(pr[k] for k in ("number", "state", "title", "body", "draft", "commits", "changed_files")) + (
        pr["head"]["sha"], pr["head"]["ref"], pr["base"]["ref"], pr["user"]["login"])


def apply_candidate(api, sha, row, bot, env):
    package = row["package"]
    path = path_for(package)
    branch = f"auto-update/{package}"
    main, head = refs(env, branch)
    m.require(main == sha, "main changed; rerun computation")
    original, mode = blob(sha, path)
    final, _, _, _ = reconstruct(original, row)
    pr = find_pr(api, package, bot)
    if pr:
        m.require(head is not None, "Missing existing PR ref")
        previous_version, previous, previous_base = owned_head(api, pr, head, package, bot, env)
        if row["candidate"] == previous_version:
            m.require(final == previous and original == previous_base,
                      "Same candidate changed; manual review required")
            return f"{package}: unchanged PR #{pr['number']}"
        m.require(newer(previous_version, row["candidate"]), "Older or ambiguous candidate")
    else:
        m.require(head is None, "Existing unowned branch; manual review required")
    title = subject(package, row["candidate"])
    commit = new_commit(sha, path, mode, final, title, bot)
    # Recheck open PRs and refs immediately before the conditional push.
    current = find_pr(api, package, bot)
    m.require(pr_snapshot(current) == pr_snapshot(pr)
              and refs(env, branch) == (sha, head), "main/PR/ref changed; recalculate")
    try:
        push(env, branch, head, commit)
    except ValueError as exc:
        raise RuntimeError("Conditional push rejected or failed; inspect ref and recalculate") from exc
    # No force update or delete on any failure. A partial write leaves an
    # unproven branch for human review, never blindly claims ownership.
    if refs(env, branch) != (sha, commit):
        raise RuntimeError("main or branch changed after push; inspect the branch")
    try:
        return finish_pr(api, pr, sha, row, bot, branch, commit, title)
    except Exception as exc:
        raise RuntimeError("Push completed; PR/provenance needs review") from exc


def finish_pr(api, pr, sha, row, bot, branch, commit, title):
    package = row["package"]
    current = find_pr(api, package, bot)
    if pr:
        m.require(current and current["number"] == pr["number"] and
                  current["head"]["sha"] == commit and current["title"] == pr["title"]
                  and current["body"] == BODY and not current["draft"],
                  "PR changed after push")
        current = api.get(f"/repos/{api.repo}/pulls/{pr['number']}",
                          {"title": title}, "PATCH")
    else:
        m.require(current is None, "Concurrent PR appeared; manual review required")
        current = api.get(f"/repos/{api.repo}/pulls",
                          dict(title=title, body=BODY, head=branch, base="main", draft=False), "POST")
    number = m.number(current["number"])
    m.require(current["head"]["sha"] == commit and current["title"] == title
              and current["head"]["ref"] == branch and current["base"]["ref"] == "main"
              and current["user"]["login"] == bot and current["user"]["type"] == "Bot"
              and current["body"] == BODY and not current["draft"],
              "Unexpected created/updated PR")
    api.get(f"/repos/{api.repo}/issues/{number}/comments", {
        "body": marker_text(commit, sha, package, row["candidate"]) +
                f"\nCandidate verified from main `{sha}`. "
                f"Source checksums prepared before CI. Full Check build is required."
    }, "POST")
    return f"{package}: PR #{number} at {commit}"


def run(write):
    sha = os.environ["GITHUB_SHA"]
    m.require(os.environ["GITHUB_REF"] == "refs/heads/main"
              and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
              and json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["inputs"]["operation"]
              == "auto-update-write" and git("rev-parse", "HEAD").strip() == sha,
              "Write must use trusted main dispatch")
    rows = load_report(Path("report/report.json"), sha, int(os.environ["GITHUB_RUN_ID"]),
                       au.source_packages(Path("srcpkgs")))
    if not write:
        for row in rows:
            path = path_for(row["package"])
            original, _ = blob(sha, path)
            verify_release(row, original, Path(path).with_name("update"))
        return
    api = m.API()
    bot = os.environ["APP_SLUG"] + "[bot]"
    m.require(m.match(m.ACTOR, bot), "Invalid App identity")
    m.require(git("remote", "get-url", "origin").strip() in {
        f"https://github.com/{api.repo}", f"https://github.com/{api.repo}.git"},
        "Unexpected git remote")
    install = api.get("/installation/repositories?per_page=100")
    m.require(install["total_count"] == 1 and
              [r["full_name"] for r in install["repositories"]] == [api.repo],
              "Installation token not scoped to this repository")
    env = git_env(api.token)
    m.require(refs(env, "auto-update/scope-check")[0] == sha,
              "main changed; recalculate")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("## Auto Update write", file=summary)
        if not rows:
            print("No eligible candidates; no mutation.", file=summary)
        for row in rows:
            try:
                result = apply_candidate(api, sha, row, bot, env)
            except ValueError as exc:
                result = f"{row['package']}: blocked — {exc}"
            print(m.safe_pre(result), file=summary)
            print(result)


if __name__ == "__main__":
    try:
        m.require(sys.argv[1:] in (["validate"], ["write"]), "Invalid command")
        run(sys.argv[1] == "write")
    except Exception as exc:
        sys.exit("Auto Update write failed: " + type(exc).__name__ + ": " +
                 str(exc).replace("\n", " ").replace("\r", " ")[:500])
