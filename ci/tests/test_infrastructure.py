import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CI = Path(__file__).resolve().parents[1]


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

    def test_ci_change_selects_all(self):
        base = self.packages()
        self.write("ci/build-packages.sh", "updated")
        self.commit()
        self.assertEqual(self.select(base), ["alpha", "beta"])

    def test_non_build_paths_do_not_select_packages(self):
        base = self.packages()
        for path in (
            ".github/workflows/maintenance.yml",
            ".github/workflows/update-readme.yml",
            "ci/auto_update.py",
            "ci/auto_update_write.py",
            "ci/maintenance.py",
            "ci/update-readme.py",
            "ci/tests/test_maintenance.py",
            "ci/tests/test_auto_update_write.py",
            "ci/tests/test_update_readme.py",
            "ci/tests/fixtures/auto-update/alpha/template",
            ".github/workflows/publish-fixture.yml",
            "ci/publish-fixture.py",
            ".github/workflows/publish.yml",
            "ci/publish.py",
            "ci/tests/test_publish.py",
            "ci/select-packages.sh",
            "ci/tests/test_infrastructure.py",
        ):
            with self.subTest(path=path):
                self.write(path, "updated")
                self.commit()
                self.assertEqual(self.select(base), [])
                base = self.git("rev-parse", "HEAD")

    def test_maintenance_and_package_change(self):
        base = self.packages()
        self.write("ci/maintenance.py", "updated")
        self.write("srcpkgs/alpha/template", "pkgname=alpha\nversion=2")
        self.commit()
        self.assertEqual(self.select(base), ["alpha"])

    def test_publication_and_package_change(self):
        base = self.packages()
        self.write(".github/workflows/publish-fixture.yml", "updated")
        self.write("ci/publish-fixture.py", "updated")
        self.write("ci/select-packages.sh", "updated")
        self.write("srcpkgs/alpha/template", "pkgname=alpha\nversion=2")
        self.commit()
        self.assertEqual(self.select(base), ["alpha"])

    def test_publication_and_build_change_select_all(self):
        base = self.packages()
        self.write("ci/publish-fixture.py", "updated")
        self.write("ci/select-packages.sh", "updated")
        self.write("ci/build-packages.sh", "updated")
        self.commit()
        self.assertEqual(self.select(base), ["alpha", "beta"])

    def test_shared_or_unknown_ci_paths_select_all(self):
        base = self.packages()
        for path in (
            ".github/workflows/build.yml",
            ".github/workflows/new.yml",
            "ci/container.sh",
            "ci/prepare.sh",
            "ci/fetch-upstream.sh",
            "ci/plan-build.py",
            "ci/new-script.sh",
        ):
            with self.subTest(path=path):
                self.write(path, "updated")
                self.commit()
                self.assertEqual(self.select(base), ["alpha", "beta"])
                base = self.git("rev-parse", "HEAD")

    def test_maintenance_and_shared_change_select_all(self):
        base = self.packages()
        self.write("ci/maintenance.py", "updated")
        self.write("ci/container.sh", "updated")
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
    if os.getenv("SOURCE_ONLY") and pkg != "alpha": sys.exit(2)
    print(os.getenv("META", ""))
elif "sort-dependencies" in args:
    if os.getenv("SORT_FAIL"): sys.exit(2)
    if not os.getenv("SORT_OMIT"):
        print("\\n".join(args[args.index("sort-dependencies") + 1:]))
