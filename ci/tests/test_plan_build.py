import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "plan_build", Path(__file__).resolve().parents[1] / "plan-build.py")
plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan)

ARCHS = [config["arch"] for config in plan.CONFIGS]


class PlanTests(unittest.TestCase):
    def packages(self, base):
        return ["alpha", "beta"] if not base else ["alpha"]

    def pr(self, body="", branch="feature"):
        return plan.select("pull_request", {"pull_request": {
            "body": body, "base": {"sha": "base"}, "head": {"ref": branch},
        }}, "refs/pull/1/merge", self.packages)

    def manual(self, inputs=None, branch="feature"):
        return plan.select("workflow_dispatch", {"inputs": inputs},
                           f"refs/heads/{branch}", self.packages)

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
        self.assertEqual(result["matrix"]["config"][1], plan.CONFIGS[-1])

    def test_invalid_markers(self):
        for body in ("[ci arch=unknown]", "[ci arch=]", "[ci arch]",
                     "[ci arch=x86_64,]", "[ci arch=x86_64,x86_64]",
                     "[ci arch=all,x86_64]", "[ci arch=x86_64]\n[ci arch=i686]",
                     "text [ci arch=x86_64]", "[ci arch=x86_64"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.pr(body)

    def test_manual_defaults(self):
        result = self.manual()
        self.assertEqual(self.archs(result), ARCHS)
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
        }}, "refs/heads/main", self.packages)
        self.assertEqual(self.archs(result), ARCHS)
        self.assertEqual(result["packages"], ["alpha"])
        self.assertFalse(result["partial"])

    def test_reserved_branch(self):
        self.assertFalse(self.manual(branch=plan.RESERVED)["partial"])
        for inputs in ({"architectures": "x86_64"}, {"packages": "alpha"}):
            with self.assertRaises(ValueError):
                self.manual(inputs, branch=plan.RESERVED)
        with self.assertRaises(ValueError):
            self.pr("[ci arch=x86_64]", branch=plan.RESERVED)

    def test_empty_overlay(self):
        result = plan.select("workflow_dispatch", {}, "refs/heads/main",
                             lambda base: [])
        self.assertEqual(result["packages"], [])
        self.assertFalse(result["has_packages"])
        self.assertFalse(result["partial"])


if __name__ == "__main__":
    unittest.main()
