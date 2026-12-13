import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CI = Path(__file__).resolve().parents[1]
PIN = "ci/void-packages-revision"


class Workspace(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()

    def run_cmd(self, *args, check=True, **kwargs):
        return subprocess.run(
            args, cwd=self.root, env=self.env, text=True,
            capture_output=True, check=check, **kwargs
        )

    def git(self, *args):
        return self.run_cmd("git", *args).stdout.strip()

    def write(self, name, content, executable=False):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        if executable:
            file.chmod(0o755)
        return file

    def init_repo(self):
        self.git("init", "-b", "main")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "test@example.invalid")

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "test fixture")
        return self.git("rev-parse", "HEAD")


class SelectionTests(Workspace):
    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("README.md", "empty overlay")
        self.base = self.commit()

    def select(self, base=""):
        return self.run_cmd("bash", str(CI / "select-packages.sh"), base).stdout.splitlines()

    def test_empty(self):
        self.assertEqual(self.select(), [])
        self.assertEqual(self.select(self.base), [])

    def packages(self):
        for name in ("alpha", "beta"):
            self.write(f"srcpkgs/{name}/template", f"pkgname={name}\n")
        return self.commit()

    def test_new_and_manual(self):
        self.packages()
        self.assertEqual(self.select(self.base), ["alpha", "beta"])
        self.assertEqual(self.select(), ["alpha", "beta"])

    def test_support_file_and_alias(self):
        base = self.packages()
        self.write("srcpkgs/alpha/files/input", "new")
        (self.root / "srcpkgs/beta-devel").symlink_to("beta")
        self.commit()
        self.assertEqual(self.select(base), ["alpha", "beta"])

    def test_patch_only(self):
        base = self.packages()
        self.write("srcpkgs/alpha/patches/fix.patch", "new")
        self.commit()
        self.assertEqual(self.select(base), ["alpha"])

    def test_pin_change_selects_all(self):
        base = self.packages()
        self.write(PIN, "b" * 40 + "\n")
        self.commit()
        self.assertEqual(self.select(base), ["alpha", "beta"])

    def test_docs_only(self):
        base = self.packages()
        self.write("README.md", "updated")
        self.commit()
        self.assertEqual(self.select(base), [])


class BuildTests(Workspace):
    def setUp(self):
        super().setUp()
        self.write("templates", "alpha\n")
        self.write("xbps-src", """#!/usr/bin/env python3
import os, pathlib, sys
args = sys.argv[1:]
if "show" in args:
    if os.getenv("SHOW_FAIL"): sys.exit(2)
    pkg = args[-1]
    print(f"pkgname: {pkg}\\nversion: 1.0\\nrevision: 1")
    print(os.getenv("META", ""))
elif "sort-dependencies" in args:
    if os.getenv("SORT_FAIL"): sys.exit(2)
    if not os.getenv("SORT_OMIT"):
        print("\\n".join(args[args.index("sort-dependencies") + 1:]))
elif "pkg" in args:
    pathlib.Path("called").touch()
    if os.getenv("BUILD_FAIL"): sys.exit(int(os.environ["BUILD_FAIL"]))
    if not os.getenv("MISSING"):
        suffix = os.getenv("SUFFIX", "x86_64")
        for pkg in args[-1:] + os.getenv("SUBS", "").split():
            path = pathlib.Path(f"hostdir/binpkgs/{pkg}-{os.getenv('VERSION', '1.0')}_1.{suffix}.xbps")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
else:
    sys.exit(9)
""", executable=True)

    def build(self, host="x86_64", arch="x86_64", **env):
        self.env.update(env)
        return self.run_cmd("bash", str(CI / "build-packages.sh"),
                            host, arch, "1" if host == arch else "0",
                            "templates", check=False)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_success(self):
        self.ok(self.build())
        self.assertTrue((self.root / "called").exists())

    def test_noarch_and_subpackage(self):
        self.ok(self.build(META="subpackages: alpha-devel", SUBS="alpha-devel", SUFFIX="noarch"))

    def test_unsupported(self):
        self.ok(self.build(arch="aarch64", META="archs: x86_64"))
        self.assertFalse((self.root / "called").exists())

    def test_negative_pattern(self):
        self.ok(self.build(META="archs: ~x86_64*"))
        self.assertFalse((self.root / "called").exists())

    def test_positive_pattern(self):
        self.ok(self.build(META="archs: x86_64*"))
        self.assertTrue((self.root / "called").exists())

    def test_nocross(self):
        self.ok(self.build(arch="aarch64", META="nocross: unavailable"))
        self.assertFalse((self.root / "called").exists())

    def test_broken(self):
        self.ok(self.build(META="broken: unavailable"))
        self.assertFalse((self.root / "called").exists())

    def test_unexpected_error_codes(self):
        for code in ("1", "2", "42"):
            with self.subTest(code=code):
                self.assertNotEqual(self.build(BUILD_FAIL=code).returncode, 0)

    def test_missing_package(self):
        self.assertNotEqual(self.build(MISSING="1").returncode, 0)

    def test_missing_subpackage(self):
        self.assertNotEqual(self.build(META="subpackages: alpha-devel").returncode, 0)

    def test_wrong_version(self):
        self.assertNotEqual(self.build(VERSION="0.9").returncode, 0)

    def test_sort_failure(self):
        self.assertNotEqual(self.build(SORT_FAIL="1").returncode, 0)

    def test_sort_omission(self):
        self.assertNotEqual(self.build(SORT_OMIT="1").returncode, 0)

    def test_metadata_failure(self):
        self.assertNotEqual(self.build(SHOW_FAIL="1").returncode, 0)


