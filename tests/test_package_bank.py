import os
import sys
import tempfile
import types
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# Import package_bank under a minimal package stub so relative imports work outside Blender.
import package_format
if "_ucup_test_pkg" not in sys.modules:
    _pkg = types.ModuleType("_ucup_test_pkg")
    _pkg.__path__ = [REPO_ROOT]
    sys.modules["_ucup_test_pkg"] = _pkg
    sys.modules["_ucup_test_pkg.package_format"] = package_format

from _ucup_test_pkg import package_bank as pb


def _write_pkg(path, kind="material", name="Test Asset", author="Artist", tags=None, preview=None, has_baked=None):
    data = {"channels": [], "assets": {}, "layers": []}
    manifest = package_format.build_manifest(
        kind=kind,
        name=name,
        author=author,
        tags=tags or [],
        preview="preview.png" if preview is not None else None,
        has_baked_maps=has_baked,
    )
    package_format.write_package_zip(path, manifest, data, preview_bytes=preview)
    return path


class TestPackageBankCore(unittest.TestCase):
    def setUp(self):
        pb.invalidate_bank_cache()

    def test_sanitize_bank_relpath(self):
        self.assertEqual(pb.sanitize_bank_relpath(""), "")
        self.assertEqual(pb.sanitize_bank_relpath("   "), "")
        self.assertEqual(pb.sanitize_bank_relpath("Metals/Painted"), "Metals/Painted")
        self.assertEqual(pb.sanitize_bank_relpath("Metals\\Brushed\\"), "Metals/Brushed")

        for bad in ("../escape", "Metals/../Other", "/abs/path", "C:/Windows", ".thumbnails", "a/.hidden", "bad\x00name"):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                pb.sanitize_bank_relpath(bad)

    def test_is_path_inside_bank(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = os.path.join(tmp, "bank")
            sibling = os.path.join(tmp, "bank_other")
            os.makedirs(bank)
            os.makedirs(sibling)
            inside = os.path.join(bank, "Metals", "a.bmat")
            outside = os.path.join(sibling, "a.bmat")
            self.assertTrue(pb.is_path_inside_bank(os.path.join(bank, "root.bmat"), bank))
            self.assertTrue(pb.is_path_inside_bank(inside, bank))
            self.assertFalse(pb.is_path_inside_bank(outside, bank))

    def test_create_and_list_folders_ignores_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".thumbnails"))
            os.makedirs(os.path.join(tmp, ".git"))
            self.assertEqual(pb.create_bank_folder(tmp, "Metals/Painted"), "Metals/Painted")
            self.assertEqual(pb.create_bank_folder(tmp, "Wood"), "Wood")
            self.assertEqual(pb.list_bank_folders(tmp), ["Metals", "Metals/Painted", "Wood"])

    def test_save_package_to_bank_dedup_and_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = os.path.join(tmp, "bank")
            src = _write_pkg(os.path.join(tmp, "steel.bmat"), name="Steel")

            first = pb.save_package_to_bank(src, bank, subfolder="Metals")
            self.assertTrue(os.path.isfile(first))
            self.assertEqual(os.path.basename(first), "steel.bmat")

            second = pb.save_package_to_bank(src, bank, subfolder="Metals", overwrite=False)
            self.assertNotEqual(first, second)
            self.assertEqual(os.path.basename(second), "steel_1.bmat")

            overwritten = pb.save_package_to_bank(src, bank, subfolder="Metals", overwrite=True)
            self.assertEqual(overwritten, first)

            bad_file = os.path.join(tmp, "bad.bmat")
            with open(bad_file, "wb") as fh:
                fh.write(b"not a zip")
            with self.assertRaises(Exception):
                pb.save_package_to_bank(bad_file, bank)

    def test_scan_cache_preview_and_corrupt_resilience(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = os.path.join(tmp, "bank")
            cache = os.path.join(bank, pb.THUMBNAIL_CACHE_DIRNAME)
            os.makedirs(os.path.join(bank, "Metals"))
            png = b"\x89PNG\r\n\x1a\npreview-data"
            _write_pkg(
                os.path.join(bank, "Metals", "steel.bmat"),
                kind="material",
                name="Brushed Steel",
                author="Kenan",
                tags=["metal", "brushed"],
                preview=png,
                has_baked=True,
            )
            _write_pkg(
                os.path.join(bank, "dirt.bmat"),
                kind="layer_group",
                name="Edge Dirt",
                tags=["wear"],
            )
            # Corrupt archive should be skipped without crashing scan.
            with open(os.path.join(bank, "corrupt.bmat"), "wb") as fh:
                fh.write(b"broken")

            entries = pb.scan_bank_entries(bank, cache_dir=cache)
            self.assertEqual(len(entries), 2)

            steel = next(e for e in entries if e["name"] == "Brushed Steel")
            self.assertEqual(steel["folder"], "Metals")
            self.assertEqual(steel["kind"], "material")
            self.assertTrue(steel["has_baked_maps"])
            self.assertIsNotNone(steel["preview_path"])
            self.assertTrue(os.path.isfile(steel["preview_path"]))
            with open(steel["preview_path"], "rb") as fh:
                self.assertEqual(fh.read(), png)

            # Second scan should reuse cached preview path.
            entries_again = pb.scan_bank_entries(bank, cache_dir=cache)
            steel_again = next(e for e in entries_again if e["name"] == "Brushed Steel")
            self.assertEqual(steel_again["preview_path"], steel["preview_path"])

    def test_filter_bank_entries(self):
        entries = [
            {"name": "Steel", "kind": "material", "folder": "Metals", "author": "A", "tags": ["shiny"]},
            {"name": "Painted Steel", "kind": "material", "folder": "Metals/Painted", "author": "B", "tags": ["coat"]},
            {"name": "Root Dirt", "kind": "layer_group", "folder": "", "author": "C", "tags": ["wear"]},
        ]
        self.assertEqual(len(pb.filter_bank_entries(entries, kind_filter="material")), 2)
        self.assertEqual(len(pb.filter_bank_entries(entries, kind_filter="layer_group")), 1)
        self.assertEqual(
            [e["name"] for e in pb.filter_bank_entries(entries, folder_filter="Metals", recursive=True)],
            ["Steel", "Painted Steel"],
        )
        self.assertEqual(
            [e["name"] for e in pb.filter_bank_entries(entries, folder_filter="Metals", recursive=False)],
            ["Steel"],
        )
        self.assertEqual(
            [e["name"] for e in pb.filter_bank_entries(entries, folder_filter=pb.FOLDER_ROOT, recursive=False)],
            ["Root Dirt"],
        )
        self.assertEqual(
            [e["name"] for e in pb.filter_bank_entries(entries, search_query="coat")],
            ["Painted Steel"],
        )
        self.assertEqual(
            [e["name"] for e in pb.filter_bank_entries(entries, search_query="wear")],
            ["Root Dirt"],
        )

    def test_delete_bank_entry_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = os.path.join(tmp, "bank")
            outside = _write_pkg(os.path.join(tmp, "outside.bmat"), name="Outside")
            os.makedirs(bank)
            inside = pb.save_package_to_bank(outside, bank, subfolder="Temp")

            with self.assertRaises(ValueError):
                pb.delete_bank_entry(outside, bank)
            self.assertTrue(os.path.isfile(outside))

            pb.delete_bank_entry(inside, bank)
            self.assertFalse(os.path.isfile(inside))

    def test_catalog_paths_uuids_and_preserve_custom_lines(self):
        self.assertEqual(pb.catalog_path_for_entry("material", "Metals/Painted"), "Materials/Metals/Painted")
        self.assertEqual(pb.catalog_path_for_entry("layer_group", ""), "Layers")
        self.assertEqual(pb.catalog_path_for_entry("generator", "Wear"), "Generators/Wear")

        u1 = pb.catalog_uuid_for_path("Materials/Metals")
        u2 = pb.catalog_uuid_for_path("Materials/Metals")
        u3 = pb.catalog_uuid_for_path("Materials/Wood")
        self.assertEqual(u1, u2)
        self.assertNotEqual(u1, u3)

        with tempfile.TemporaryDirectory() as tmp:
            cats_path = os.path.join(tmp, pb.ASSET_BROWSER_CATALOG_FILENAME)
            custom_line = "11111111-1111-1111-1111-111111111111:Custom/MyCat:MyCat"
            with open(cats_path, "w", encoding="utf-8") as fh:
                fh.write("VERSION 1\n" + custom_line + "\n")

            entries = [
                {"kind": "material", "folder": "Metals/Painted"},
                {"kind": "layer_group", "folder": "Dirt"},
            ]
            cat_map = pb.write_blender_asset_catalogs(tmp, entries)
            self.assertIn("Materials", cat_map)
            self.assertIn("Materials/Metals", cat_map)
            self.assertIn("Materials/Metals/Painted", cat_map)
            self.assertIn("Layers", cat_map)
            self.assertIn("Layers/Dirt", cat_map)

            with open(cats_path, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("VERSION 1", content)
            self.assertIn(custom_line, content)
            self.assertIn(f"{cat_map['Materials/Metals/Painted']}:Materials/Metals/Painted:Painted", content)

    def test_unique_proxy_name_and_index_roundtrip(self):
        used = set()
        n1 = pb.build_unique_proxy_asset_name({"name": "Steel", "folder": "Metals"}, used)
        n2 = pb.build_unique_proxy_asset_name({"name": "Steel", "folder": "Painted"}, used)
        n3 = pb.build_unique_proxy_asset_name({"name": "Steel", "folder": "Painted"}, used)
        self.assertEqual(n1, "Steel")
        self.assertEqual(n2, "Steel (Painted)")
        self.assertNotEqual(n2, n3)

        long_name = pb.build_unique_proxy_asset_name({"name": "X" * 80, "folder": ""}, set())
        self.assertLessEqual(len(long_name), 63)

        with tempfile.TemporaryDirectory() as tmp:
            sample = {
                "Steel": {
                    "relpath": "Metals/steel.bmat",
                    "kind": "material",
                    "name": "Steel",
                    "has_baked_maps": True,
                }
            }
            pb.write_asset_browser_index(tmp, sample)
            self.assertEqual(pb.read_asset_browser_index(tmp), sample)


if __name__ == "__main__":
    unittest.main()