elif "pkg" in args:
    assert "-1" not in args, "standard dependency resolution must remain enabled"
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
                            "templates", *(["publication.tsv"] if self.env.get("PUBLICATION") else []),
                            check=False)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_success(self):
        self.ok(self.build())
        self.assertTrue((self.root / "called").exists())

    def test_noarch_and_subpackage(self):
        self.ok(self.build(META="subpackages: alpha-devel", SUBS="alpha-devel", SUFFIX="noarch"))

    def test_publication_manifest(self):
        self.ok(self.build(PUBLICATION="1", META="subpackages: alpha-devel",
                           SUBS="alpha-devel", SOURCE_ONLY="1"))
        result = (self.root / "publication.tsv").read_text().splitlines()
        self.assertEqual(result[0], "alpha\tbuilt\t-\t-")
        self.assertEqual(len(result), 3)
        self.assertIn("alpha-1.0_1.x86_64.xbps", result[1])
        self.assertIn("alpha-devel-1.0_1.x86_64.xbps", result[2])

    def test_restricted_publication_manifest(self):
        self.ok(self.build(PUBLICATION="1", META="restricted: yes"))
        self.assertEqual((self.root / "publication.tsv").read_text(),
                         "alpha\trestricted\t-\t-\n")
        self.assertTrue((self.root / "called").exists())

    def test_publication_excludes_restricted_source_and_its_subpackages(self):
        self.write("hostdir/binpkgs/dependency-1.0_1.x86_64.xbps", "dependency")
        self.ok(self.build(PUBLICATION="1",
                           META="subpackages: alpha-devel\nrestricted: yes",
                           SUBS="alpha-devel", SOURCE_ONLY="1"))
        result = (self.root / "publication.tsv").read_text().splitlines()
        self.assertEqual(result, ["alpha\trestricted\t-\t-"])

    def test_publication_excludes_dependencies(self):
        self.write("hostdir/binpkgs/dependency-1.0_1.x86_64.xbps", "dependency")
        self.ok(self.build(PUBLICATION="1", SOURCE_ONLY="1"))
        result = (self.root / "publication.tsv").read_text().splitlines()
        self.assertEqual(len(result), 2)
        self.assertIn("alpha-1.0_1.x86_64.xbps", result[1])
        self.assertNotIn("dependency", "\n".join(result))

    def test_publication_rejects_ambiguous_binary(self):
        self.write("hostdir/binpkgs/nonfree/alpha-1.0_1.x86_64.xbps", "duplicate")
        result = self.build(PUBLICATION="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Ambiguous publication package", result.stderr)


    def test_unsupported_publication_manifest(self):
        self.ok(self.build(PUBLICATION="1", META="archs: i686"))
        self.assertEqual((self.root / "publication.tsv").read_text(),
                         "alpha\tunsupported\t-\t-\n")
        self.assertFalse((self.root / "called").exists())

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



class CollectionTests(Workspace):
    def collect(self, templates):
        self.write("templates", templates)
        self.env["ARCH"] = "x86_64"
        return self.run_cmd("bash", str(CI / "collect.sh"),
                            str(self.root / "out"), str(self.root),
                            str(self.root / "templates"), check=False)

    def test_no_supported_packages(self):
        self.assertEqual(self.collect("").returncode, 0)
        self.assertEqual(list((self.root / "out").iterdir()), [])

    def test_missing_expected_packages(self):
        self.assertNotEqual(self.collect("alpha\n").returncode, 0)

    def test_collect_packages(self):
        self.write("hostdir/binpkgs/alpha-1.0_1.x86_64.xbps", "fixture")
        self.assertEqual(self.collect("alpha\n").returncode, 0)
        self.assertEqual(sorted(p.name for p in (self.root / "out").iterdir()),
                         ["SHA256SUMS", "alpha-1.0_1.x86_64.xbps"])


class UpstreamTests(Workspace):
    def setUp(self):
        super().setUp()
        self.init_repo()
        self.write("README.md", "first")
        self.first = self.commit()
        self.git("branch", "-m", "master")
        self.write("README.md", "second")
        self.latest = self.commit()
        # Redirect only the official upstream URL to a local fixture.
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=
                        f"url.file://{self.root}/.insteadOf",
                        GIT_CONFIG_VALUE_0="https://github.com/void-linux/void-packages.git")

    def test_fetch_master(self):
        result = self.run_cmd("bash", str(CI / "fetch-upstream.sh"))
        self.assertEqual(result.stdout.strip(), self.latest)
        self.run_cmd("tar", "-xzf", ".cache/void-packages.tar.gz")
        checkout = self.root / "void-packages"
        self.assertEqual(self.git("-C", str(checkout), "rev-parse", "HEAD"), self.latest)
        self.assertEqual((checkout / "README.md").read_text(), "second")
        self.assertEqual(self.git("-C", str(checkout), "status", "--porcelain"), "")
        self.assertEqual(self.git("-C", str(checkout), "rev-parse", "--is-shallow-repository"), "true")

    def test_missing_master(self):
        self.git("branch", "-m", "other")
        result = self.run_cmd("bash", str(CI / "fetch-upstream.sh"), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / ".cache/void-packages.tar.gz").exists())


if __name__ == "__main__":
    unittest.main()
