import importlib.util
from pathlib import Path
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

spec = importlib.util.spec_from_file_location(
    "plan_build", Path(__file__).resolve().parents[1] / "plan-build.py")
plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan)

ARCHS = [config["arch"] for config in plan.CONFIGS]


class PlanTests(unittest.TestCase):
    def packages(self, base):
        return ["alpha", "beta"] if not base else ["alpha"]

    def pr(self, body=""):
        return plan.select("pull_request", {"pull_request": {
            "body": body, "base": {"sha": "base"},
        }}, self.packages)

    def manual(self, inputs=None):
        return plan.select("workflow_dispatch", {"inputs": inputs},
                           self.packages)

    def archs(self, result):
        return [config["arch"] for config in result["matrix"]["config"]]

    def test_default_pr(self):
        result = self.pr()
        self.assertEqual(self.archs(result), ARCHS)
        self.assertEqual(result["packages"], ["alpha"])
        self.assertFalse(result["partial"])

    def test_single_arch(self):
        result = self.pr("Description\r\n\r\n[ci arch=x86_64]\r\n")
        self.assertEqual(self.archs(result), ["x86_64"])
        self.assertTrue(result["partial"])

    def test_multiple_archs(self):
        result = self.pr("[ci arch=aarch64-musl, x86_64]")
        self.assertEqual(self.archs(result), ["x86_64", "aarch64-musl"])
        self.assertEqual(result["matrix"]["config"][1],
                         {**plan.CONFIGS[-1], "group": 1, "packages": ["alpha"]})

    def test_invalid_markers(self):
        for body in ("[ci arch=unknown]", "[ci arch=]", "[ci arch]",
                     "[ci arch=x86_64,]", "[ci arch=x86_64,x86_64]",
                     "[ci arch=all,x86_64]", "[ci arch=x86_64]\n[ci arch=i686]",
                     "text [ci arch=x86_64]", "[ci arch=x86_64"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.pr(body)

    def test_manual_defaults(self):
        result = self.manual()
        self.assertEqual(self.archs(result), ["x86_64"] + ARCHS)
        self.assertEqual(result["packages"], ["alpha", "beta"])
        self.assertFalse(result["partial"])

    def test_manual_selection(self):
        result = self.manual({"packages": "beta", "architectures": "i686"})
        self.assertEqual(result["packages"], ["beta"])
        self.assertEqual(self.archs(result), ["i686"])
        self.assertTrue(result["partial"])

    def test_manual_multiple_packages(self):
        result = self.manual({"packages": "beta, alpha", "architectures": "all"})
        self.assertEqual(result["packages"], ["alpha", "beta"])
        self.assertTrue(result["partial"])

    def test_invalid_inputs(self):
        for inputs in ({"packages": "../alpha"}, {"packages": ""},
                       {"packages": "alpha,alpha"}, {"architectures": "bad"},
                       {"architectures": ""}):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                self.manual(inputs)

    def test_push_is_full(self):
        result = plan.select("push", {"before": "base", "inputs": {
            "architectures": "i686", "packages": "beta",
        }}, self.packages)
        self.assertEqual(self.archs(result), ARCHS)
        self.assertEqual(result["packages"], ["alpha"])
        self.assertFalse(result["partial"])

    def test_group_coverage(self):
        from build_matrix import ARCHES, full_job_names, job_name
        self.assertEqual(list(ARCHES), ARCHS)
        packages = [f"pkg{i:02}" for i in range(13)]
        result = plan.select("workflow_dispatch", {}, lambda base: packages)
        self.assertTrue(result["has_x86_64"])
        self.assertFalse(result["partial"])
        self.assertEqual({job_name(c["arch"], c["group"])
                          for c in result["matrix"]["config"]},
                         full_job_names(len(packages)))
        for arch in ARCHS:
            groups = [config for config in result["matrix"]["config"]
                      if config["arch"] == arch]
            self.assertEqual([config["group"] for config in groups],
                             list(range(1, len(groups) + 1)))
            self.assertEqual([pkg for config in groups for pkg in config["packages"]],
                             packages)
            self.assertTrue(all(1 <= len(config["packages"]) <=
                                (1 if arch == "x86_64" else 4) for config in groups))
            self.assertTrue(all(config["test"] == next(c["test"] for c in plan.CONFIGS
                                                       if c["arch"] == arch)
                                for config in groups))

    def test_no_x86_64_collection_for_other_arch(self):
        self.assertFalse(self.manual({"architectures": "aarch64"})["has_x86_64"])

    def test_matrix_limit(self):
        with self.assertRaisesRegex(ValueError, "matrix limit"):
            plan.select("workflow_dispatch", {},
                        lambda base: [f"pkg{i}" for i in range(200)])

    def test_empty_overlay(self):
        result = plan.select("workflow_dispatch", {}, lambda base: [])
        self.assertEqual(result["packages"], [])
        self.assertFalse(result["has_packages"])
        self.assertFalse(result["has_x86_64"])
        self.assertEqual(result["matrix"], {"config": []})
        self.assertFalse(result["partial"])


if __name__ == "__main__":
    unittest.main()
