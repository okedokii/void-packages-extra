import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "update_readme", Path(__file__).resolve().parents[1] / "update-readme.py")
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def template(self, name, version="1.0", desc="Example application"):
        path = self.root / "srcpkgs" / name / "template"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'pkgname={name}\nversion={version}\n'
                        f'short_desc="{desc}"\nhomepage="https://example.org/{name}"\n')
        return path

    def test_empty(self):
        self.assertEqual(catalog.render(self.root), catalog.HEADER)

    def test_sorted_and_linked(self):
        self.template("beta")
        self.template("alpha", "2.0")
        result = catalog.render(self.root)
        self.assertLess(result.index("[alpha]"), result.index("[beta]"))
        self.assertIn("[alpha](srcpkgs/alpha/template) | Example application | 2.0 | "
                      "[Website](<https://example.org/alpha>) |", result)

    def test_updates_and_removals(self):
        self.template("alpha")
        beta = self.template("beta")
        self.template("alpha", "2.0")
        beta.unlink()
        result = catalog.render(self.root)
        self.assertIn(" | 2.0 | ", result)
        self.assertNotIn("[beta]", result)

    def test_subpackage_alias(self):
        self.template("alpha")
        (self.root / "srcpkgs/alpha-devel").symlink_to("alpha")
        self.assertNotIn("alpha-devel", catalog.render(self.root))

    def test_escapes_table_cells(self):
        self.template("alpha", desc="A | B < C")
        self.assertIn(r"A \| B &lt; C", catalog.render(self.root))

    def test_rejects_dynamic_metadata(self):
        path = self.template("alpha")
        path.write_text(path.read_text().replace("version=1.0", "version=$(false)"))
        with self.assertRaises(ValueError):
            catalog.render(self.root)
