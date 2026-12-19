"""Offline maintenance contract tests. No network, Void bootstrap or build."""
import datetime as dt
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import maintenance as m


REQ = dict(pr=29, repo="owner/repo", sha="a" * 40, package="demo",
           arch="x86_64", op="checksum", previous="")
URL = "https://example.org/demo-1.0.tar.gz"
DIGEST = "b" * 64
RESULT = dict(request=REQ, version="1.0", observed_version="1.0",
              urls=[URL], files=[dict(url=URL, filename="demo-1.0.tar.gz",
                                      sha256=DIGEST)],
              status="verified", diagnostics="verified")


class MaintenanceTests(unittest.TestCase):
    def test_command_is_exact(self):
        self.assertIsNone(m.command("please /checksum"))
        self.assertIsNone(m.command("/checksum-now"))
        self.assertEqual(m.command("text\n/checksum demo aarch64-musl\ntext"),
                         ("checksum", "demo", "aarch64-musl"))
        self.assertEqual(m.command("/update-check"), ("update-check", "", ""))
        for raw in ("/checksum\n/update-check", "/checksum x y z"):
            with self.assertRaises(ValueError):
                m.command(raw)

    def test_options_and_request(self):
        self.assertEqual(m.validate_request(REQ), REQ)
        for field, value in (("pr", 0), ("sha", "main"), ("repo", "bad"),
                             ("package", "$(whoami)"), ("package", "../x"),
                             ("arch", "x86_64;ls"), ("op", "build"), ("previous", "1.0")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                m.validate_request({**REQ, field: value})

    def test_authorization(self):
        api = Mock(repo="owner/repo")
        api.get.return_value = {"user": {"id": 42, "login": "member"}, "permission": "write"}
        m.authorized(api, "member", 42)
        for permission in ("read", "none", "triage"):
            api.get.return_value["permission"] = permission
            with self.assertRaises(ValueError):
                m.authorized(api, "member", 42)
        api.get.return_value["permission"] = "admin"
        with self.assertRaises(ValueError):
            m.authorized(api, "member", 43)
        with self.assertRaises(ValueError):
            m.authorized(api, "github-actions[bot]", m.BOT_ID)

    def test_pr_identity_requires_open_main_target(self):
        api = Mock(repo="owner/repo")
        data = {"number": 29, "state": "open", "base": {"ref": "main",
                "repo": {"full_name": api.repo}}, "head": {"sha": REQ["sha"],
                "repo": {"full_name": REQ["repo"]}}}
        self.assertEqual(m.pr_identity(api, 29, data), (REQ["repo"], REQ["sha"]))
        for bad in ({**data, "state": "closed"}, {**data, "number": 28},
                    {**data, "head": {**data["head"], "sha": "main"}}):
            with self.assertRaises(ValueError):
                m.pr_identity(api, 29, bad)

    def test_changed_packages_deduplicates_subpackages(self):
        api = Mock(repo="owner/repo")
        api.pages.return_value = [
            {"filename": "srcpkgs/demo/template"},
            {"filename": "srcpkgs/demo-devel"},
            {"filename": "ci/ignored.sh"},
        ]
        api.get.side_effect = [
            {"tree": {"sha": "b" * 40}},
            {"encoding": "base64", "size": 4, "content": "ZGVtbw=="},
        ]
        with patch.object(m, "tree", side_effect=[
            {"srcpkgs": {"type": "tree", "sha": "c" * 40}},
            {"demo": {"type": "tree", "sha": "d" * 40, "mode": "040000"},
             "demo-devel": {"type": "blob", "sha": "e" * 40, "mode": "120000"}},
            {"template": {"mode": "100644"}},
            {"template": {"mode": "100644"}},
        ]):
            self.assertEqual(m.changed_packages(api, 29, {"changed_files": 3},
                                                REQ["repo"], REQ["sha"]), {"demo"})

    def test_resolver_rejects_stale_sha_and_invalid_package(self):
        api = Mock(repo="owner/repo")
        data = {"number": 29, "state": "open", "base": {"ref": "main",
                "repo": {"full_name": api.repo}, "sha": "b" * 40},
                "head": {"sha": REQ["sha"], "repo": {"full_name": REQ["repo"]}}}
        api.pr.return_value = data
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "member",
               "GITHUB_TRIGGERING_ACTOR": "member"}
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp) / "event.json"
            env["GITHUB_EVENT_PATH"] = str(event)
            for inputs in ({"sha": "c" * 40}, {"package": "other"}, {"package": ""}):
                event.write_text(json.dumps({"sender": {"login": "member", "id": 42},
                    "inputs": {"operation": "checksum", "pr": "29", **inputs}}))
                with patch.dict(os.environ, env), patch.object(m, "API", return_value=api), \
                     patch.object(m, "authorized"), patch.object(m, "output") as output, \
                     patch.object(m, "changed_packages", return_value={"demo", "another"}):
                    m.resolve()
                    self.assertIn("notice", output.call_args.kwargs)
                    self.assertNotIn("request", output.call_args.kwargs)

    def test_duplicate_json_fields_rejected(self):
        with self.assertRaises(ValueError):
            json.loads('{"sha":"one","sha":"two"}', object_pairs_hook=m.unique_object)

    def test_metadata_and_urls(self):
        text = f"pkgname:\t\tdemo\nversion:\t1.0\ndistfiles:\t{URL}\nchecksum:\t{DIGEST}\n"
        self.assertEqual(m.metadata(text, "demo"), ("1.0", [URL], [DIGEST]))
        self.assertEqual(m.file_identity(URL + ">demo.tar.gz"), "demo.tar.gz")
        for bad in ("file:///etc/passwd", "https://x/a>../x", "https://u:p@x/a",
                    "https://x/a\n", "https://x/a>bad/path", "https://x/a.part",
                    "https://x/a#fragment"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                m.file_identity(bad)
        with self.assertRaises(ValueError):
            m.metadata(text + f"distfiles: {URL}\n", "demo")

    def test_result_schema_rejects_tampering(self):
        self.assertEqual(m.validate_result(RESULT, REQ), RESULT)
        for changed in (
            {"request": {**REQ, "sha": "c" * 40}},
            {"request": {**REQ, "pr": 30}},
            {"request": {**REQ, "package": "other"}},
            {"files": []},
            {"files": [{**RESULT["files"][0], "sha256": "bad"}]},
            {"files": [{**RESULT["files"][0], "filename": "../bad"}]},
            {"urls": [URL, URL]},
            {"version": "1.0\n/command"},
            {"diagnostics": "x" * 12001},
            {"extra": "unexpected"},
        ):
            with self.subTest(changed=list(changed)), self.assertRaises(ValueError):
                m.validate_result({**RESULT, **changed}, REQ)

    def test_error_result_never_claims_verified(self):
        error = {**RESULT, "files": [], "status": "error", "diagnostics": "download failed"}
        self.assertEqual(m.validate_result(error, REQ)["status"], "error")

    def test_checksum_file_set_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            downloaded = directory / "demo-1.0.tar.gz"
            downloaded.write_bytes(b"source")
            with patch.object(m, "command_output", return_value=(0, DIGEST)):
                self.assertEqual(m.checksum_files(directory, [URL], [DIGEST]), RESULT["files"])
                partial = directory / "demo-1.0.tar.gz.part"
                partial.touch()
                with self.assertRaises(ValueError):
                    m.checksum_files(directory, [URL], [DIGEST])
                partial.unlink()
                with self.assertRaises(ValueError):
                    m.checksum_files(directory, [URL], ["c" * 64])
                downloaded.unlink()
                with self.assertRaises(ValueError):
                    m.checksum_files(directory, [URL], [DIGEST])
                downloaded.symlink_to("/etc/passwd")
                with self.assertRaises(ValueError):
                    m.checksum_files(directory, [URL], [DIGEST])

    def test_checksum_resolves_requested_arch_but_fetches_native_without_chroot(self):
        for arch in ("x86_64", "i686", "x86_64-musl", "aarch64-musl"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                req = {**REQ, "arch": arch}
                cwd = os.getcwd()
                try:
                    os.chdir(tmp)
                    Path("etc").mkdir()
                    template = Path("srcpkgs/demo/template")
                    template.parent.mkdir(parents=True)
                    template.write_text("checksum=" + DIGEST + "\n")
                    shown = f"pkgname: demo\nversion: 1.0\ndistfiles: {URL}\nchecksum: {DIGEST}"
                    with patch.object(m, "command_output", side_effect=[
                        (0, shown),
                        (0, f"fetching distfile 'demo-1.0.tar.gz' from '{URL}'"),
                        (0, shown), (0, ""), (0, ""),
                    ]) as call, patch.object(m, "checksum_files", return_value=RESULT["files"]):
                        out = m.compute(req)
                    commands = [x.args[0] for x in call.call_args_list]
                    self.assertEqual(commands[0], ["./xbps-src", *m.arch_args(arch), "show", "demo"])
                    self.assertEqual(commands[1][:3], ["xgensum", "-i", "-H"])
                    self.assertEqual(commands[2], ["./xbps-src", "show", "demo"])
                    self.assertEqual(commands[-2][-3:], ["-I", "clean", "demo"])
                    self.assertEqual(commands[-1][-3:], ["-I", "fetch", "demo"])
                    self.assertEqual(commands[1][-2], commands[-1][2])
                    self.assertNotIn("binary-bootstrap", " ".join(map(str, commands)))
                    self.assertIn("bootstrap=yes\n", template.read_text())
                    self.assertEqual(out["status"], "verified")
                finally:
                    os.chdir(cwd)

    def test_fetch_probe_quotes_resolved_urls_and_has_no_custom_hooks(self):
        url = "https://example.org/$(false)?x='quoted'>demo.tar.gz"
        data = m.fetch_probe("demo", "1.0", [url], [])
        proc = subprocess.run(["bash", "-c", data + '\nprintf "%s\\n" "$distfiles" "$checksum" "$bootstrap"'],
                              check=True, capture_output=True, text=True)
        self.assertEqual(proc.stdout.splitlines(), [url, "0" * 64, "yes"])
        self.assertNotIn("hostmakedepends=", data)
        with self.assertRaises(ValueError):
            m.check_fetch_hooks("do_fetch() { :; }", "")
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                helper = Path("common/build-helper/demo.sh")
                helper.parent.mkdir(parents=True)
                helper.write_text("pre_fetch() { :; }\n")
                with self.assertRaises(ValueError):
                    m.check_fetch_hooks("", "build_helper: demo")
            finally:
                os.chdir(cwd)

    def test_update_check_diagnostic_requires_evidence(self):
        req = {**REQ, "op": "update-check"}
        result = {**RESULT, "request": req, "files": [], "status": "observed",
                  "diagnostics": "found version 1.0\nignored 2.0rc1 due to *rc*"}
        self.assertEqual(m.validate_result(result, req), result)
        with self.assertRaises(ValueError):
            m.validate_result({**result, "diagnostics": ""}, req)
        disabled = {**result, "status": "disabled",
                    "diagnostics": "update-check DISABLED for demo: nonstandard tags"}
        self.assertEqual(m.validate_result(disabled, req), disabled)

    def test_update_check_only_show_and_update_check(self):
        req = {**REQ, "op": "update-check", "previous": "0.9"}
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                template = Path("srcpkgs/demo/template")
                template.parent.mkdir(parents=True)
                template.write_text("pkgname=demo\nversion=1.0\n")
                with patch.object(m, "command_output", side_effect=[
                    (0, "pkgname: demo\nversion: 1.0\n"),
                    (0, "pkgname: demo\nversion: 0.9\n"),
                    (0, "found version 1.0\n"),
                ]) as call:
                    result = m.compute(req)
                    self.assertEqual(result["observed_version"], "0.9")
                    self.assertEqual(result["status"], "observed")
                    self.assertEqual([x.args[0][-2] for x in call.call_args_list],
                                     ["show", "show", "update-check"])
            finally:
                os.chdir(cwd)

    def test_dedup_only_bot_and_exact_key(self):
        api = Mock()
        marker = m.marker(REQ, True)
        api.comments.return_value = [
            {"user": {"id": 123, "login": "member"}, "body": marker},
            {"user": {"id": m.BOT_ID, "login": "github-actions[bot]"},
             "body": m.marker({**REQ, "sha": "c" * 40}, True)},
            {"user": {"id": m.BOT_ID, "login": "github-actions[bot]"}, "body": marker,
             "updated_at": dt.datetime.now(dt.timezone.utc).isoformat()},
        ]
        self.assertTrue(m.existing(api, REQ)[1])
        self.assertFalse(m.existing(api, {**REQ, "arch": "i686"})[1])

    def test_diagnostics_cannot_markup_or_mention(self):
        rendered = m.safe_pre('</pre><script>bad</script>\n@user\n::set-output:: evil')
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("@user", rendered)
        self.assertEqual(rendered.count("</pre>"), 1)

    def test_failed_command_and_output_limit(self):
        with self.assertRaises(ValueError):
            m.command_output([sys.executable, "-c", "raise SystemExit(2)"])
        with self.assertRaises(ValueError):
            m.command_output([sys.executable, "-c", "print('x'*70000)"])
        with self.assertRaises(ValueError):
            m.command_output([sys.executable, "-c", "import time; time.sleep(2)"], timeout=.05)

    def test_container_cli_drains_setup_before_result(self):
        # Reproduce the actual SIGPIPE regression: setup exceeds both the saved
        # log limit and the OS pipe buffer before the result is produced.
        with tempfile.TemporaryDirectory() as tmp:
            child = (
                "import os, signal; signal.signal(signal.SIGPIPE, signal.SIG_DFL); "
                "os.write(2, b'x' * 1048576); os.write(2, b'setup complete'); "
                "os.write(1, b'{\"status\":\"verified\"}')"
            )
            proc = subprocess.run(
                [sys.executable, str(Path(m.__file__).resolve()), "run-container",
                 sys.executable, "-c", child], cwd=tmp, capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")
            directory = Path(tmp) / "result"
            self.assertEqual(json.loads((directory / "result.json").read_bytes()),
                             {"status": "verified"})
            log = (directory / "setup.log").read_bytes()
            self.assertEqual(len(log), m.SETUP_LOG_LIMIT)
            self.assertTrue(log.endswith(b"setup complete"))

    def test_container_drains_interleaved_output_and_rejects_overflow(self):
        child = """import os, signal
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
for i in range(128):
    os.write(1, b"x" * 8192)
    os.write(2, b"y" * 8192)
os.write(2, b"end")
"""
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaisesRegex(ValueError, "oversized"):
                m.run_container([sys.executable, "-c", child], directory, timeout=10)
            self.assertEqual((directory / "result.json").stat().st_size, m.LIMIT + 1)
            log = (directory / "setup.log").read_bytes()
            self.assertEqual(len(log), m.SETUP_LOG_LIMIT)
            self.assertTrue(log.endswith(b"end"))

    def test_container_propagates_exit_and_requires_nonempty_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            child = "import os; os.write(2, b'failure detail'); raise SystemExit(23)"
            with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                status = m.run_container([sys.executable, "-c", child], directory)
            self.assertEqual(status, 23)
            self.assertIn("exit 23", stderr.getvalue())
            self.assertEqual((directory / "setup.log").read_bytes(), b"failure detail")
            self.assertEqual((directory / "result.json").read_bytes(), b"")
            with self.assertRaisesRegex(ValueError, "missing"):
                m.run_container([sys.executable, "-c", "pass"], directory)
            # Exact size boundary is allowed, but not one byte more.
            m.run_container([sys.executable, "-c", f"print('x'*{m.LIMIT},end='')"],
                            directory)
            self.assertEqual((directory / "result.json").stat().st_size, m.LIMIT)

    def test_container_timeout_preserves_bounded_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaisesRegex(ValueError, "timed out"):
                m.run_container([sys.executable, "-c", "import time; time.sleep(5)"],
                                directory, timeout=.1)
            self.assertTrue((directory / "setup.log").is_file())
            self.assertEqual((directory / "result.json").read_bytes(), b"")

    def test_http_diagnostics_exclude_secrets_and_response_body(self):
        with patch.dict(os.environ, {"GH_TOKEN": "secret-token",
                                     "GITHUB_REPOSITORY": "owner/repo"}):
            api = m.API()
        for code in (302, 403, 404, 422):
            with self.subTest(code=code):
                error = HTTPError("https://example.com/secret", code, "secret-reason",
                                  {"X-GitHub-Request-Id": "1234:ABCD"},
                                  io.BytesIO(b"secret-response"))
                with patch.object(api.opener, "open", side_effect=error):
                    with self.assertRaises(m.APIError) as raised:
                        api.get("/repos/owner/repo/issues/29/comments?secret-query",
                                {"body": "secret-body"}, "POST")
                message = str(raised.exception)
                self.assertIn(f"HTTP {code}", message)
                self.assertIn("POST /repos/owner/repo/issues/29/comments", message)
                self.assertIn("1234:ABCD", message)
                self.assertNotIn("secret", message)

    def test_publisher_reports_real_outcome_to_exact_pr(self):
        data = {"number": REQ["pr"], "state": "open",
                "base": {"ref": "main", "repo": {"full_name": REQ["repo"]}},
                "head": {"sha": REQ["sha"], "repo": {"full_name": REQ["repo"]}}}
        env = {"TARGET_PR": str(REQ["pr"]), "TARGET_SHA": REQ["sha"],
               "GITHUB_RUN_ID": "123", "REQUEST": json.dumps(REQ), "NOTICE": ""}
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                path = Path("result/result.json")
                path.parent.mkdir()
                for compute_result, payload, expected_ok in (
                    ("success", RESULT, True),
                    ("failure", RESULT, False),
                    ("success", {**RESULT, "files": []}, False),
                ):
                    with self.subTest(compute_result=compute_result, ok=expected_ok):
                        path.write_text(json.dumps(payload))
                        api = Mock(repo=REQ["repo"])
                        api.pr.return_value = data
                        api.comments.return_value = []
                        with patch.dict(os.environ, {**env, "COMPUTE_RESULT": compute_result}), \
                             patch.object(m, "API", return_value=api):
                            if expected_ok:
                                m.publish()
                            else:
                                with self.assertRaisesRegex(ValueError, "did not produce"):
                                    m.publish()
                        api.get.assert_called_once()
                        route, body, method = api.get.call_args.args
                        self.assertEqual((route, method),
                                         ("/repos/owner/repo/issues/29/comments", "POST"))
                        self.assertTrue(body["body"].startswith(m.marker(REQ, expected_ok)))
                        self.assertIn(REQ["sha"], body["body"])
                        self.assertEqual(DIGEST in body["body"], expected_ok)
                # If the head moves immediately before publication, don't write.
                path.write_text(json.dumps(RESULT))
                api = Mock(repo=REQ["repo"])
                api.pr.side_effect = [data, {**data, "head": {**data["head"], "sha": "c" * 40}}]
                api.comments.return_value = []
                with patch.dict(os.environ, {**env, "COMPUTE_RESULT": "success"}), \
                     patch.object(m, "API", return_value=api):
                    m.publish()
                api.get.assert_not_called()
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
