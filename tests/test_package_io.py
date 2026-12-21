import importlib
import os
import sys
import tempfile
import unittest

try:
    import bpy
    HAS_BPY = True
except ImportError:
    bpy = None
    HAS_BPY = False

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _get_ucupaint_pkg():
    """Return the loaded Ucupaint package name (works for add-on and extension installs)."""
    target_init = os.path.realpath(os.path.join(REPO_ROOT, "__init__.py"))
    for mod_name, mod in list(sys.modules.items()):
        mod_file = getattr(mod, "__file__", None)
        if mod_file and os.path.realpath(mod_file) == target_init:
            return mod_name
    return importlib.import_module("ucupaint").__name__


def _import_submodule(name):
    return importlib.import_module(f"{_get_ucupaint_pkg()}.{name}")


def _get_active_yp():
    nodes = bpy.context.object.active_material.node_tree.nodes
    for node in nodes:
        if node.type == "GROUP" and node.node_tree.yp.is_ypaint_node:
            return node.node_tree.yp
    return None


@unittest.skipUnless(HAS_BPY, "Requires Blender bpy")
class TestPackageIORoundTrip(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.y_quick_ypaint_node_setup(type="BSDF_PRINCIPLED")
        self.yp = _get_active_yp()
        self.assertIsNotNone(self.yp)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        try:
            bpy.ops.wm.y_remove_yp_node()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_solid_color_layer_and_modifiers_order(self):
        modifier_common = _import_submodule("modifier_common")
        package_io = _import_submodule("package_io")
        get_mod_tree = _import_submodule("common").get_mod_tree

        bpy.ops.wm.y_new_layer(name="Solid Mod Test", type="COLOR", uv_map="UVMap")
        layer = self.yp.layers[0]
        m_inv = modifier_common.add_new_modifier(layer, "INVERT")
        m_hs = modifier_common.add_new_modifier(layer, "HUE_SATURATION")
        m_hs.huesat_hue_val = 0.25
        m_ramp = modifier_common.add_new_modifier(layer, "COLOR_RAMP")
        mod_tree = get_mod_tree(layer)
        ramp_node = mod_tree.nodes.get(m_ramp.color_ramp)
        elem = ramp_node.color_ramp.elements.new(0.5)
        elem.color = (1.0, 0.2, 0.1, 1.0)
        m_curve = modifier_common.add_new_modifier(layer, "RGB_CURVE")
        curve_node = mod_tree.nodes.get(m_curve.rgb_curve)
        curve_node.mapping.curves[0].points.new(0.5, 0.75)
        curve_node.mapping.update()

        expected_order = [m.type for m in layer.modifiers]
        pkg_path = os.path.join(self.tmp_dir, "solid_mods.ucup")
        package_io.export_layers_to_package(self.yp, pkg_path, layer_name=layer.name)

        imported, warnings = package_io.import_layers_from_package(bpy.context, self.yp, pkg_path)
        self.assertEqual(len(imported), 1)
        self.assertEqual(warnings, [])
        imp_layer = imported[0]
        self.assertEqual([m.type for m in imp_layer.modifiers], expected_order)

        imp_tree = get_mod_tree(imp_layer)
        imp_ramp = imp_tree.nodes.get(imp_layer.modifiers[1].color_ramp)
        self.assertEqual(len(imp_ramp.color_ramp.elements), 3)
        imp_curve = imp_tree.nodes.get(imp_layer.modifiers[0].rgb_curve)
        self.assertEqual(len(imp_curve.mapping.curves[0].points), 3)

    def test_image_procedural_mask_and_transition(self):
        mask_common = _import_submodule("mask_common")
        package_io = _import_submodule("package_io")

        bpy.ops.wm.y_new_layer(name="Img Layer", type="IMAGE", uv_map="UVMap")
        layer = self.yp.layers[0]
        # Enable height/normal transition if available.
        for idx, rc in enumerate(self.yp.channels):
            if rc.special_type == "HEIGHT":
                layer.channels[idx].enable = True
                layer.channels[idx].show_transition_bump = True
                layer.channels[idx].enable_transition_bump = True

        mask = mask_common.add_new_mask(layer, "Noise Mask", "NOISE", "Object", "UVMap")
        pkg_path = os.path.join(self.tmp_dir, "img_mask.ucup")
        package_io.export_layers_to_package(self.yp, pkg_path, layer_name=layer.name)

        imported, _warnings = package_io.import_layers_from_package(bpy.context, self.yp, pkg_path)
        self.assertEqual(len(imported), 1)
        imp_layer = imported[0]
        self.assertEqual(imp_layer.type, "IMAGE")
        self.assertEqual(len(imp_layer.masks), 1)
        self.assertEqual(imp_layer.masks[0].type, "NOISE")

    def test_nested_group_hierarchy(self):
        package_io = _import_submodule("package_io")

        bpy.ops.wm.y_new_layer(name="Outer Group", type="GROUP", uv_map="UVMap")
        bpy.ops.wm.y_new_layer(name="Inner Group", type="GROUP", uv_map="UVMap")
        bpy.ops.wm.y_new_layer(name="Leaf Color", type="COLOR", uv_map="UVMap")

        pkg_path = os.path.join(self.tmp_dir, "nested.ucup")
        package_io.export_layers_to_package(self.yp, pkg_path, layer_name="Outer Group")

        imported, _warnings = package_io.import_layers_from_package(bpy.context, self.yp, pkg_path)
        self.assertEqual(len(imported), 3)
        outer, inner, leaf = imported
        self.assertEqual(outer.type, "GROUP")
        self.assertEqual(inner.type, "GROUP")
        self.assertEqual(leaf.type, "COLOR")
        self.assertEqual(self.yp.layers[inner.parent_idx].name, outer.name)
        self.assertEqual(self.yp.layers[leaf.parent_idx].name, inner.name)

    def test_cross_channel_import_create_missing(self):
        channel_common = _import_submodule("channel_common")
        package_io = _import_submodule("package_io")

        custom_ch = channel_common.create_new_yp_channel(
            self.yp.id_data, "Custom Coat", "VALUE", non_color=True, enable=False
        )
        bpy.ops.wm.y_new_layer(name="Coat Layer", type="COLOR", uv_map="UVMap")
        layer = self.yp.layers[0]
        c_idx = [i for i, c in enumerate(self.yp.channels) if c.name == custom_ch.name][0]
        layer.channels[c_idx].enable = True

        pkg_path = os.path.join(self.tmp_dir, "custom_ch.ucup")
        package_io.export_layers_to_package(self.yp, pkg_path, layer_name=layer.name)

        # Remove custom channel to simulate importing into a node lacking it.
        self.yp.channels.remove(c_idx)
        for l in self.yp.layers:
            l.channels.remove(c_idx)

        _imp, warnings_skip = package_io.import_layers_from_package(
            bpy.context, self.yp, pkg_path, create_missing_channels=False
        )
        self.assertTrue(any("Custom Coat" in w for w in warnings_skip))

        _imp2, warnings_create = package_io.import_layers_from_package(
            bpy.context, self.yp, pkg_path, create_missing_channels=True
        )
        self.assertFalse(any("Custom Coat" in w for w in warnings_create))
        self.assertIn("Custom Coat", [c.name for c in self.yp.channels])


if __name__ == "__main__":
    unittest.main()