class MergeTests(Workspace):
    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write(PIN, "a" * 40 + "\n")
        self.base = self.commit()
        self.git("init", "--bare", "remote.git")
        # Keep the mock remote and tool outside the committed tree.
        self.git("remote", "add", "origin", str(self.root / "remote.git"))
        self.git("push", "origin", "main")
        self.git("switch", "-c", "automation/update-upstream")
        self.write(PIN, "b" * 40 + "\n")
        self.git("add", PIN)
        self.git("commit", "-m", "pin update")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("push", "origin", "automation/update-upstream")
        self.git("switch", "main")
        self.write("bin/gh", """#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
sha = os.environ["VERIFIED_SHA"]
repo = os.environ["GITHUB_REPOSITORY"]
if args[0] == "api":
    if any("/jobs?" in arg for arg in args):
        print(json.dumps([{"jobs": [{"name": "Verify build",
            "conclusion": os.getenv("VERIFY", "success")}]}]))
    else:
        print(json.dumps({"conclusion": os.getenv("CONCLUSION", "success"),
          "event": "workflow_dispatch", "path": ".github/workflows/build.yml",
          "head_repository": {"full_name": repo},
          "head_branch": "automation/update-upstream", "head_sha": sha}))
elif args[:2] == ["pr", "list"]:
    print(json.dumps({"number": 7, "headRefOid": os.getenv("PR_SHA", sha)}))
elif args[:2] == ["pr", "merge"]:
    assert args[args.index("--match-head-commit") + 1] == sha
    pathlib.Path("merged").touch()
else:
    sys.exit(9)
""", executable=True)
        self.env.update(GITHUB_REPOSITORY="test/repo", VERIFIED_SHA=self.sha,
                        VERIFIED_RUN_ID="123",
                        PATH=str(self.root / "bin") + os.pathsep + self.env["PATH"])

    def merge(self, **env):
        self.env.update(env)
        result = self.run_cmd("bash", str(CI / "merge-upstream.sh"), check=False)
        return result

    def test_merge_verified_pin(self):
        result = self.merge()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "merged").exists())

    def test_failed_build(self):
        self.assertNotEqual(self.merge(CONCLUSION="failure").returncode, 0)
        self.assertFalse((self.root / "merged").exists())

    def test_skipped_verify(self):
        self.assertNotEqual(self.merge(VERIFY="skipped").returncode, 0)
        self.assertFalse((self.root / "merged").exists())

    def test_changed_pr(self):
        self.merge(PR_SHA="c" * 40)
        self.assertFalse((self.root / "merged").exists())

    def test_main_advanced(self):
        self.write("README.md", "main changed")
        self.git("add", "README.md")
        self.git("commit", "-m", "main changed")
        self.git("push", "origin", "main")
        self.merge()
        self.assertFalse((self.root / "merged").exists())

    def test_other_file_changed(self):
        self.git("switch", "automation/update-upstream")
        self.write("README.md", "not a pin")
        self.git("add", "README.md")
        self.git("commit", "--amend", "--no-edit")
        self.git("push", "--force", "origin", "automation/update-upstream")
        self.env["VERIFIED_SHA"] = self.git("rev-parse", "HEAD")
        self.git("switch", "main")
        self.assertNotEqual(self.merge().returncode, 0)
        self.assertFalse((self.root / "merged").exists())


if __name__ == "__main__":
    unittest.main()
