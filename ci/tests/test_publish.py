import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repository = "owner/overlay"
        self.commit = "a" * 40
        self.run = {
            "id": 123, "workflow_id": 45, "head_branch": "main",
            "head_sha": self.commit, "head_repository": {"full_name": self.repository},
            "repository": {"full_name": self.repository}, "event": "push",
            "status": "completed", "conclusion": "success", "run_attempt": 2,
        }
        self.filename = "alpha-1.0_1.x86_64.xbps"
        self.data = b"fixture"
        package = self.root / self.filename
        package.write_bytes(self.data)
        self.hash = publish.digest(package)
        self.manifest = {
            "schema": 1, "architecture": "x86_64", "repository": self.repository,
            "commit": self.commit, "event": "push", "run_id": 123, "attempt": 2,
            "upstream": "b" * 40,
            "sources": {"alpha": {"status": "built", "packages": {self.filename: self.hash}},
                        "beta": {"status": "restricted", "packages": {}}},
        }

    def jobs(self):
        names = ["Select packages", "Lint templates", "Verify build"]
        names.extend("Build packages (" + arch + ")" for arch in publish.ARCHES)
        return [{"name": name, "status": "completed", "conclusion": "success"}
                for name in names]

    def validate_run(self, run=None, jobs=None):
        return publish.validate_run(run or self.run, jobs or self.jobs(), {"id": 45},
                                    self.repository, self.commit, 123)

    def test_run_identity_and_full_matrix(self):
        self.assertEqual(self.validate_run(), 2)
        for key, value in (("event", "pull_request"), ("head_sha", "b" * 40),
                           ("head_branch", "feature"), ("conclusion", "failure"),
                           ("workflow_id", 99)):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.validate_run(run={**self.run, key: value})
        jobs = self.jobs()
        jobs[2]["name"] = "Verify selected build"
        with self.assertRaises(ValueError):
            self.validate_run(jobs=jobs)
        with self.assertRaises(ValueError):
            self.validate_run(jobs=self.jobs()[:-1])

    def test_publication_selected_packages_full_matrix(self):
        run = {**self.run, "event": "workflow_dispatch"}
        jobs = self.jobs()
        jobs[2]["name"] = "Verify selected build"

        def validate(run, jobs):
            return release.validate_publication_run(
                run, jobs, {"id": 45}, self.repository, self.commit, 123)

        self.assertEqual(validate(run, jobs), 2)
        self.assertEqual(jobs[2]["name"], "Verify selected build")
        with self.assertRaises(ValueError):
            validate(self.run, jobs)
        with self.assertRaises(ValueError):
            validate(run, jobs[:-1])
        with self.assertRaises(ValueError):
            validate(run, jobs[:-1] + [jobs[-2]])
        with self.assertRaises(ValueError):
            validate(run, jobs[:-1] + [{**jobs[-1], "conclusion": "failure"}])
        with self.assertRaises(ValueError):
            validate(run, jobs[:2] + [{**jobs[2], "conclusion": "failure"}] + jobs[3:])

    def test_sharded_full_matrix(self):
        names = {"Select packages", "Lint templates", "Verify build",
                 publish.COLLECT_JOB} | publish.full_job_names(9)
        jobs = [{"name": name, "status": "completed", "conclusion": "success"}
                for name in sorted(names)]
        self.assertEqual(self.validate_run(jobs=jobs), 2)
        self.assertEqual(publish.planned_source_count(jobs), 9)
        for missing in ("Build packages (x86_64, group 9)",
                        "Build packages (aarch64, group 2)", publish.COLLECT_JOB):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                self.validate_run(jobs=[j for j in jobs if j["name"] != missing])
        with self.assertRaises(ValueError):
            self.validate_run(jobs=jobs + [jobs[-1]])
        with self.assertRaises(ValueError):
            self.validate_run(jobs=[{**job, "conclusion": "cancelled"}
                                   if job["name"] == publish.COLLECT_JOB else job
                                   for job in jobs])
        with self.assertRaises(ValueError):
            publish.validate_source_count(self.manifest["sources"], 9)

    def test_paginated_listing(self):
        pages = [{"total_count": 101, "jobs": [{"id": i} for i in range(100)]},
                 {"total_count": 101, "jobs": [{"id": 100}]}]
        with patch.object(publish, "api", side_effect=pages) as api:
            self.assertEqual(len(publish.list_api("jobs", "jobs")), 101)
            api.assert_called_with("jobs?per_page=100&page=2")
        with patch.object(publish, "api", side_effect=[
                pages[0], {"total_count": 101, "jobs": [{"id": 0}]}]):
            with self.assertRaises(ValueError):
                publish.list_api("jobs", "jobs")

    def group_fixture(self):
        groups = self.root / "groups"
        groups.mkdir()
        overlay = self.root / "srcpkgs"
        for index, (source, record) in enumerate(self.manifest["sources"].items(), 1):
            directory = groups / f"packages-x86_64-group-{index}"
            directory.mkdir()
            template = overlay / source / "template"
            template.parent.mkdir(parents=True)
            template.touch()
            manifest = {**self.manifest, "sources": {source: record}}
            # Failed-job retries may reuse successful artifacts from attempt 1.
            manifest["attempt"] = 1 if index == 1 else 2
            (directory / "publication.json").write_text(json.dumps(manifest))
            if record["packages"]:
                (directory / self.filename).write_bytes(self.data)
            (directory / "dependency-1.0_1.x86_64.xbps").write_text(str(index))
        env = {"ARCH": "x86_64", "PACKAGES": '["alpha", "beta"]',
               "GITHUB_SHA": self.commit, "UPSTREAM_REVISION": "b" * 40,
               "GITHUB_REPOSITORY": self.repository, "GITHUB_EVENT_NAME": "push",
               "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2"}
        return groups, overlay, env

    def test_assemble_complete_groups(self):
        groups, overlay, env = self.group_fixture()
        output = self.root / "output"
        publish.assemble(groups, output, env, overlay)
        self.assertEqual(json.loads((output / "publication.json").read_text()),
                         self.manifest)
        self.assertEqual({p.name for p in output.iterdir()},
                         {"publication.json", self.filename, "SHA256SUMS"})
        self.assertEqual((output / self.filename).read_bytes(), self.data)

    def test_assemble_missing_group(self):
        groups, overlay, env = self.group_fixture()
        (groups / "packages-x86_64-group-2").rename(groups / "unknown")
        with self.assertRaises(ValueError):
            publish.assemble(groups, self.root / "output", env, overlay)

    def test_assemble_rejects_bad_group(self):
        groups, overlay, env = self.group_fixture()
        path = groups / "packages-x86_64-group-1" / "publication.json"
        original = json.loads(path.read_text())
        for field, value in (("upstream", "c" * 40), ("commit", "c" * 40),
                             ("run_id", 999), ("attempt", 3),
                             ("sources", {"beta": self.manifest["sources"]["beta"]})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                path.write_text(json.dumps({**original, field: value}))
                publish.assemble(groups, self.root / "output", env, overlay)
        path.write_text(json.dumps(original))
        (path.parent / self.filename).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            publish.assemble(groups, self.root / "output", env, overlay)

    def test_records_and_integrity(self):
        path = self.root / "publication.tsv"
        valid = f"alpha\tbuilt\t-\t-\nalpha\tpackage\t{self.filename}\t{self.hash}\nbeta\trestricted\t-\t-\n"
        path.write_text(valid)
        self.assertEqual(publish.manifest_records(path, ["alpha", "beta"]),
                         self.manifest["sources"])
        for bad in (valid.replace("x86_64", "aarch64"),
                    valid.replace("alpha\tbuilt", "alpha\trestricted"),
                    valid.replace("beta", "gamma"), valid + valid):
            path.write_text(bad)
            with self.assertRaises(ValueError):
                publish.manifest_records(path, ["alpha", "beta"])

    def test_overlay_source_and_subpackage_ownership(self):
        tree = self.root / "srcpkgs"
        for name in ("alpha", "beta"):
            (tree / name).mkdir(parents=True)
            (tree / name / "template").touch()
        (tree / "alpha-devel").symlink_to("alpha")
        publish.validate_overlay(self.manifest["sources"], tree)
        self.manifest["sources"]["alpha"]["packages"]["alpha-devel-1.0_1.noarch.xbps"] = self.hash
        publish.validate_overlay(self.manifest["sources"], tree)
        self.manifest["sources"]["alpha"]["packages"]["beta-1.0_1.noarch.xbps"] = self.hash
        with self.assertRaises(ValueError):
            publish.validate_overlay(self.manifest["sources"], tree)

    def extract(self, data=None, extra=None):
        archive = self.root / "artifact.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("publication.json", json.dumps(self.manifest))
            z.writestr(self.filename, self.data if data is None else data)
            z.writestr("dependency-1.0_1.x86_64.xbps", b"unapproved")
            if extra:
                z.writestr(extra, b"unsafe")
        return publish.extract_artifact(archive, self.root / "output",
                                        self.repository, self.commit, self.run, 2)

    def test_extract_only_allowed(self):
        self.assertEqual(self.extract(), self.manifest)
        self.assertEqual({p.name for p in (self.root / "output").iterdir()},
                         {"publication.json", self.filename})

    def test_wrong_attempt(self):
        self.manifest["attempt"] = 1
        with self.assertRaises(ValueError):
            self.extract()

    def test_bad_digest(self):
        with self.assertRaises(ValueError):
            self.extract(data=b"tampered")

    def test_unsafe_zip_member(self):
        with self.assertRaises(ValueError):
            self.extract(extra="../evil")



sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "publication"))
import release
from unittest.mock import patch
import os
import subprocess


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.old = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.old)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for src in ("alpha", "beta"):
            p = Path("srcpkgs") / src
            p.mkdir(parents=True)
            (p / "template").write_text("version=1\n")
        Path("srcpkgs/alpha-devel").symlink_to("alpha")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL).decode().strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def change(self, file, value):
        path = Path(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        return self.commit()

    def record(self, name, ver, checksum="a"):
        return {"status": "built",
                "packages": {f"{name}-{ver}_1.x86_64.xbps": checksum * 64}}

    def test_exact_build_inputs(self):
        head = self.change("publication/release.py", "test")
        release.equivalent(self.base, head)
        head = self.change("README.md", "catalog")
        release.equivalent(self.base, head)
        changed = self.change("srcpkgs/alpha/template", "version=2")
        with self.assertRaises(ValueError):
            release.equivalent(self.base, changed)
        with self.assertRaises(ValueError):
            release.equivalent(changed, head)
        changed = self.change("ci/publish.py", "manifest writer change")
        with self.assertRaises(ValueError):
            release.equivalent(head, changed)

    def test_required_coverage(self):
        self.assertEqual(release.required_sources(None, self.base), {"alpha", "beta"})
        head = self.change("README.md", "catalog")
        self.assertEqual(release.required_sources(self.base, head), set())
        head = self.change("srcpkgs/alpha/template", "changed")
        self.assertEqual(release.required_sources(self.base, head), {"alpha"})
        (Path("srcpkgs/alpha-devel")).unlink()
        alias_removed = self.commit()
        self.assertEqual(release.required_sources(head, alias_removed), {"alpha"})
        full = self.change("ci/build-packages.sh", "build change")
        self.assertEqual(release.required_sources(alias_removed, full), {"alpha", "beta"})

    def test_first_snapshot_requires_complete_coverage(self):
        incoming = {"sources": {"alpha": self.record("alpha", "1.0")}}
        with self.assertRaises(ValueError):
            release.plan(incoming, None, {"alpha", "beta"}, {"alpha", "beta"},
                         release.owner_lookup())

    def test_incremental_snapshot_requires_all_changed_sources(self):
        previous = {"sources": {"alpha": self.record("alpha", "1.0"),
                               "beta": self.record("beta", "1.0")},
                    "retained": {}}
        incoming = {"sources": {"alpha": self.record("alpha", "2.0")}}
        with self.assertRaisesRegex(ValueError, "Build lacks required source coverage"):
            release.plan(incoming, previous, {"alpha", "beta"}, {"alpha", "beta"},
                         release.owner_lookup())

    def test_incremental_retention_and_restriction(self):
        previous = {"sources": {"alpha": self.record("alpha", "1.0"),
                               "beta": self.record("beta", "1.0")},
                    "retained": {"alpha": self.record("alpha", "0.9")["packages"]}}
        new = {"sources": {"alpha": self.record("alpha", "2.0", "b")}}
        active, retained = release.plan(new, previous, {"alpha", "beta"}, {"alpha"},
                                        release.owner_lookup())
        self.assertEqual(active["beta"], previous["sources"]["beta"])
        self.assertEqual(retained, {"alpha": previous["sources"]["alpha"]["packages"]})
        new["sources"]["beta"] = {"status": "restricted", "packages": {}}
        active, retained = release.plan(new, previous, {"alpha", "beta"}, {"alpha", "beta"},
                                        release.owner_lookup())
        self.assertFalse(active["beta"]["packages"])
        self.assertNotIn("beta", retained)

    def test_removed_source_or_subpackage_not_retained(self):
        alpha = self.record("alpha", "1.0")
        alpha["packages"].update(self.record("alpha-devel", "1.0")["packages"])
        previous = {"sources": {"alpha": alpha, "beta": self.record("beta", "1.0")},
                    "retained": {}}
        Path("srcpkgs/alpha-devel").unlink()
        new = {"sources": {"alpha": self.record("alpha", "2.0")}}
        _, retained = release.plan(new, previous, {"alpha"}, {"alpha"},
                                    release.owner_lookup())
        self.assertEqual(retained, {"alpha": self.record("alpha", "1.0")["packages"]})

    def test_reject_same_filename_new_hash(self):
        previous = {"sources": {"alpha": self.record("alpha", "1.0")},
                    "retained": {}}
        new = {"sources": {"alpha": self.record("alpha", "1.0", "b")}}
        with self.assertRaisesRegex(ValueError, "Immutable filename"):
            release.plan(new, previous, {"alpha"}, {"alpha"}, release.owner_lookup())

    def test_retained_filename_reuse_must_match(self):
        previous = {"sources": {"alpha": self.record("alpha", "2.0")},
                    "retained": {"alpha": self.record("alpha", "1.0")["packages"]}}
        new = {"sources": {"alpha": self.record("alpha", "1.0", "b")}}
        with self.assertRaisesRegex(ValueError, "Immutable filename"):
            release.plan(new, previous, {"alpha"}, {"alpha"}, release.owner_lookup())

    def test_release_failure_does_not_promote_incomplete_draft(self):
        # Synthetic signed assets, no network/credentials.
        d = self.root / "staging"
        (d / "active").mkdir(parents=True)
        (d / "previous.json").write_text("12")
        file = d / "active" / release.PUBLIC_KEY
        file.write_text("fixture")
        metadata = {"commit": self.base, "repository": "owner/repo",
                    "assets": {file.name: release.digest(file)}, "build": {"run_id": 1}}
        (d / "active" / release.MANIFEST).write_text(json.dumps(metadata))
        (d / "active" / release.SIGNATURE).write_text("fixture")
        with patch.object(release, "verify_signature"), patch.object(release.gate, "assert_main"), \
             patch.object(release, "latest", return_value={"id": 12}), \
             patch.object(release, "gh_write", return_value={"id": 13, "draft": True,
                                                             "tag_name": "xbps-42-1"}) as write, \
             patch.object(release, "run", side_effect=ValueError("upload failure")), \
             patch.dict(os.environ, {"GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
                                     "PUBLIC_KEY_SHA256": release.digest(file)}):
            with self.assertRaisesRegex(ValueError, "upload failure"):
                release.release("owner/repo", self.base, d)
        self.assertEqual(write.call_count, 1)
        self.assertEqual(write.call_args.args[1], "POST")

    def test_publication_changes_skip_package_rebuild(self):
        for path in ("publication/release.py", "publication/README.md",
                     ".github/workflows/publish.yml", ".github/workflows/publish-fixture.yml",
                     "ci/publish-fixture.py", "ci/tests/test_publish.py", "AGENTS.md"):
            self.change(path, "publication change")
        selector = Path(__file__).resolve().parents[1] / "select-packages.sh"
        packages = subprocess.check_output(["bash", str(selector), self.base], text=True)
        self.assertEqual(packages, "")

    def test_promotion_failure_restores_previous_latest(self):
        d = self.root / "staging"
        (d / "active").mkdir(parents=True)
        (d / "previous.json").write_text("12")
        file = d / "active" / release.PUBLIC_KEY
        file.write_text("fixture")
        metadata = {"commit": self.base, "repository": "owner/repo",
                    "assets": {file.name: release.digest(file)}, "build": {"run_id": 1}}
        (d / "active" / release.MANIFEST).write_text(json.dumps(metadata))
        (d / "active" / release.SIGNATURE).write_text("fixture")
        draft = {"id": 13, "draft": True, "tag_name": "xbps-42-1"}
        published = {**draft, "draft": False}
        with patch.object(release, "verify_signature"), patch.object(release.gate, "assert_main"), \
             patch.object(release, "verify_uploaded"), patch.object(release, "run"), \
             patch.object(release, "latest", side_effect=[{"id": n} for n in
                                                         (12, 12, 12, 13, 13, 12)]), \
             patch.object(release, "gh_write", side_effect=[draft, published, published, {}]) as write, \
             patch.object(release, "public_check", side_effect=[None, ValueError("bad latest")]), \
             patch.dict(os.environ, {"GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
                                     "PUBLIC_KEY_SHA256": release.digest(file)}):
            with self.assertRaisesRegex(ValueError, "bad latest"):
                release.release("owner/repo", self.base, d)
        self.assertEqual(write.call_args.args,
                         ("repos/owner/repo/releases/12", "PATCH", "-f", "make_latest=true"))
