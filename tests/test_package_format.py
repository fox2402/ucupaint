import json
import os
import sys
import tempfile
import unittest
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import package_format as pf


class TestSemverAndCompatibility(unittest.TestCase):
    def test_parse_semver_valid(self):
        self.assertEqual(pf.parse_semver("1.0.0"), (1, 0, 0))
        self.assertEqual(pf.parse_semver("1.4.12"), (1, 4, 12))
        self.assertEqual(pf.parse_semver("2.0.0-alpha.1"), (2, 0, 0))

    def test_parse_semver_invalid(self):
        for bad in ("", "1.0", "v1.0.0", "abc", None):
            with self.assertRaises(ValueError):
                pf.parse_semver(bad)

    def test_format_compatibility(self):
        self.assertTrue(pf.is_format_compatible("1.0.0"))
        self.assertTrue(pf.is_format_compatible("1.9.3"))
        self.assertFalse(pf.is_format_compatible("2.0.0"))
        self.assertFalse(pf.is_format_compatible("0.9.0"))


class TestArchivePathSafety(unittest.TestCase):
    def test_valid_paths(self):
        self.assertEqual(pf.validate_archive_member_path("assets/tex_001.png"), "assets/tex_001.png")
        self.assertEqual(pf.validate_archive_member_path("assets\\sub\\tex.png"), "assets/sub/tex.png")
        self.assertEqual(pf.validate_archive_member_path("data.json"), "data.json")
        self.assertEqual(pf.validate_archive_member_path("./assets/a.png"), "assets/a.png")

    def test_rejects_traversal_and_absolute(self):
        bad_paths = [
            "",
            "/",
            "/etc/passwd",
            "\\windows\\system32\\cmd.exe",
            "../secret.txt",
            "assets/../../escape.png",
            "assets/../other.png",
            "C:/Windows/win.ini",
            "C:relative.txt",
            "assets/bad\x00name.png",
            ".",
        ]
        for path in bad_paths:
            with self.assertRaises(ValueError, msg=f"Should reject {path!r}"):
                pf.validate_archive_member_path(path)


class TestPackageZipRoundTrip(unittest.TestCase):
    def _sample_data(self):
        return {
            "channels": [
                {"name": "Color", "type": "RGB", "special_type": "NONE", "colorspace": "SRGB"},
                {"name": "Normal", "type": "VECTOR", "special_type": "NORMAL", "colorspace": "LINEAR"},
            ],
            "assets": {
                "tex_001": {
                    "kind": "image",
                    "role": "texture",
                    "files": ["assets/tex_001.bin"],
                    "is_udim": False,
                    "colorspace": "sRGB",
                    "alpha_mode": "STRAIGHT",
                    "is_float": False,
                    "size": [4, 4],
                }
            },
            "layers": [
                {
                    "name": "Paint Group",
                    "type": "GROUP",
                    "enable": True,
                    "children": [
                        {
                            "name": "Future Generator Layer",
                            "type": "GENERATOR",
                            "enable": True,
                            "source": {
                                "type": "GENERATOR",
                                "generator_id": "ucup.edge_wear",
                                "generator_version": "1.0.0",
                                "inputs": {"Wear": 0.45},
                            },
                            "masks": [],
                        }
                    ],
                }
            ],
        }

    def test_write_inspect_read_roundtrip(self):
        manifest = pf.build_manifest(
            kind=pf.PACKAGE_KIND_LAYER_GROUP,
            name="Test Pack",
            ucupaint_version="3.0.2",
            blender_version="4.2.0",
            author="Tester",
            tags=["metal", "wear"],
            preview="preview.png",
        )
        data = self._sample_data()
        binary_files = {"assets/tex_001.bin": b"\x89PNGfakebytes"}
        preview = b"preview-bytes"

        with tempfile.TemporaryDirectory() as tmp:
            pkg_path = os.path.join(tmp, "test.bmat")
            extract_dir = os.path.join(tmp, "extracted")
            self.assertEqual(pf.PACKAGE_EXTENSION, ".bmat")
            pf.write_package_zip(
                pkg_path,
                manifest=manifest,
                data=data,
                binary_files=binary_files,
                preview_bytes=preview,
            )

            inspected = pf.inspect_package_manifest(pkg_path)
            self.assertEqual(inspected["name"], "Test Pack")
            self.assertEqual(inspected["kind"], "layer_group")
            self.assertEqual(inspected["tags"], ["metal", "wear"])

            read_manifest, read_data, extracted = pf.read_package_zip(
                pkg_path, extract_assets_dir=extract_dir
            )
            self.assertEqual(read_manifest["format_version"], pf.FORMAT_VERSION)
            self.assertEqual(read_data, data)
            self.assertIn("assets/tex_001.bin", extracted)
            with open(extracted["assets/tex_001.bin"], "rb") as fh:
                self.assertEqual(fh.read(), b"\x89PNGfakebytes")
            # Preview is intentionally not extracted into assets dir.
            self.assertNotIn("preview.png", extracted)

    def test_read_rejects_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil_zip = os.path.join(tmp, "evil.bmat")
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "format_version": "1.0.0",
                            "kind": "layer_group",
                            "name": "Evil",
                        }
                    ),
                )
                zf.writestr(
                    "data.json",
                    json.dumps({"channels": [], "assets": {}, "layers": []}),
                )
                zf.writestr("assets/../../escape.txt", "boom")

            with self.assertRaises(ValueError):
                pf.read_package_zip(evil_zip, extract_assets_dir=os.path.join(tmp, "out"))

    def test_read_rejects_incompatible_major_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg_path = os.path.join(tmp, "future.bmat")
            with zipfile.ZipFile(pkg_path, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "format_version": "2.0.0",
                            "kind": "layer_group",
                            "name": "Future",
                        }
                    ),
                )
                zf.writestr(
                    "data.json",
                    json.dumps({"channels": [], "assets": {}, "layers": []}),
                )

            with self.assertRaises(ValueError):
                pf.inspect_package_manifest(pkg_path)

    def test_validate_layer_group_data_errors(self):
        with self.assertRaises(ValueError):
            pf.validate_layer_group_data({"channels": [], "assets": {}})
        with self.assertRaises(ValueError):
            pf.validate_layer_group_data(
                {"channels": [{"name": "Color"}], "assets": {}, "layers": []}
            )
        with self.assertRaises(ValueError):
            pf.validate_layer_group_data(
                {
                    "channels": [],
                    "assets": {"bad": {"files": ["../evil.png"]}},
                    "layers": [],
                }
            )


