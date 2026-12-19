"""Offline writer security/lease tests; no upstream or GitHub mutations."""
import difflib
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_update as au
import auto_update_write as w

OLD = "a" * 64
NEW = "b" * 64
SHA = "1" * 40
HEAD = "2" * 40
COMMIT = "3" * 40
PKG = "demo"
PATH = "srcpkgs/demo/template"
BOT = "overlay[bot]"
BASE = (
    "pkgname=demo\nversion=1.1\nrevision=4\n"
    'distfiles="https://github.com/owner/demo/archive/refs/tags/v${version}.tar.gz"\n'
    f"checksum={OLD}\n"
    "makedepends=libX11-devel\n"
)


def row(version="1.2", base=BASE, checksum=NEW):
    final = au.checksum_template(au.candidate_template(base, version), [checksum])
    diff = "".join(difflib.unified_diff(base.splitlines(True), final.splitlines(True),
                   fromfile="a/" + PATH, tofile="b/" + PATH))
    return dict(package=PKG, status="candidate", candidate=version, version="1.1",
                trusted_source="https://api.github.com/repos/owner/demo/releases",
                evidence="confirmed", diff=diff, files=[{
                    "url": f"https://github.com/owner/demo/archive/refs/tags/v{version}.tar.gz",
                    "filename": f"v{version}.tar.gz", "sha256": checksum}],
                attempts=1, candidate_fingerprint=hashlib.sha256(diff.encode()).hexdigest(),
                consecutive_errors=0, history_known=False, persistent_error=False)


def pr():
    return dict(number=7, state="open", draft=False, title=w.subject(PKG, "1.2"),
                body=w.BODY, commits=1, changed_files=1,
                user=dict(login=BOT, type="Bot"),
                head=dict(sha=HEAD, ref="auto-update/demo", repo=dict(full_name="owner/repo")),
                base=dict(sha=SHA, ref="main", repo=dict(full_name="owner/repo")))


