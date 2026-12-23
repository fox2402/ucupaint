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
        pkg_path = os.path.join(self.tmp_dir, "solid_mods.bmat")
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
        pkg_path = os.path.join(self.tmp_dir, "img_mask.bmat")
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

        pkg_path = os.path.join(self.tmp_dir, "nested.bmat")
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
        _import_submodule("input_outputs").check_all_channel_ios(self.yp)
        bpy.ops.wm.y_new_layer(name="Coat Layer", type="COLOR", uv_map="UVMap")
        layer = self.yp.layers[0]
        c_idx = [i for i, c in enumerate(self.yp.channels) if c.name == custom_ch.name][0]
        layer.channels[c_idx].enable = True

        pkg_path = os.path.join(self.tmp_dir, "custom_ch.bmat")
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


@unittest.skipUnless(HAS_BPY, "Requires Blender bpy")
class TestMaterialPackageRoundTrip(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = self._tmp.name
        self._created_materials = []
        self._orig_mat = bpy.context.object.active_material if bpy.context.object else None

    def tearDown(self):
        if bpy.context.object and self._orig_mat is not None:
            try:
                bpy.context.object.active_material = self._orig_mat
            except Exception:
                pass
        try:
            active_yp = _get_active_yp()
            if active_yp is not None:
                bpy.ops.wm.y_remove_yp_node()
        except Exception:
            pass
        for mat in self._created_materials:
            try:
                if mat and mat.name in bpy.data.materials:
                    # Also clean up its Ucupaint node group to avoid cluttering test runs.
                    if mat.node_tree:
                        for n in list(mat.node_tree.nodes):
                            if n.type == "GROUP" and n.node_tree and n.node_tree.yp.is_ypaint_node:
                                ng = n.node_tree
                                bpy.data.materials.remove(mat, do_unlink=True)
                                if ng.users == 0:
                                    bpy.data.node_groups.remove(ng, do_unlink=True)
                                mat = None
                                break
                    if mat is not None and mat.name in bpy.data.materials:
                        bpy.data.materials.remove(mat, do_unlink=True)
            except Exception:
                pass
        self._tmp.cleanup()

    def _find_yp_node(self, mat):
        for n in mat.node_tree.nodes:
            if n.type == "GROUP" and n.node_tree and n.node_tree.yp.is_ypaint_node:
                return n
        return None

    def _find_bsdf_node(self, mat, node_type):
        common = _import_submodule("common")
        output = common.get_material_output(mat)
        if output:
            bsdf = common.get_closest_bsdf_backward(output, [node_type])
            if bsdf:
                return bsdf
        for n in mat.node_tree.nodes:
            if n.type == node_type:
                return n
        return None

    def test_material_principled_roundtrip_unassigned_with_preview_and_orm(self):
        package_format = _import_submodule("package_format")
        package_io = _import_submodule("package_io")
        modifier_common = _import_submodule("modifier_common")
        mask_common = _import_submodule("mask_common")
        channel_common = _import_submodule("channel_common")

        bpy.ops.wm.y_quick_ypaint_node_setup(
            type="BSDF_PRINCIPLED",
            enable_ao=True,
            enable_alpha=True,
            use_orm_bake_target=True,
        )
        mat = bpy.context.object.active_material
        yp_node = self._find_yp_node(mat)
        self.assertIsNotNone(yp_node)
        yp = yp_node.node_tree.yp

        bsdf = self._find_bsdf_node(mat, "BSDF_PRINCIPLED")
        self.assertIsNotNone(bsdf)
        bsdf.inputs["IOR"].default_value = 1.7
        coat_key = "Coat Weight" if "Coat Weight" in bsdf.inputs else "Clearcoat"
        bsdf.inputs[coat_key].default_value = 0.6

        # Add a root channel modifier on Color (live enabled modifier reads/writes node socket).
        color_ch = yp.channels.get("Color")
        self.assertIsNotNone(color_ch)
        root_mod = modifier_common.add_new_modifier(color_ch, "HUE_SATURATION")
        root_mod.huesat_hue_val = 0.35
        hs_node = yp.id_data.nodes.get(root_mod.huesat)
        self.assertIsNotNone(hs_node)
        hs_node.inputs["Hue"].default_value = 0.35

        # Add a layer and procedural mask.
        bpy.ops.wm.y_new_layer(name="Base Metal", type="COLOR", uv_map="UVMap")
        layer = yp.layers[0]
        mask_common.add_new_mask(layer, "Wear Mask", "NOISE", "Object", "UVMap")

        pkg_path = os.path.join(self.tmp_dir, "principled_full.bmat")
        out_path, manifest, warnings = package_io.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=pkg_path,
            package_name="Full Principled",
            author="Tester",
            tags=["metal"],
            include_preview=True,
        )
        self.assertTrue(os.path.isfile(out_path))
        self.assertEqual(manifest["kind"], package_format.PACKAGE_KIND_MATERIAL)
        self.assertEqual(manifest.get("preview"), "preview.png")

        preview_bytes = package_format.read_package_preview(out_path)
        self.assertIsNotNone(preview_bytes)
        self.assertTrue(preview_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        # Ensure zero orphan preview datablocks leaked.
        self.assertNotIn("__ucup_preview_scene__", bpy.data.scenes)
        self.assertFalse(any(name.startswith("__ucup_preview_") for name in bpy.data.objects.keys()))
        self.assertFalse(any(name.startswith("__ucup_preview_") for name in bpy.data.meshes.keys()))
        self.assertFalse(any(name.startswith("__ucup_preview_") for name in bpy.data.cameras.keys()))
        self.assertFalse(any(name.startswith("__ucup_preview_") for name in bpy.data.lights.keys()))
        self.assertFalse(any(name.startswith("__ucup_preview_") for name in bpy.data.worlds.keys()))

        orig_active_mat = bpy.context.object.active_material
        imp_mat, imp_yp_node, imp_warnings = package_io.import_material_from_package(
            context=bpy.context,
            filepath=out_path,
            material_name="Imported Full Principled",
        )
        self._created_materials.append(imp_mat)

        # Default behavior: do NOT assign to active object, keep available via fake user.
        self.assertEqual(bpy.context.object.active_material, orig_active_mat)
        self.assertIn(imp_mat.name, bpy.data.materials)
        self.assertTrue(imp_mat.use_fake_user)
        self.assertIsNotNone(imp_yp_node)

        imp_yp = imp_yp_node.node_tree.yp
        imp_bsdf = self._find_bsdf_node(imp_mat, "BSDF_PRINCIPLED")
        self.assertIsNotNone(imp_bsdf)
        self.assertAlmostEqual(imp_bsdf.inputs["IOR"].default_value, 1.7, places=5)
        self.assertAlmostEqual(imp_bsdf.inputs[coat_key].default_value, 0.6, places=5)

        # AO Multiply node should be wired between yp_node Color & AO -> BSDF Base Color.
        ao_node = imp_mat.node_tree.nodes.get(channel_common.AO_MULTIPLY)
        self.assertIsNotNone(ao_node)
        self.assertTrue(imp_bsdf.inputs["Base Color"].is_linked)
        self.assertEqual(imp_bsdf.inputs["Base Color"].links[0].from_node, ao_node)

        # Alpha wired to BSDF Alpha.
        self.assertTrue(imp_bsdf.inputs["Alpha"].is_linked)
        self.assertEqual(imp_bsdf.inputs["Alpha"].links[0].from_node, imp_yp_node)

        # ORM bake target preserved with channel slots.
        orm_bts = [bt for bt in imp_yp.bake_targets if "ORM" in bt.name]
        self.assertEqual(len(orm_bts), 1)
        orm = orm_bts[0]
        self.assertEqual(orm.r.channel_name, "Ambient Occlusion")
        self.assertEqual(orm.g.channel_name, "Roughness")
        self.assertEqual(orm.b.channel_name, "Metallic")

        # Root channel modifier preserved.
        imp_color_ch = imp_yp.channels.get("Color")
        self.assertEqual(len(imp_color_ch.modifiers), 1)
        self.assertEqual(imp_color_ch.modifiers[0].type, "HUE_SATURATION")
        self.assertAlmostEqual(imp_color_ch.modifiers[0].huesat_hue_val, 0.35, places=5)

        # Layer and mask preserved.
        self.assertEqual(len(imp_yp.layers), 1)
        self.assertEqual(imp_yp.layers[0].name, "Base Metal")
        self.assertEqual(len(imp_yp.layers[0].masks), 1)
        self.assertEqual(imp_yp.layers[0].masks[0].type, "NOISE")

    def test_material_diffuse_alpha_and_displacement_roundtrip(self):
        package_io = _import_submodule("package_io")

        bpy.ops.wm.y_quick_ypaint_node_setup(
            type="BSDF_DIFFUSE",
            enable_alpha=True,
            enable_height=True,
            enable_normal=False,
        )
        mat = bpy.context.object.active_material
        yp_node = self._find_yp_node(mat)
        yp = yp_node.node_tree.yp
        height_ch = yp.channels.get("Height")
        self.assertIsNotNone(height_ch)
        height_ch.use_height_as_bump = False

        pkg_path = os.path.join(self.tmp_dir, "diffuse_disp.bmat")
        package_io.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=pkg_path,
            include_preview=False,
        )

        imp_mat, _imp_yp_node, _warnings = package_io.import_material_from_package(
            context=bpy.context,
            filepath=pkg_path,
            material_name="Imported Diffuse Disp",
        )
        self._created_materials.append(imp_mat)

        self.assertIsNotNone(self._find_bsdf_node(imp_mat, "BSDF_DIFFUSE"))
        mix_shaders = [n for n in imp_mat.node_tree.nodes if n.type == "MIX_SHADER"]
        transp = [n for n in imp_mat.node_tree.nodes if n.type == "BSDF_TRANSPARENT"]
        self.assertTrue(len(mix_shaders) >= 1)
        self.assertTrue(len(transp) >= 1)

        disp_nodes = [n for n in imp_mat.node_tree.nodes if n.type == "DISPLACEMENT"]
        self.assertEqual(len(disp_nodes), 1)
        mat_out = next(n for n in imp_mat.node_tree.nodes if n.type == "OUTPUT_MATERIAL")
        self.assertTrue(mat_out.inputs["Displacement"].is_linked)
        self.assertEqual(mat_out.inputs["Displacement"].links[0].from_node, disp_nodes[0])

    def test_material_empty_layers_and_kind_interop(self):
        package_io = _import_submodule("package_io")

        bpy.ops.wm.y_quick_ypaint_node_setup(type="BSDF_PRINCIPLED")
        mat = bpy.context.object.active_material
        yp_node = self._find_yp_node(mat)
        yp = yp_node.node_tree.yp
        self.assertEqual(len(yp.layers), 0)

        empty_pkg = os.path.join(self.tmp_dir, "empty_mat.bmat")
        package_io.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=empty_pkg,
            include_preview=False,
        )
        imp_mat, imp_yp_node, _warnings = package_io.import_material_from_package(
            context=bpy.context,
            filepath=empty_pkg,
            material_name="Imported Empty Mat",
        )
        self._created_materials.append(imp_mat)
        self.assertEqual(len(imp_yp_node.node_tree.yp.layers), 0)
        self.assertGreater(len(imp_yp_node.node_tree.yp.channels), 0)

        # Layer group package must be rejected by import_material_from_package.
        bpy.ops.wm.y_new_layer(name="Interop Layer", type="COLOR", uv_map="UVMap")
        lg_pkg = os.path.join(self.tmp_dir, "only_layer.bmat")
        package_io.export_layers_to_package(yp, lg_pkg, layer_name="Interop Layer")
        with self.assertRaises(ValueError):
            package_io.import_material_from_package(context=bpy.context, filepath=lg_pkg)

        # Material package with layers can still be imported as layers into an existing yp node.
        mat_with_layer_pkg = os.path.join(self.tmp_dir, "mat_with_layer.bmat")
        package_io.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=mat_with_layer_pkg,
            include_preview=False,
        )
        imported_layers, _w = package_io.import_layers_from_package(
            bpy.context, yp, mat_with_layer_pkg
        )
        self.assertEqual(len(imported_layers), 1)
        self.assertEqual(imported_layers[0].type, "COLOR")

    def test_material_import_assign_to_active_object(self):
        package_io = _import_submodule("package_io")

        bpy.ops.wm.y_quick_ypaint_node_setup(type="BSDF_PRINCIPLED")
        mat = bpy.context.object.active_material
        yp_node = self._find_yp_node(mat)

        pkg_path = os.path.join(self.tmp_dir, "assign_mat.bmat")
        package_io.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=pkg_path,
            include_preview=False,
        )
        imp_mat, _imp_yp_node, _warnings = package_io.import_material_from_package(
            context=bpy.context,
            filepath=pkg_path,
            material_name="Assigned Imported Mat",
            assign_to_active_object=True,
        )
        self._created_materials.append(imp_mat)
        self.assertEqual(bpy.context.object.active_material, imp_mat)

    def _attach_dummy_baked_images(self, yp):
        """Attach packed 4x4 images onto bake targets to simulate a baked Ucupaint node."""
        tree = yp.id_data
        created_imgs = []
        for bt in yp.bake_targets:
            img_name = f"__test_baked_{bt.name}"
            img = bpy.data.images.new(img_name, width=4, height=4, alpha=True)
            img.pixels.foreach_set([0.5, 0.5, 1.0, 1.0] * 16)
            img.pack()
            if hasattr(img, "y_bake_info"):
                img.y_bake_info.is_baked = True
                img.y_bake_info.is_baked_channel = True
            tex_node = tree.nodes.new("ShaderNodeTexImage")
            tex_node.image = img
            bt.baked_node = tex_node.name
            created_imgs.append(img)

            # Set DirectX green-flip on Normal target if present.
            if bt.r.channel_name == "Normal" and bt.g.channel_name == "Normal":
                bt.g.invert_value = True

            # Set max height node on Height target if present.
            if bt.r.channel_name == "Height":
                val_node = tree.nodes.new("ShaderNodeValue")
                val_node.outputs[0].default_value = 0.25
                bt.max_value_node = val_node.name
        return created_imgs

    def test_material_baked_maps_export_and_import_modes(self):
        package_format = _import_submodule("package_format")
        package_io = _import_submodule("package_io")
        channel_common = _import_submodule("channel_common")

        bpy.ops.wm.y_quick_ypaint_node_setup(
            type="BSDF_PRINCIPLED",
            enable_ao=True,
            enable_alpha=True,
            enable_height=True,
            enable_normal=True,
            use_orm_bake_target=True,
        )
        mat = bpy.context.object.active_material
        yp_node = self._find_yp_node(mat)
        yp = yp_node.node_tree.yp

        height_ch = yp.channels.get("Height")
        height_ch.use_height_as_bump = False

        bpy.ops.wm.y_new_layer(name="Paint Layer", type="COLOR", uv_map="UVMap")
        dummy_imgs = self._attach_dummy_baked_images(yp)

        try:
            # 1. Export with baked maps enabled.
            pkg_baked = os.path.join(self.tmp_dir, "with_baked.bmat")
            out_path, manifest, _warnings = package_io.export_material_to_package(
                mat=mat,
                yp_node=yp_node,
                filepath=pkg_baked,
                include_baked_maps=True,
                include_preview=False,
            )
            self.assertTrue(manifest.get("has_baked_maps"))
            self.assertTrue(package_format.package_has_baked_maps(out_path))
            _m, data, _ext = package_format.read_package_zip(out_path)
            self.assertIn("baked_maps", data)
            self.assertGreater(len(data["baked_maps"]), 0)
            norm_entries = [b for b in data["baked_maps"] if b.get("normal_convention") is not None]
            self.assertEqual(len(norm_entries), 1)
            self.assertEqual(norm_entries[0]["normal_convention"], "DIRECTX")

            # 2. Export with baked maps disabled.
            pkg_no_baked = os.path.join(self.tmp_dir, "no_baked.bmat")
            out_no, manifest_no, _w_no = package_io.export_material_to_package(
                mat=mat,
                yp_node=yp_node,
                filepath=pkg_no_baked,
                include_baked_maps=False,
                include_preview=False,
            )
            self.assertFalse(manifest_no.get("has_baked_maps"))
            self.assertFalse(package_format.package_has_baked_maps(out_no))

            # Importing BAKED on a package without baked maps must raise ValueError.
            with self.assertRaises(ValueError):
                package_io.import_material_from_package(
                    context=bpy.context,
                    filepath=out_no,
                    import_mode="BAKED",
                )

            # 3. Import BAKED only -> standalone material without Ucupaint node.
            orig_mat = bpy.context.object.active_material
            baked_mat, baked_yp_node, _w1 = package_io.import_material_from_package(
                context=bpy.context,
                filepath=out_path,
                material_name="Imported Baked Only",
                import_mode="BAKED",
            )
            self._created_materials.append(baked_mat)
            self.assertIsNone(baked_yp_node)
            self.assertEqual(bpy.context.object.active_material, orig_mat)
            self.assertTrue(baked_mat.use_fake_user)
            nodes = baked_mat.node_tree.nodes
            self.assertTrue(any(n.type == "TEX_IMAGE" for n in nodes))
            self.assertTrue(any(n.type == "NORMAL_MAP" for n in nodes))
            self.assertTrue(any(n.type == "DISPLACEMENT" for n in nodes))
            self.assertIsNotNone(
                next((n for n in nodes if n.type in ("SEPARATE_COLOR", "SEPRGB")), None)
            )
            ao_node = next((n for n in nodes if n.label.endswith("AO Multiply")), None)
            self.assertIsNotNone(ao_node)

            # 4. Import LAYERS only -> Ucupaint node + layers, use_baked == False.
            layers_mat, layers_yp_node, _w2 = package_io.import_material_from_package(
                context=bpy.context,
                filepath=out_path,
                material_name="Imported Layers Only",
                import_mode="LAYERS",
            )
            self._created_materials.append(layers_mat)
            self.assertIsNotNone(layers_yp_node)
            self.assertEqual(len(layers_yp_node.node_tree.yp.layers), 1)
            self.assertFalse(layers_yp_node.node_tree.yp.use_baked)
            self.assertTrue(all(bt.baked_node == "" for bt in layers_yp_node.node_tree.yp.bake_targets))

            # 5. Import BOTH -> Ucupaint node + layers AND restored baked maps + use_baked == True.
            both_mat, both_yp_node, _w3 = package_io.import_material_from_package(
                context=bpy.context,
                filepath=out_path,
                material_name="Imported Both",
                import_mode="BOTH",
            )
            self._created_materials.append(both_mat)
            self.assertIsNotNone(both_yp_node)
            both_yp = both_yp_node.node_tree.yp
            self.assertEqual(len(both_yp.layers), 1)
            self.assertTrue(both_yp.use_baked)
            self.assertTrue(any(bt.baked_node != "" for bt in both_yp.bake_targets))
            for bt in both_yp.bake_targets:
                if bt.baked_node:
                    tn = both_yp.id_data.nodes.get(bt.baked_node)
                    self.assertIsNotNone(tn)
                    self.assertIsNotNone(tn.image)
        finally:
            for img in dummy_imgs:
                try:
                    if img and img.name in bpy.data.images:
                        bpy.data.images.remove(img, do_unlink=True)
                except Exception:
                    pass