class TestLayerTreeConversion(unittest.TestCase):
    def test_build_and_flatten_nested_groups(self):
        flat = [
            (0, -1, {"name": "Top Group", "type": "GROUP"}),
            (1, 0, {"name": "Sub Group", "type": "GROUP"}),
            (2, 1, {"name": "Deep Child", "type": "COLOR"}),
            (3, 0, {"name": "Sibling Child", "type": "NOISE"}),
            (4, -1, {"name": "Root Layer", "type": "IMAGE"}),
        ]

        nested = pf.build_layer_tree(flat)
        self.assertEqual(len(nested), 2)
        self.assertEqual(nested[0]["name"], "Top Group")
        self.assertEqual(len(nested[0]["children"]), 2)
        self.assertEqual(nested[0]["children"][0]["name"], "Sub Group")
        self.assertEqual(nested[0]["children"][0]["children"][0]["name"], "Deep Child")
        self.assertEqual(nested[0]["children"][1]["name"], "Sibling Child")
        self.assertEqual(nested[1]["name"], "Root Layer")

        reflattened = pf.flatten_layer_tree(nested, base_parent_idx=-1)
        self.assertEqual(
            [(p, d["name"]) for p, d in reflattened],
            [
                (-1, "Top Group"),
                (0, "Sub Group"),
                (1, "Deep Child"),
                (0, "Sibling Child"),
                (-1, "Root Layer"),
            ],
        )
        for _parent, item in reflattened:
            self.assertNotIn("children", item)

    def test_orphan_parent_becomes_root(self):
        flat = [
            (5, 2, {"name": "Exported Group", "type": "GROUP"}),
            (6, 5, {"name": "Child", "type": "COLOR"}),
        ]
        nested = pf.build_layer_tree(flat)
        self.assertEqual(len(nested), 1)
        self.assertEqual(nested[0]["name"], "Exported Group")
        self.assertEqual(nested[0]["children"][0]["name"], "Child")


class TestChannelMatching(unittest.TestCase):
    def test_exact_case_insensitive_and_special_type(self):
        exported = [
            {"name": "Color", "type": "RGB", "special_type": "NONE"},
            {"name": "roughness", "type": "VALUE", "special_type": "NONE"},
            {"name": "Bump", "type": "VECTOR", "special_type": "NORMAL"},
            {"name": "Emission", "type": "RGB", "special_type": "NONE"},
        ]
        target = [
            {"name": "Color", "type": "RGB", "special_type": "NONE"},
            {"name": "Roughness", "type": "VALUE", "special_type": "NONE"},
            {"name": "Normal Map", "type": "VECTOR", "special_type": "NORMAL"},
        ]

        mapping, unmatched = pf.match_channels(exported, target)
        self.assertEqual(
            mapping,
            {
                "Color": "Color",
                "roughness": "Roughness",
                "Bump": "Normal Map",
            },
        )
        self.assertEqual([c["name"] for c in unmatched], ["Emission"])