class WriteTests(unittest.TestCase):
    def test_strict_diff_and_channel(self):
        got, repo, prefix, urls = w.reconstruct(BASE, row())
        self.assertIn("revision=1\n", got)
        self.assertIn("makedepends=libX11-devel\n", got)
        self.assertEqual((repo, prefix), ("owner/demo", "v"))
        for bad in (
            {**row(), "candidate": "1.0"},
            {**row(), "candidate": "1.2rc1"},
            {**row(), "candidate": "01.2"},
            {**row(), "trusted_source": "https://api.github.com/repos/other/demo/releases"},
            {**row(), "candidate_fingerprint": OLD},
            {**row(), "diff": row()["diff"] + "+depends=evil\n"},
            {**row(), "files": [{**row()["files"][0], "url": "https://evil.example/v1.2.tar.gz"}]},
            row("1.2", BASE.replace("libX11-devel", "other-devel")),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                w.reconstruct(BASE, bad)
        with self.assertRaises(ValueError):
            w.reconstruct(BASE.replace("${version}", "$(something)"), row())

    def test_report_identity_and_schema(self):
        report = dict(run=17, main_sha=SHA, source_sha=SHA, upstream_sha=HEAD,
                      fixture=False, packages=[row()])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            path.write_text(json.dumps(report))
            self.assertEqual(w.load_report(path, SHA, 17, [PKG]), [row()])
            for bad in ({**report, "fixture": True}, {**report, "main_sha": HEAD},
                        {**report, "run": 18}, {**report, "packages": []},
                        {**report, "packages": [{**row(), "status": "repeat_candidate"}]}):
                path.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    w.load_report(path, SHA, 17, [PKG])
            path.write_text(json.dumps({**report, "packages": []}))
            self.assertEqual(w.load_report(path, SHA, 17, []), [])

    def test_revalidate_live_channel_and_digest(self):
        current = dict(tag_name="v1.1", prerelease=False, draft=False, assets=[])
        candidate = dict(tag_name="v1.2", prerelease=False, draft=False, assets=[])
        with tempfile.TemporaryDirectory() as tmp, patch.object(au, "releases") as releases:
            update = Path(tmp) / "update"
            releases.return_value = [current, candidate]
            self.assertIn("version=1.2", w.verify_release(row(), BASE, update))
            for bad in ([current, {**candidate, "prerelease": True}],
                        [current], [current, candidate, {**candidate, "tag_name": "v1.3"}]):
                releases.return_value = bad
                with self.assertRaises(ValueError):
                    w.verify_release(row(), BASE, update)
            releases.return_value = [current, candidate]
            update.write_text("ignore=1.2\n")
            with self.assertRaises(ValueError):
                w.verify_release(row(), BASE, update)

    def test_manual_pr_and_spoofed_provenance(self):
        api = Mock(repo="owner/repo")
        fake = pr()
        fake["user"] = dict(login="human", type="User")
        api.pages.return_value = [fake]
        with self.assertRaisesRegex(ValueError, "Manual or foreign"):
            w.find_pr(api, PKG, BOT)
        api.comments.return_value = [dict(user=dict(login="human", type="User"),
                                          body=w.marker_text(HEAD, SHA, PKG, "1.2"))]
        with self.assertRaisesRegex(ValueError, "Unproven head"):
            w.owned_head(api, pr(), HEAD, PKG, BOT, {})
        api.comments.return_value = [dict(user=dict(login=BOT, type="Bot"),
                                          body=w.marker_text(COMMIT, SHA, PKG, "1.2"))]
        with self.assertRaisesRegex(ValueError, "Unproven head"):
            w.owned_head(api, pr(), HEAD, PKG, BOT, {})

    @patch.object(w, "push")
    @patch.object(w, "new_commit", return_value=COMMIT)
    @patch.object(w, "owned_head")
    @patch.object(w, "find_pr")
    @patch.object(w, "blob", return_value=(BASE, "100644"))
    @patch.object(w, "refs", return_value=(SHA, HEAD))
    def test_repeat_newer_and_race(self, refs, blob, find, owned, new_commit, push):
        api = Mock(repo="owner/repo")
        find.return_value = pr()
        final = w.reconstruct(BASE, row())[0]
        owned.return_value = ("1.2", final, BASE)
        self.assertIn("unchanged", w.apply_candidate(api, SHA, row(), BOT, {}))
        push.assert_not_called()
        new_commit.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Same candidate changed"):
            w.apply_candidate(api, SHA, row(checksum="c"*64), BOT, {})
        with patch.object(w, "finish_pr", return_value="updated") as finish:
            refs.side_effect = [(SHA, HEAD), (SHA, HEAD), (SHA, COMMIT)]
            self.assertEqual(w.apply_candidate(api, SHA, row("1.3"), BOT, {}), "updated")
            push.assert_called_once_with({}, "auto-update/demo", HEAD, COMMIT)
            finish.assert_called_once()
        push.reset_mock()
        refs.side_effect = [(SHA, HEAD), (COMMIT, HEAD)]
        with self.assertRaisesRegex(ValueError, "changed"):
            w.apply_candidate(api, SHA, row("1.3"), BOT, {})
        push.assert_not_called()
        refs.side_effect = None
        refs.return_value = (SHA, HEAD)
        find.return_value = None
        with self.assertRaisesRegex(ValueError, "unowned branch"):
            w.apply_candidate(api, SHA, row(), BOT, {})
        push.assert_not_called()

    @patch.object(w, "find_pr", return_value=None)
    def test_create_pr_and_authenticated_marker(self, find):
        api = Mock(repo="owner/repo")
        created = pr()
        created["head"]["sha"] = COMMIT
        api.get.side_effect = [created, {"id": 123}]
        result = w.finish_pr(api, None, SHA, row(), BOT, "auto-update/demo", COMMIT,
                             w.subject(PKG, "1.2"))
        self.assertIn("PR #7", result)
        path, data, method = api.get.call_args_list[0].args
        self.assertEqual((path, method), ("/repos/owner/repo/pulls", "POST"))
        self.assertEqual(data, dict(title=w.subject(PKG, "1.2"), body=w.BODY,
                                    head="auto-update/demo", base="main", draft=False))
        self.assertIn("**NO**", data["body"])
        self.assertNotIn("[ci", data["body"])
        self.assertTrue(api.get.call_args_list[1].args[1]["body"].startswith(
            w.marker_text(COMMIT, SHA, PKG, "1.2")))

    def test_real_git_commit_and_compare_and_swap(self):
        oldcwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                w.git("init", "--bare", "remote.git")
                w.git("init", "-b", "main", "work")
                os.chdir("work")
                w.git("config", "user.name", "test")
                w.git("config", "user.email", "test@example.invalid")
                Path(PATH).parent.mkdir(parents=True)
                Path(PATH).write_text(BASE)
                Path("other").write_text("unchanged")
                w.git("add", ".")
                w.git("commit", "-m", "initial")
                base = w.git("rev-parse", "HEAD").strip()
                w.git("remote", "add", "origin", "../remote.git")
                w.git("push", "origin", "main")
                self.assertEqual(w.refs(os.environ, "auto-update/demo"), (base, None))
                original, mode = w.blob(base, PATH)
                final = w.reconstruct(original, row())[0]
                head = w.new_commit(base, PATH, mode, final, w.subject(PKG, "1.2"), BOT)
                w.push(os.environ, "auto-update/demo", None, head)
                self.assertEqual(w.refs(os.environ, "auto-update/demo"), (base, head))
                newer = w.new_commit(base, PATH, mode, w.reconstruct(BASE, row("1.3"))[0],
                                     w.subject(PKG, "1.3"), BOT)
                with self.assertRaises(ValueError):
                    w.push(os.environ, "auto-update/demo", None, newer)
                self.assertEqual(w.refs(os.environ, "auto-update/demo"), (base, head))
                w.push(os.environ, "auto-update/demo", head, newer)
                with self.assertRaises(ValueError):
                    w.push(os.environ, "auto-update/demo", head, base)
                self.assertEqual(w.refs(os.environ, "auto-update/demo"), (base, newer))
                self.assertEqual(w.git("diff", "--name-only", base, newer).strip(), PATH)
                self.assertEqual(w.git("rev-list", "--parents", "-n", "1", newer).split(), [newer, base])
            finally:
                os.chdir(oldcwd)


if __name__ == "__main__":
    unittest.main()