@unittest.skipUnless(HAS_BPY, "Requires Blender bpy")
class TestPackageBankBlenderIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.bank_dir = os.path.join(self._tmp.name, "bank")
        os.makedirs(self.bank_dir, exist_ok=True)
        prefs = _import_submodule("common").get_user_preferences()
        self._orig_bank_dir = prefs.package_bank_dir
        prefs.package_bank_dir = self.bank_dir
        _import_submodule("package_bank").invalidate_bank_cache()

    def tearDown(self):
        prefs = _import_submodule("common").get_user_preferences()
        prefs.package_bank_dir = self._orig_bank_dir
        pb = _import_submodule("package_bank")
        pb.clear_bank_previews()
        pb.invalidate_bank_cache()
        try:
            if _get_active_yp() is not None:
                bpy.ops.wm.y_remove_yp_node()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_bank_preview_enums_and_operators_registered(self):
        pb = _import_submodule("package_bank")
        pio = _import_submodule("package_io")

        # Verify all expected operators are registered.
        for op_name in (
            "y_refresh_package_bank",
            "y_open_package_bank_folder",
            "y_create_package_bank_folder",
            "y_delete_package_bank_asset",
            "y_import_package_bank_asset",
            "y_save_material_to_bank",
            "y_save_layer_to_bank",
            "y_import_layer_bank_choice",
            "y_import_material_baked_choice",
        ):
            self.assertTrue(hasattr(bpy.ops.wm, op_name), f"Missing operator bpy.ops.wm.{op_name}")

        # Export a material with preview into a subfolder of the configured bank.
        bpy.ops.wm.y_quick_ypaint_node_setup(type="BSDF_PRINCIPLED")
        mat = bpy.context.object.active_material
        yp_node = next(n for n in mat.node_tree.nodes if n.type == "GROUP" and n.node_tree.yp.is_ypaint_node)

        metals_dir = os.path.join(self.bank_dir, "Metals")
        os.makedirs(metals_dir, exist_ok=True)
        bank_pkg = os.path.join(metals_dir, "steel.bmat")
        out_path, manifest, _w = pio.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=bank_pkg,
            package_name="Bank Steel",
            include_preview=True,
            include_baked_maps=False,
        )
        self.assertTrue(os.path.isfile(out_path))
        self.assertEqual(manifest.get("preview"), "preview.png")

        external_pkg = os.path.join(self._tmp.name, "external.bmat")
        self.assertTrue(pb.is_path_inside_bank(out_path, pb.get_bank_directory()))
        self.assertFalse(pb.is_path_inside_bank(external_pkg, pb.get_bank_directory()))

        entries = pb.scan_bank_entries(self.bank_dir, cache_dir=pb.get_thumbnail_cache_dir(self.bank_dir), force_refresh=True)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["name"], "Bank Steel")
        self.assertEqual(entries[0]["folder"], "Metals")
        self.assertTrue(entries[0]["preview_path"] and os.path.isfile(entries[0]["preview_path"]))

        icon_id = pb.load_bank_preview_icon(entries[0]["preview_path"], "material")
        self.assertIsInstance(icon_id, int)
        # In headless --background mode, Blender returns 0 for preview icon IDs.
        if bpy.app.background:
            self.assertGreaterEqual(icon_id, 0)
        else:
            self.assertGreater(icon_id, 0)

        # Populate dynamic EnumProperty items used by template_icon_view and folder picker.
        bank_ui = bpy.context.window_manager.yp_bank
        bank_ui.kind_filter = "ALL"
        bank_ui.folder_filter = "Metals"
        self.assertEqual(bank_ui.active_asset, entries[0]["id"])
        selected = pb.get_selected_bank_entry(bpy.context)
        self.assertIsNotNone(selected)
        self.assertEqual(selected["name"], "Bank Steel")

        # Verify panels are registered.
        self.assertTrue(hasattr(bpy.types, "VIEW3D_PT_YPaint_package_bank_ui"))
        self.assertTrue(hasattr(bpy.types, "NODE_PT_YPaint_package_bank_ui"))

    def test_sync_bank_to_asset_browser_creates_proxy_blend_and_catalogs(self):
        pb = _import_submodule("package_bank")
        pio = _import_submodule("package_io")

        # Verify Asset Browser bridge operators are registered.
        for op_name in (
            "y_sync_package_bank_asset_browser",
            "y_open_bank_asset_browser",
            "y_hydrate_ucup_proxy_material",
        ):
            self.assertTrue(hasattr(bpy.ops.wm, op_name), f"Missing operator bpy.ops.wm.{op_name}")

        bpy.ops.wm.y_quick_ypaint_node_setup(type="BSDF_PRINCIPLED")
        mat = bpy.context.object.active_material
        yp_node = next(n for n in mat.node_tree.nodes if n.type == "GROUP" and n.node_tree.yp.is_ypaint_node)
        bpy.ops.wm.y_new_layer(name="Dirt Layer", type="COLOR", uv_map="UVMap")

        metals_dir = os.path.join(self.bank_dir, "Metals")
        os.makedirs(metals_dir, exist_ok=True)
        pio.export_material_to_package(
            mat=mat,
            yp_node=yp_node,
            filepath=os.path.join(metals_dir, "steel.bmat"),
            package_name="Bridge Steel",
            author="Tester",
            tags=["metal"],
            include_preview=True,
            include_baked_maps=False,
        )
        pio.export_layers_to_package(
            yp=yp_node.node_tree.yp,
            filepath=os.path.join(self.bank_dir, "dirt.bmat"),
            layer_name="Dirt Layer",
            package_name="Bridge Dirt",
        )

        before_mats = set(bpy.data.materials.keys())
        before_ngs = set(bpy.data.node_groups.keys())

        result = pb.sync_bank_to_asset_browser(
            context=bpy.context,
            bank_dir=self.bank_dir,
            ensure_library=False,
        )
        self.assertEqual(result["count"], 2)
        self.assertTrue(os.path.isfile(result["blend_path"]))
        self.assertTrue(os.path.isfile(result["catalog_path"]))

        # Ensure zero temporary proxy datablocks leaked into the active blend file.
        self.assertEqual(set(bpy.data.materials.keys()), before_mats)
        self.assertEqual(set(bpy.data.node_groups.keys()), before_ngs)

        # Verify index maps back to .bmat files.
        index_data = pb.read_asset_browser_index(self.bank_dir)
        self.assertIn("Bridge Steel", index_data)
        self.assertEqual(index_data["Bridge Steel"]["relpath"], "Metals/steel.bmat")
        self.assertIn("Bridge Dirt", index_data)
        self.assertEqual(index_data["Bridge Dirt"]["kind"], "layer_group")

        # Load proxy blend datablocks back and verify asset_data + custom properties.
        expected_mat_cat = pb.catalog_uuid_for_path("Materials/Metals")
        expected_layer_cat = pb.catalog_uuid_for_path("Layers")
        loaded_mat = None
        loaded_ng = None
        try:
            with bpy.data.libraries.load(result["blend_path"], link=False) as (data_from, data_to):
                self.assertIn("Bridge Steel", data_from.materials)
                self.assertIn("Bridge Dirt", data_from.node_groups)
                data_to.materials = ["Bridge Steel"]
                data_to.node_groups = ["Bridge Dirt"]

            loaded_mat = data_to.materials[0]
            loaded_ng = data_to.node_groups[0]
            self.assertIsNotNone(loaded_mat.asset_data)
            self.assertEqual(loaded_mat.asset_data.catalog_id, expected_mat_cat)
            self.assertEqual(loaded_mat.get("ucup_relpath"), "Metals/steel.bmat")
            self.assertEqual(
                os.path.realpath(pb.resolve_proxy_material_ucup_path(loaded_mat)),
                os.path.realpath(os.path.join(metals_dir, "steel.bmat")),
            )

            self.assertIsNotNone(loaded_ng.asset_data)
            self.assertEqual(loaded_ng.asset_data.catalog_id, expected_layer_cat)
            self.assertEqual(loaded_ng.get("ucup_relpath"), "dirt.bmat")
        finally:
            if loaded_mat is not None and loaded_mat.name in bpy.data.materials:
                bpy.data.materials.remove(loaded_mat, do_unlink=True)
            if loaded_ng is not None and loaded_ng.name in bpy.data.node_groups:
                bpy.data.node_groups.remove(loaded_ng, do_unlink=True)


if __name__ == "__main__":
    unittest.main()
