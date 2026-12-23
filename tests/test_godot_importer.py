import configparser
import os
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "GodotImporter", "addons", "ucupaint_importer")


class TestGodotImporterPlugin(unittest.TestCase):
    def test_plugin_cfg_valid(self):
        cfg_path = os.path.join(ADDON_DIR, "plugin.cfg")
        self.assertTrue(os.path.isfile(cfg_path))
        parser = configparser.ConfigParser()
        parser.read(cfg_path, encoding="utf-8")
        self.assertTrue(parser.has_section("plugin"))
        self.assertEqual(parser.get("plugin", "name").strip('"'), "Ucupaint Importer")
        self.assertEqual(parser.get("plugin", "script").strip('"'), "plugin.gd")
        self.assertTrue(parser.get("plugin", "version").strip('"'))
        self.assertTrue(parser.get("plugin", "description").strip('"'))

    def test_plugin_gd_structure(self):
        plugin_gd = os.path.join(ADDON_DIR, "plugin.gd")
        self.assertTrue(os.path.isfile(plugin_gd))
        with open(plugin_gd, "r", encoding="utf-8") as fh:
            src = fh.read()
        for token in (
            "@tool",
            "extends EditorPlugin",
            "func _enter_tree()",
            "func _exit_tree()",
            "add_tool_menu_item(",
            "remove_tool_menu_item(",
            "UcupaintImporter.import_ucup_material",
            "*.bmat",
        ):
            self.assertIn(token, src)

    def test_ucup_importer_gd_structure(self):
        importer_gd = os.path.join(ADDON_DIR, "ucup_importer.gd")
        self.assertTrue(os.path.isfile(importer_gd))
        with open(importer_gd, "r", encoding="utf-8") as fh:
            src = fh.read()
        for token in (
            "@tool",
            "class_name UcupaintImporter",
            "ZIPReader",
            "validate_archive_member_path",
            "sanitize_name",
            "parse_major_version",
            "StandardMaterial3D",
            "baked_maps",
            "normal_convention",
            "DIRECTX",
            "TEXTURE_CHANNEL_RED",
            "TEXTURE_CHANNEL_GREEN",
            "TEXTURE_CHANNEL_BLUE",
            "TEXTURE_CHANNEL_ALPHA",
            "TRANSPARENCY_ALPHA_SCISSOR",
            "TRANSPARENCY_ALPHA_HASH",
            "TRANSPARENCY_ALPHA",
            "ResourceSaver.save",
            "EditorInterface.get_resource_filesystem()",
            "_composite_alpha_into_image",
        ):
            self.assertIn(token, src)

    def test_readme_exists(self):
        readme_path = os.path.join(REPO_ROOT, "GodotImporter", "README.md")
        self.assertTrue(os.path.isfile(readme_path))


if __name__ == "__main__":
    unittest.main()