class TestMaterialPackageFormat(unittest.TestCase):
    def _sample_material_data(self):
        return {
            "channels": [
                {"name": "Color", "type": "RGB", "special_type": "NONE", "colorspace": "SRGB"},
                {"name": "Metallic", "type": "VALUE", "special_type": "NONE", "colorspace": "LINEAR"},
                {"name": "Roughness", "type": "VALUE", "special_type": "NONE", "colorspace": "LINEAR"},
            ],
            "assets": {},
            "layers": [],
            "material": {
                "name": "Steel",
                "tree_name": "Ucupaint Steel",
                "settings": {"use_backface_culling": False},
                "yp": {"use_linear_blending": True},
                "shader": {
                    "type": "BSDF_PRINCIPLED",
                    "bl_idname": "ShaderNodeBsdfPrincipled",
                    "properties": {},
                    "inputs": {"IOR": 1.7, "Coat Weight": 0.6},
                    "connections": [
                        {"channel": "Color", "target": "SHADER_INPUT", "socket": "Base Color"},
                        {"channel": "Metallic", "target": "SHADER_INPUT", "socket": "Metallic"},
                        {"channel": "Roughness", "target": "SHADER_INPUT", "socket": "Roughness"},
                    ],
                },
                "bake_targets": [
                    {
                        "name": "Steel ORM",
                        "data_type": "IMAGE",
                        "slots": {
                            "r": {"channel_name": "Ambient Occlusion", "subchannel_index": "3"},
                            "g": {"channel_name": "Roughness", "subchannel_index": "0"},
                            "b": {"channel_name": "Metallic", "subchannel_index": "0"},
                            "a": {"channel_name": "", "default_value": 1.0},
                        },
                    }
                ],
                "bake_target_global_settings": {"uv_map": "UVMap"},
            },
        }

    def test_validate_material_data_valid_and_empty_layers(self):
        pf.validate_material_data(self._sample_material_data())
        pf.validate_material_data({"channels": [], "assets": {}, "layers": []})

    def test_validate_material_data_errors(self):
        bad_mat = self._sample_material_data()
        bad_mat["material"] = "not-a-dict"
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad_mat)

        bad_conn = self._sample_material_data()
        bad_conn["material"]["shader"]["connections"] = [{"channel": "Color"}]
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad_conn)

        bad_bt = self._sample_material_data()
        bad_bt["material"]["bake_targets"] = [{"name": "   "}]
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad_bt)

    def test_material_zip_and_read_package_preview(self):
        data = self._sample_material_data()
        png_bytes = b"\x89PNG\r\n\x1a\nfake-preview-data"

        with tempfile.TemporaryDirectory() as tmp:
            with_preview = os.path.join(tmp, "with_preview.bmat")
            manifest_with = pf.build_manifest(
                kind=pf.PACKAGE_KIND_MATERIAL,
                name="Steel",
                preview="preview.png",
            )
            pf.write_package_zip(with_preview, manifest_with, data, preview_bytes=png_bytes)
            m, read_data, extracted = pf.read_package_zip(with_preview)
            self.assertEqual(m["kind"], pf.PACKAGE_KIND_MATERIAL)
            self.assertEqual(read_data, data)
            self.assertEqual(extracted, {})
            self.assertEqual(pf.read_package_preview(with_preview), png_bytes)

            no_preview = os.path.join(tmp, "no_preview.bmat")
            manifest_no = pf.build_manifest(kind=pf.PACKAGE_KIND_MATERIAL, name="Steel")
            pf.write_package_zip(no_preview, manifest_no, data)
            self.assertIsNone(pf.read_package_preview(no_preview))

    def test_resolve_shader_socket_name_aliases(self):
        bl4_sockets = {"Base Color", "Emission Color", "Coat Weight", "Specular IOR Level", "Transmission Weight"}
        bl3_sockets = {"Base Color", "Emission", "Clearcoat", "Specular", "Transmission"}

        self.assertEqual(pf.resolve_shader_socket_name("Emission", bl4_sockets), "Emission Color")
        self.assertEqual(pf.resolve_shader_socket_name("Emission Color", bl3_sockets), "Emission")
        self.assertEqual(pf.resolve_shader_socket_name("Clearcoat", bl4_sockets), "Coat Weight")
        self.assertEqual(pf.resolve_shader_socket_name("Coat Weight", bl3_sockets), "Clearcoat")
        self.assertEqual(pf.resolve_shader_socket_name("Specular", bl4_sockets), "Specular IOR Level")
        self.assertEqual(pf.resolve_shader_socket_name("Transmission", bl4_sockets), "Transmission Weight")
        self.assertEqual(pf.resolve_shader_socket_name("Base Color", bl4_sockets), "Base Color")
        self.assertIsNone(pf.resolve_shader_socket_name("NonExistent Socket", bl4_sockets))

    def test_infer_pbr_channel_role(self):
        self.assertEqual(pf.infer_pbr_channel_role("Color", "NONE", "Base Color"), "BASE_COLOR")
        self.assertEqual(pf.infer_pbr_channel_role("Diffuse Map"), "OTHER")
        self.assertEqual(pf.infer_pbr_channel_role("Albedo"), "BASE_COLOR")
        self.assertEqual(pf.infer_pbr_channel_role("Ambient Occlusion"), "AO")
        self.assertEqual(pf.infer_pbr_channel_role("Custom Bump", "NORMAL"), "NORMAL")
        self.assertEqual(pf.infer_pbr_channel_role("Opacity", "ALPHA"), "ALPHA")
        self.assertEqual(pf.infer_pbr_channel_role("Height", "HEIGHT"), "HEIGHT")
        self.assertEqual(pf.infer_pbr_channel_role("VDisp", "VDISP"), "VDISP")
        self.assertEqual(pf.infer_pbr_channel_role("Glow", "NONE", "Emission Color"), "EMISSIVE")
        self.assertEqual(pf.infer_pbr_channel_role(""), "NONE")

    def test_validate_baked_maps_and_extract(self):
        data = self._sample_material_data()
        data["baked_maps"] = [
            {
                "id": "baked_001_color",
                "name": "Steel Color",
                "bake_target_name": "Steel Color",
                "files": ["baked/baked_001_color.png"],
                "is_udim": False,
                "colorspace": "sRGB",
                "channels": {
                    "r": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 0, "invert": False, "default": 0.0},
                    "g": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 1, "invert": False, "default": 0.0},
                    "b": {"channel": "Color", "role": "BASE_COLOR", "subchannel": 2, "invert": False, "default": 0.0},
                    "a": {"channel": "", "role": "NONE", "subchannel": 0, "invert": False, "default": 1.0},
                },
            }
        ]
        pf.validate_material_data(data)

        with tempfile.TemporaryDirectory() as tmp:
            pkg_with = os.path.join(tmp, "with_baked.bmat")
            manifest_with = pf.build_manifest(
                kind=pf.PACKAGE_KIND_MATERIAL,
                name="Steel",
                has_baked_maps=True,
            )
            pf.write_package_zip(
                pkg_with,
                manifest_with,
                data,
                binary_files={"baked/baked_001_color.png": b"\x89PNG\r\n\x1a\nbaked"},
            )
            self.assertTrue(pf.package_has_baked_maps(pkg_with))
            extract_dir = os.path.join(tmp, "ext")
            _m, _d, extracted = pf.read_package_zip(pkg_with, extract_assets_dir=extract_dir)
            self.assertIn("baked/baked_001_color.png", extracted)

            # Fallback inspection when manifest lacks has_baked_maps hint.
            pkg_fallback = os.path.join(tmp, "fallback.bmat")
            manifest_no_hint = pf.build_manifest(kind=pf.PACKAGE_KIND_MATERIAL, name="Steel")
            pf.write_package_zip(pkg_fallback, manifest_no_hint, data)
            self.assertTrue(pf.package_has_baked_maps(pkg_fallback))

            pkg_empty = os.path.join(tmp, "empty_baked.bmat")
            manifest_false = pf.build_manifest(kind=pf.PACKAGE_KIND_MATERIAL, name="Steel", has_baked_maps=False)
            pf.write_package_zip(pkg_empty, manifest_false, self._sample_material_data())
            self.assertFalse(pf.package_has_baked_maps(pkg_empty))

    def test_validate_baked_maps_errors(self):
        bad = self._sample_material_data()
        bad["baked_maps"] = "nope"
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad)

        bad_slot = self._sample_material_data()
        bad_slot["baked_maps"] = [
            {
                "id": "b1",
                "name": "Bad",
                "files": ["baked/b1.png"],
                "channels": {"z": {}},
            }
        ]
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad_slot)

        bad_path = self._sample_material_data()
        bad_path["baked_maps"] = [
            {
                "id": "b1",
                "name": "Bad",
                "files": ["../escape.png"],
                "channels": {"r": {"role": "METALLIC"}},
            }
        ]
        with self.assertRaises(ValueError):
            pf.validate_material_data(bad_path)


if __name__ == "__main__":
    unittest.main()
