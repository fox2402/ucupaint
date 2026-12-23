import json
import os
import sys
import tempfile
import unittest
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UE5_PY_DIR = os.path.join(REPO_ROOT, "UE5Importer", "Content", "Python")
if UE5_PY_DIR not in sys.path:
    sys.path.insert(0, UE5_PY_DIR)

import ucup_importer as uei


class TestUE5ImporterPlugin(unittest.TestCase):
    def _write_synthetic_ucup(
        self,
        path,
        normal_convention="OPENGL",
        blend_method="OPAQUE",
        use_backface_culling=False,
        include_baked=True,
        extra_members=None,
    ):
        manifest = {
            "format_version": "1.0.0",
            "kind": "material",
            "name": "Brushed Steel",
            "entry": "data.json",
            "has_baked_maps": include_baked,
        }
        baked_maps = []
        if include_baked:
            baked_maps = [
                {
                    "id": "baked_001_color",
                    "name": "Brushed Steel Color",
                    "files": ["baked/baked_001_color.png"],
                    "is_udim": False,
                    "colorspace": "sRGB",
                    "channels": {
                        "r": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 0, "invert": False, "default": 0.0},
                        "g": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 1, "invert": False, "default": 0.0},
                        "b": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 2, "invert": False, "default": 0.0},
                        "a": {"channel": "Alpha", "role": "ALPHA", "subchannel": 0, "invert": False, "default": 1.0},
                    },
                },
                {
                    "id": "baked_002_orm",
                    "name": "Brushed Steel ORM",
                    "files": ["baked/baked_002_orm.png"],
                    "is_udim": False,
                    "colorspace": "Non-Color",
                    "channels": {
                        "r": {"channel": "Ambient Occlusion", "role": "AO", "subchannel": 3, "invert": False, "default": 1.0},
                        "g": {"channel": "Roughness", "role": "ROUGHNESS", "subchannel": 0, "invert": False, "default": 0.5},
                        "b": {"channel": "Metallic", "role": "METALLIC", "subchannel": 0, "invert": False, "default": 0.0},
                        "a": {"channel": "", "role": "NONE", "subchannel": 0, "invert": False, "default": 1.0},
                    },
                },
                {
                    "id": "baked_003_normal",
                    "name": "Brushed Steel Normal",
                    "files": ["baked/baked_003_normal.png"],
                    "is_udim": False,
                    "colorspace": "Non-Color",
                    "normal_convention": normal_convention,
                    "channels": {
                        "r": {"channel": "Normal", "role": "NORMAL", "subchannel": 0, "invert": False, "default": 0.5},
                        "g": {"channel": "Normal", "role": "NORMAL", "subchannel": 1, "invert": normal_convention == "DIRECTX", "default": 0.5},
                        "b": {"channel": "Normal", "role": "NORMAL", "subchannel": 2, "invert": False, "default": 1.0},
                        "a": {"channel": "", "role": "NONE", "subchannel": 0, "invert": False, "default": 1.0},
                    },
                },
            ]
        data = {
            "channels": [],
            "assets": {},
            "layers": [],
            "material": {
                "name": "Brushed Steel",
                "settings": {
                    "blend_method": blend_method,
                    "use_backface_culling": use_backface_culling,
                },
                "shader": {
                    "type": "BSDF_PRINCIPLED",
                    "inputs": {"Specular IOR Level": 0.65},
                },
            },
        }
        if include_baked:
            data["baked_maps"] = baked_maps

        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("data.json", json.dumps(data))
            if include_baked:
                zf.writestr("baked/baked_001_color.png", b"\x89PNG\r\n\x1a\ncolor")
                zf.writestr("baked/baked_002_orm.png", b"\x89PNG\r\n\x1a\norm")
                zf.writestr("baked/baked_003_normal.png", b"\x89PNG\r\n\x1a\nnormal")
            if extra_members:
                for member_name, payload in extra_members.items():
                    zf.writestr(member_name, payload)

    def test_uplugin_descriptor_valid(self):
        uplugin_path = os.path.join(REPO_ROOT, "UE5Importer", "UcupaintImporter.uplugin")
        self.assertTrue(os.path.isfile(uplugin_path))
        with open(uplugin_path, "r", encoding="utf-8") as fh:
            desc = json.load(fh)
        self.assertEqual(desc["FileVersion"], 3)
        self.assertEqual(desc["FriendlyName"], "Ucupaint Importer")
        plugin_names = {p["Name"] for p in desc.get("Plugins", [])}
        self.assertIn("PythonScriptPlugin", plugin_names)

    def test_extract_plan_opengl_normal_and_blend_masked(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "steel.bmat")
            out = os.path.join(tmp, "out")
            self._write_synthetic_ucup(pkg, normal_convention="OPENGL", blend_method="CLIP", use_backface_culling=False)

            plan = uei.extract_ucup_for_ue(pkg, out)
            self.assertEqual(plan["material_asset_name"], "M_Brushed_Steel")
            self.assertEqual(plan["blend_mode"], "BLEND_MASKED")
            self.assertTrue(plan["two_sided"])
            self.assertTrue(plan["has_ao"])
            self.assertAlmostEqual(plan["scalar_defaults"]["MP_SPECULAR"], 0.65)

            tex_by_id = {t["id"]: t for t in plan["textures"]}
            self.assertTrue(tex_by_id["baked_001_color"]["srgb"])
            self.assertEqual(tex_by_id["baked_001_color"]["compression"], "TC_DEFAULT")
            self.assertFalse(tex_by_id["baked_002_orm"]["srgb"])
            self.assertEqual(tex_by_id["baked_002_orm"]["compression"], "TC_MASKS")
            self.assertFalse(tex_by_id["baked_003_normal"]["srgb"])
            self.assertEqual(tex_by_id["baked_003_normal"]["compression"], "TC_NORMALMAP")
            self.assertTrue(tex_by_id["baked_003_normal"]["flip_green_channel"])

            conns = {(c["role"], c["output_pin"], c["ue_pin"]) for c in plan["connections"]}
            self.assertIn(("BASE_COLOR", "RGB", "MP_BASE_COLOR"), conns)
            self.assertIn(("ALPHA", "A", "MP_OPACITY_MASK"), conns)
            self.assertIn(("AO", "R", "MP_AMBIENT_OCCLUSION"), conns)
            self.assertIn(("ROUGHNESS", "G", "MP_ROUGHNESS"), conns)
            self.assertIn(("METALLIC", "B", "MP_METALLIC"), conns)
            self.assertIn(("NORMAL", "RGB", "MP_NORMAL"), conns)

    def test_extract_plan_directx_normal_and_translucent(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "glass.bmat")
            out = os.path.join(tmp, "out")
            self._write_synthetic_ucup(pkg, normal_convention="DIRECTX", blend_method="BLEND", use_backface_culling=True)

            plan = uei.extract_ucup_for_ue(pkg, out)
            self.assertEqual(plan["blend_mode"], "BLEND_TRANSLUCENT")
            self.assertFalse(plan["two_sided"])

            tex_by_id = {t["id"]: t for t in plan["textures"]}
            self.assertFalse(tex_by_id["baked_003_normal"]["flip_green_channel"])
            alpha_conn = next(c for c in plan["connections"] if c["role"] == "ALPHA")
            self.assertEqual(alpha_conn["ue_pin"], "MP_OPACITY")

    def test_rejects_missing_baked_maps_and_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            no_baked = os.path.join(tmp, "no_baked.bmat")
            self._write_synthetic_ucup(no_baked, include_baked=False)
            with self.assertRaises(ValueError):
                uei.extract_ucup_for_ue(no_baked, os.path.join(tmp, "out1"))

            evil = os.path.join(tmp, "evil.bmat")
            self._write_synthetic_ucup(evil, extra_members={"baked/../../escape.txt": b"boom"})
            with self.assertRaises(ValueError):
                uei.extract_ucup_for_ue(evil, os.path.join(tmp, "out2"))


if __name__ == "__main__":
    unittest.main()
