"""Export and import Ucupaint layers, layer groups, and materials using `.bmat` packages."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import traceback
from typing import Any, Dict, List, Optional, Tuple

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils import Vector

from . import (
    BakeTarget,
    Decal,
    ListItem,
    MaskModifier,
    NormalMapModifier,
    Root,
    UDIM,
    channel_common,
    layer_common,
    lib,
    mask_common,
    modifier_common,
    package_format,
    transition_common,
)
from .common import (
    check_new_node,
    check_uvmap_on_other_objects_with_same_mat,
    copy_image_pixels,
    get_active_material,
    get_active_ypaint_node,
    get_addon_title,
    get_channel_source,
    get_closest_bsdf_backward,
    get_current_blender_version_str,
    get_current_version_str,
    get_default_uv_name,
    get_entity_prop_value,
    get_layer_index,
    get_layer_index_by_name,
    get_layer_source,
    get_list_of_all_children_and_child_ids,
    get_mask_source,
    get_mask_tree,
    get_material_output,
    get_mix_color_indices,
    get_mod_tree,
    get_node_tree_lib,
    get_noncolor_name,
    get_operator_description,
    get_parent_dict,
    get_source_vcol_name,
    get_srgb_name,
    get_tree,
    get_unique_name,
    get_vertex_colors,
    io_suffix,
    is_bl_newer_than,
    is_mapping_possible,
    is_valid_bsdf_node,
    load_hemi_props,
    new_vertex_color,
    remove_datablock,
    set_entity_prop_value,
    set_source_vcol_name,
)
from .input_outputs import (
    check_all_channel_ios,
    check_all_layer_channel_io_and_nodes,
    check_start_end_root_ch_nodes,
)
from .node_arrangements import rearrange_layer_nodes, rearrange_yp_nodes
from .node_connections import reconnect_layer_nodes, reconnect_yp_nodes
from .subtree import check_override_layer_channel_nodes, check_uv_nodes, check_yp_linear_nodes

PROCEDURAL_TEXTURE_TYPES = {
    "BRICK",
    "CHECKER",
    "GRADIENT",
    "MAGIC",
    "MUSGRAVE",
    "NOISE",
    "VORONOI",
    "WAVE",
    "GABOR",
}

_EXCLUDED_NODE_PROPS = {
    "rna_type",
    "name",
    "label",
    "location",
    "location_absolute",
    "width",
    "width_hidden",
    "height",
    "dimensions",
    "select",
    "hide",
    "mute",
    "use_custom_color",
    "color",
    "internal_links",
    "inputs",
    "outputs",
    "parent",
    "warning_propagation",
}

_BAKE_RECIPE_SCALAR_PROPS = (
    "bake_type",
    "baked_entity_type",
    "samples",
    "margin",
    "margin_type",
    "hdr",
    "interpolation",
    "ssaa",
    "aa_level",
    "fxaa",
    "denoise",
    "use_udim",
    "use_dithering",
    "dither_intensity",
    "force_bake_all_polygons",
    "bake_disabled_layers",
    "flip_normals",
    "only_local",
    "subsurf_influence",
    "blur",
    "blur_type",
    "blur_factor",
    "blur_size",
    "use_baked_disp",
    "bake_device",
    "use_cage",
    "cage_object_name",
    "cage_extrusion",
    "max_ray_distance",
    "use_transparent_for_missing_rays",
    "use_float_for_normal",
    "use_float_for_displacement",
    "normalize",
    "hide_source_objects",
    "multires_base",
    "ao_distance",
    "bevel_samples",
    "bevel_radius",
    "wireframe_size",
    "wireframe_triangulated",
    "curvature_distance",
    "curvature_method",
    "edge_detect_method",
    "use_image_atlas",
    "selected_face_mode",
    "image_resolution",
    "use_custom_resolution",
)

_MATERIAL_SETTINGS_PROPS = (
    "blend_method",
    "shadow_method",
    "surface_render_method",
    "use_transparent_shadow",
    "use_backface_culling",
    "displacement_method",
    "alpha_threshold",
    "pass_index",
    "diffuse_color",
    "metallic",
    "roughness",
)

_YP_MATERIAL_PROPS = (
    "use_linear_blending",
    "enable_backface_always_up",
    "enable_tangent_sign_hacks",
    "enable_baked_outside",
    "enable_expandable_subitems",
    "enable_inline_subitems",
)

_ROOT_CHANNEL_MATERIAL_PROPS = (
    "alpha_pair_name",
    "alpha_combine_to_baked_color",
    "alpha_blend_mode",
    "alpha_shadow_mode",
    "backface_mode",
    "use_height_as_bump",
    "use_height_normalize",
    "enable_parallax",
    "parallax_num_of_layers",
    "baked_parallax_num_of_layers",
    "parallax_rim_hack",
    "parallax_rim_hack_hardness",
    "parallax_height_tweak",
    "parallax_ref_plane",
    "enable_height_tweak",
    "height_tweak",
    "enable_smooth_normal_tweak",
    "smooth_normal_tweak",
    "disable_unconnected_warning",
    "disable_global_baked",
    "enable_bake_to_vcol",
    "use_baked_vcol",
    "bake_to_vcol_alpha",
    "bake_to_vcol_name",
)

_BAKE_TARGET_SHARED_PROPS = (
    "width",
    "height",
    "image_resolution",
    "use_custom_resolution",
    "samples",
    "margin",
    "margin_type",
    "vcol_data_type",
    "vcol_domain",
    "hdr",
    "interpolation",
    "ssaa",
    "aa_level",
    "fxaa",
    "denoise",
    "use_udim",
    "use_dithering",
    "dither_intensity",
    "force_bake_all_polygons",
    "bake_disabled_layers",
)

_BAKE_TARGET_GLOBAL_EXTRA_PROPS = (
    "bake_device",
    "necessary_only",
    "use_float_for_normal",
    "use_float_for_displacement",
    "use_float_for_vector_displacement",
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

IMPORT_MODE_LAYERS = "LAYERS"
IMPORT_MODE_BAKED = "BAKED"
IMPORT_MODE_BOTH = "BOTH"
_VALID_IMPORT_MODES = (IMPORT_MODE_LAYERS, IMPORT_MODE_BAKED, IMPORT_MODE_BOTH)


def _to_json_value(val: Any) -> Any:
    """Convert Blender/mathutils values into plain JSON-serializable Python values."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    try:
        # Handles Vector, Color, Euler, Quaternion, bpy_prop_array, tuples, lists.
        return [_to_json_value(v) for v in val]
    except TypeError:
        return None


def _safe_set_prop(target: Any, prop_name: str, value: Any) -> bool:
    """Safely assign a Blender property, ignoring missing/incompatible values."""
    if value is None or not hasattr(target, prop_name):
        return False
    try:
        cur = getattr(target, prop_name)
        if isinstance(value, list) and hasattr(cur, "__len__"):
            target_len = len(cur)
            if len(value) == target_len:
                setattr(target, prop_name, value)
            elif target_len == 4 and len(value) == 3:
                setattr(target, prop_name, [value[0], value[1], value[2], 1.0])
            elif target_len == 3 and len(value) == 4:
                setattr(target, prop_name, [value[0], value[1], value[2]])
            else:
                return False
        else:
            setattr(target, prop_name, value)
        return True
    except Exception:
        return False


def _canonical_colorspace(cs_name: str) -> str:
    """Normalize a Blender image colorspace name to portable 'sRGB' or 'Non-Color'."""
    if not cs_name:
        return "sRGB"
    lower = cs_name.lower()
    if "non-color" in lower or lower in ("raw", "linear"):
        return "Non-Color"
    return "sRGB"


def _resolve_colorspace(canonical: str) -> str:
    """Map portable colorspace label to a name valid in the running Blender version."""
    if _canonical_colorspace(canonical) == "Non-Color":
        return get_noncolor_name()
    return get_srgb_name()


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return cleaned or "asset"


# ---------------------------------------------------------------------------
# Node-held state serialization (ColorRamp, CurveMapping, procedural nodes)
# ---------------------------------------------------------------------------

def serialize_color_ramp(color_ramp: Any) -> Dict[str, Any]:
    elements = sorted(color_ramp.elements, key=lambda e: e.position)
    return {
        "color_mode": color_ramp.color_mode,
        "interpolation": color_ramp.interpolation,
        "hue_interpolation": color_ramp.hue_interpolation,
        "elements": [
            {
                "position": float(elem.position),
                "color": [float(c) for c in elem.color],
            }
            for elem in elements
        ],
    }


def deserialize_color_ramp(data: Optional[Dict[str, Any]], color_ramp: Any) -> None:
    if not data or not color_ramp:
        return

    _safe_set_prop(color_ramp, "color_mode", data.get("color_mode"))
    _safe_set_prop(color_ramp, "interpolation", data.get("interpolation"))
    _safe_set_prop(color_ramp, "hue_interpolation", data.get("hue_interpolation"))

    elements_data = data.get("elements") or []
    if not elements_data:
        return

    elems = color_ramp.elements
    # Blender forbids removing the last remaining ColorRamp element.
    while len(elems) > 1:
        elems.remove(elems[-1])

    first = elements_data[0]
    elems[0].position = float(first.get("position", 0.0))
    _safe_set_prop(elems[0], "color", first.get("color", [0.0, 0.0, 0.0, 1.0]))

    for item in elements_data[1:]:
        new_elem = elems.new(float(item.get("position", 1.0)))
        _safe_set_prop(new_elem, "color", item.get("color", [1.0, 1.0, 1.0, 1.0]))


def serialize_curve_mapping(mapping: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "use_clip": bool(getattr(mapping, "use_clip", True)),
        "clip_min_x": float(getattr(mapping, "clip_min_x", 0.0)),
        "clip_min_y": float(getattr(mapping, "clip_min_y", 0.0)),
        "clip_max_x": float(getattr(mapping, "clip_max_x", 1.0)),
        "clip_max_y": float(getattr(mapping, "clip_max_y", 1.0)),
        "extend": getattr(mapping, "extend", "EXTRAPOLATED"),
        "curves": [],
    }
    if hasattr(mapping, "tone"):
        result["tone"] = mapping.tone

    for curve in mapping.curves:
        pts = [
            {
                "location": [float(pt.location[0]), float(pt.location[1])],
                "handle_type": getattr(pt, "handle_type", "AUTO"),
            }
            for pt in curve.points
        ]
        result["curves"].append({"points": pts})
    return result


def deserialize_curve_mapping(data: Optional[Dict[str, Any]], mapping: Any) -> None:
    if not data or not mapping:
        return

    for key in ("use_clip", "clip_min_x", "clip_min_y", "clip_max_x", "clip_max_y", "extend", "tone"):
        if key in data:
            _safe_set_prop(mapping, key, data[key])

    curves_data = data.get("curves") or []
    for idx, curve_data in enumerate(curves_data):
        if idx >= len(mapping.curves):
            break
        curve = mapping.curves[idx]
        pts_data = curve_data.get("points") or []
        if len(pts_data) < 2:
            continue

        # Blender requires at least 2 points per curve.
        while len(curve.points) > len(pts_data) and len(curve.points) > 2:
            curve.points.remove(curve.points[-1])

        for p_idx, pt_data in enumerate(pts_data):
            loc = pt_data.get("location", [0.0, 0.0])
            if p_idx >= len(curve.points):
                pt = curve.points.new(float(loc[0]), float(loc[1]))
            else:
                pt = curve.points[p_idx]
                pt.location = (float(loc[0]), float(loc[1]))
            _safe_set_prop(pt, "handle_type", pt_data.get("handle_type"))

    mapping.update()


def serialize_procedural_node(node: Any) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    for prop in node.bl_rna.properties:
        pid = prop.identifier
        if (
            prop.is_readonly
            or pid in _EXCLUDED_NODE_PROPS
            or pid.startswith("bl_")
            or pid.startswith("show_")
        ):
            continue
        if prop.type not in {"ENUM", "BOOLEAN", "INT", "FLOAT", "STRING"}:
            continue
        try:
            raw_val = getattr(node, pid)
        except Exception:
            continue
        json_val = _to_json_value(raw_val)
        if json_val is not None:
            props[pid] = json_val

    inputs: Dict[str, Any] = {}
    for inp in node.inputs:
        if inp.is_linked or not hasattr(inp, "default_value"):
            continue
        if inp.bl_idname in {"NodeSocketVirtual", "NodeSocketShader"}:
            continue
        json_val = _to_json_value(inp.default_value)
        if json_val is not None:
            inputs[inp.name] = json_val

    return {
        "bl_idname": node.bl_idname,
        "properties": props,
        "inputs": inputs,
    }


def deserialize_procedural_node(data: Optional[Dict[str, Any]], node: Any) -> None:
    if not data or not node:
        return

    for pid, val in (data.get("properties") or {}).items():
        _safe_set_prop(node, pid, val)

    for sock_name, val in (data.get("inputs") or {}).items():
        inp = node.inputs.get(sock_name)
        if inp is None or inp.is_linked or not hasattr(inp, "default_value"):
            continue
        if inp.bl_idname in {"NodeSocketVirtual", "NodeSocketShader"}:
            continue
        _safe_set_prop(inp, "default_value", val)


# ---------------------------------------------------------------------------
# Bake recipe helpers
# ---------------------------------------------------------------------------

def _serialize_bake_recipe(bake_info: Any) -> Optional[Dict[str, Any]]:
    if not bake_info or not getattr(bake_info, "is_baked", False):
        return None
    if getattr(bake_info, "is_baked_channel", False):
        return None
    recipe: Dict[str, Any] = {}
    for prop_name in _BAKE_RECIPE_SCALAR_PROPS:
        if hasattr(bake_info, prop_name):
            val = _to_json_value(getattr(bake_info, prop_name))
            if val is not None:
                recipe[prop_name] = val
    return recipe


def _apply_bake_recipe(bake_info: Any, recipe: Optional[Dict[str, Any]]) -> None:
    if not bake_info or not recipe:
        return
    bake_info.is_baked = True
    bake_info.is_baked_channel = False
    for prop_name, val in recipe.items():
        if prop_name in _BAKE_RECIPE_SCALAR_PROPS:
            _safe_set_prop(bake_info, prop_name, val)


# ---------------------------------------------------------------------------
# Asset Export / Import Contexts
# ---------------------------------------------------------------------------

class AssetExportContext:
    """Deduplicates and extracts images (including atlas segments and UDIMs)."""

    def __init__(self, temp_dir: str, include_baked_textures: bool = True):
        self.temp_dir = temp_dir
        self.include_baked_textures = include_baked_textures
        self.assets: Dict[str, Dict[str, Any]] = {}
        self.file_paths: Dict[str, str] = {}
        self._key_to_id: Dict[Tuple[str, str], str] = {}
        self._counter = 0

    def _next_asset_id(self, base_name: str) -> str:
        self._counter += 1
        stem = _sanitize_filename(base_name)[:40]
        return f"tex_{self._counter:03d}_{stem}"

    def _save_temp_image_copy(self, image: Any, out_path: str, is_float: bool) -> None:
        tmp = image.copy()
        try:
            tmp.file_format = "OPEN_EXR" if is_float else "PNG"
            tmp.filepath_raw = out_path
            tmp.save()
        finally:
            remove_datablock(bpy.data.images, tmp)

    def _extract_image_atlas_segment(self, image: Any, segment: Any, out_path: str, is_float: bool) -> None:
        tmp = bpy.data.images.new(
            name="__ucup_tmp_export__",
            width=max(1, int(segment.width)),
            height=max(1, int(segment.height)),
            alpha=True,
            float_buffer=is_float,
        )
        try:
            tmp.colorspace_settings.name = image.colorspace_settings.name
            copy_image_pixels(image, tmp, segment_src=segment)
            tmp.file_format = "OPEN_EXR" if is_float else "PNG"
            tmp.filepath_raw = out_path
            tmp.save()
        finally:
            remove_datablock(bpy.data.images, tmp)

    def _extract_udim_atlas_segment(
        self,
        image: Any,
        segment: Any,
        asset_id: str,
        ext: str,
        is_float: bool,
    ) -> List[str]:
        """Extract each tile of a UDIM atlas segment into standalone tile files."""
        rel_files: List[str] = []
        atlas_tilenums = UDIM.get_udim_segment_tilenums(segment)
        base_tilenums = UDIM.get_udim_segment_base_tilenums(segment)
        src_w, src_h = max(1, int(segment.width)), max(1, int(segment.height))

        for atlas_tnum, base_tnum in zip(atlas_tilenums, base_tilenums):
            tile = image.tiles.get(atlas_tnum)
            if not tile:
                continue
            tmp_out_name = f"{asset_id}.{base_tnum}.{ext}"
            rel_path = f"assets/{tmp_out_name}"
            disk_path = os.path.join(self.temp_dir, tmp_out_name)

            # Copy single tile pixels by loading through Blender's tile render/save.
            tmp = bpy.data.images.new(
                name="__ucup_tmp_udim_tile__",
                width=src_w,
                height=src_h,
                alpha=True,
                float_buffer=is_float,
            )
            try:
                tmp.colorspace_settings.name = image.colorspace_settings.name
                # Export the atlas to a temp folder using save_as_udim only once if needed;
                # fall back to tile-indexed filepath if already saved.
                src_path = bpy.path.abspath(image.filepath).replace("<UDIM>", str(atlas_tnum))
                if os.path.isfile(src_path):
                    shutil.copy2(src_path, disk_path)
                else:
                    # Save full packed atlas into a scratch dir, then pick the tile.
                    scratch_udim_dir = os.path.join(self.temp_dir, f"_udim_src_{asset_id}")
                    os.makedirs(scratch_udim_dir, exist_ok=True)
                    scratch_copy = image.copy()
                    try:
                        scratch_pattern = os.path.join(scratch_udim_dir, f"tile.<UDIM>.{ext}")
                        scratch_copy.file_format = "OPEN_EXR" if is_float else "PNG"
                        scratch_copy.filepath_raw = scratch_pattern
                        scratch_copy.save()
                    finally:
                        remove_datablock(bpy.data.images, scratch_copy)
                    extracted_tile = os.path.join(scratch_udim_dir, f"tile.{atlas_tnum}.{ext}")
                    if os.path.isfile(extracted_tile):
                        shutil.copy2(extracted_tile, disk_path)
                    else:
                        tmp.file_format = "OPEN_EXR" if is_float else "PNG"
                        tmp.filepath_raw = disk_path
                        tmp.save()
                self.file_paths[rel_path] = disk_path
                rel_files.append(rel_path)
            finally:
                remove_datablock(bpy.data.images, tmp)

        return rel_files

    def _extract_standard_udim(
        self,
        image: Any,
        asset_id: str,
        ext: str,
        is_float: bool,
        archive_prefix: str = "assets",
    ) -> List[str]:
        rel_files: List[str] = []
        scratch_dir = os.path.join(self.temp_dir, f"_udim_{asset_id}")
        os.makedirs(scratch_dir, exist_ok=True)

        tmp = image.copy()
        try:
            tmp.file_format = "OPEN_EXR" if is_float else "PNG"
            tmp.filepath_raw = os.path.join(scratch_dir, f"{asset_id}.<UDIM>.{ext}")
            tmp.save()
        finally:
            remove_datablock(bpy.data.images, tmp)

        for tile in image.tiles:
            filename = f"{asset_id}.{tile.number}.{ext}"
            disk_path = os.path.join(scratch_dir, filename)
            if os.path.isfile(disk_path):
                rel_path = f"{archive_prefix}/{filename}"
                self.file_paths[rel_path] = disk_path
                rel_files.append(rel_path)
        return rel_files

    def export_baked_map_image(
        self,
        image: Any,
        base_name: str,
    ) -> Tuple[str, List[str], bool, str, str, bool, List[int]]:
        """Export a bake-target image under `baked/` and return its metadata tuple."""
        self._counter += 1
        stem = _sanitize_filename(base_name)[:40]
        baked_id = f"baked_{self._counter:03d}_{stem}"

        is_float = bool(getattr(image, "is_float", False))
        ext = "exr" if is_float else "png"
        colorspace = _canonical_colorspace(image.colorspace_settings.name)
        alpha_mode = getattr(image, "alpha_mode", "STRAIGHT")
        is_udim = bool(getattr(image, "source", "") == "TILED")
        size = [int(image.size[0]), int(image.size[1])]

        if is_udim:
            rel_files = self._extract_standard_udim(
                image, baked_id, ext, is_float, archive_prefix="baked"
            )
        else:
            filename = f"{baked_id}.{ext}"
            disk_path = os.path.join(self.temp_dir, filename)
            self._save_temp_image_copy(image, disk_path, is_float)
            rel_path = f"baked/{filename}"
            self.file_paths[rel_path] = disk_path
            rel_files = [rel_path]

        return baked_id, rel_files, is_udim, colorspace, alpha_mode, is_float, size

    def register_image(
        self,
        image: Any,
        segment_name: str = "",
        entity_type: str = "LAYER",
    ) -> Optional[str]:
        if not image:
            return None

        key = (image.name, segment_name or "")
        if key in self._key_to_id:
            return self._key_to_id[key]

        is_float = bool(getattr(image, "is_float", False))
        ext = "exr" if is_float else "png"
        colorspace = _canonical_colorspace(image.colorspace_settings.name)
        alpha_mode = getattr(image, "alpha_mode", "STRAIGHT")

        is_image_atlas = bool(getattr(image, "yia", None) and image.yia.is_image_atlas and segment_name)
        is_udim_atlas = bool(getattr(image, "yua", None) and image.yua.is_udim_atlas and segment_name)
        is_udim = bool(getattr(image, "source", "") == "TILED")

        segment = None
        bake_info = getattr(image, "y_bake_info", None)
        size = [int(image.size[0]), int(image.size[1])]
        asset_name = image.name

        if is_image_atlas:
            segment = image.yia.segments.get(segment_name)
            if segment:
                size = [int(segment.width), int(segment.height)]
                bake_info = segment.bake_info
                asset_name = segment.name
        elif is_udim_atlas:
            segment = image.yua.segments.get(segment_name)
            if segment:
                size = [int(segment.width), int(segment.height)]
                bake_info = segment.bake_info
                asset_name = segment.name

        bake_recipe = _serialize_bake_recipe(bake_info)
        role = "baked" if bake_recipe is not None else "texture"

        asset_id = self._next_asset_id(asset_name)
        self._key_to_id[key] = asset_id

        rel_files: List[str] = []
        if role == "texture" or self.include_baked_textures:
            if is_image_atlas and segment is not None:
                filename = f"{asset_id}.{ext}"
                disk_path = os.path.join(self.temp_dir, filename)
                self._extract_image_atlas_segment(image, segment, disk_path, is_float)
                rel_path = f"assets/{filename}"
                self.file_paths[rel_path] = disk_path
                rel_files.append(rel_path)
            elif is_udim_atlas and segment is not None:
                rel_files = self._extract_udim_atlas_segment(image, segment, asset_id, ext, is_float)
                is_udim = True
            elif is_udim:
                rel_files = self._extract_standard_udim(image, asset_id, ext, is_float)
            else:
                filename = f"{asset_id}.{ext}"
                disk_path = os.path.join(self.temp_dir, filename)
                self._save_temp_image_copy(image, disk_path, is_float)
                rel_path = f"assets/{filename}"
                self.file_paths[rel_path] = disk_path
                rel_files.append(rel_path)

        asset_meta: Dict[str, Any] = {
            "kind": "image",
            "name": asset_name,
            "role": role,
            "files": rel_files,
            "is_udim": is_udim,
            "colorspace": colorspace,
            "alpha_mode": alpha_mode,
            "is_float": is_float,
            "size": size,
            "entity_type": entity_type,
        }
        if bake_recipe is not None:
            asset_meta["bake_recipe"] = bake_recipe

        self.assets[asset_id] = asset_meta
        return asset_id


class AssetImportContext:
    """Loads, caches, and packs imported image assets before temp cleanup."""

    def __init__(
        self,
        assets_meta: Dict[str, Dict[str, Any]],
        extracted_files: Dict[str, str],
        import_blank: bool = False,
    ):
        self.assets_meta = assets_meta or {}
        self.extracted_files = extracted_files or {}
        self.import_blank = import_blank
        self._cache: Dict[str, Any] = {}
        self.has_baked_assets = False

    def _create_blank_image(self, meta: Dict[str, Any], fallback_name: str) -> Any:
        size = meta.get("size") or [1024, 1024]
        width = max(1, int(size[0]))
        height = max(1, int(size[1]))
        is_float = bool(meta.get("is_float", False))
        name = get_unique_name(meta.get("name") or fallback_name, bpy.data.images)
        img = bpy.data.images.new(name=name, width=width, height=height, alpha=True, float_buffer=is_float)
        img.colorspace_settings.name = _resolve_colorspace(meta.get("colorspace", "sRGB"))
        _safe_set_prop(img, "alpha_mode", meta.get("alpha_mode", "STRAIGHT"))
        try:
            img.pack()
        except Exception:
            pass
        return img

    def get_or_load_image(self, asset_id: Optional[str], fallback_name: str = "Imported Image") -> Any:
        if not asset_id:
            return None
        if asset_id in self._cache:
            return self._cache[asset_id]

        meta = self.assets_meta.get(asset_id)
        if not meta:
            return None

        if meta.get("role") == "baked" or meta.get("bake_recipe"):
            self.has_baked_assets = True

        files = meta.get("files") or []
        is_udim = bool(meta.get("is_udim", False))

        img = None
        if self.import_blank or not files:
            img = self._create_blank_image(meta, fallback_name)
        elif is_udim:
            disk_tiles = [self.extracted_files[f] for f in files if f in self.extracted_files]
            if disk_tiles:
                first_tile = sorted(disk_tiles)[0]
                img = bpy.data.images.load(first_tile, check_existing=False)
                img.source = "TILED"
                img.name = get_unique_name(meta.get("name") or fallback_name, bpy.data.images)
                img.colorspace_settings.name = _resolve_colorspace(meta.get("colorspace", "sRGB"))
                _safe_set_prop(img, "alpha_mode", meta.get("alpha_mode", "STRAIGHT"))
                try:
                    UDIM.pack_udim(img)
                except Exception:
                    try:
                        img.pack()
                    except Exception:
                        pass
            else:
                img = self._create_blank_image(meta, fallback_name)
        else:
            disk_path = self.extracted_files.get(files[0])
            if disk_path and os.path.isfile(disk_path):
                img = bpy.data.images.load(disk_path, check_existing=False)
                img.name = get_unique_name(meta.get("name") or fallback_name, bpy.data.images)
                img.colorspace_settings.name = _resolve_colorspace(meta.get("colorspace", "sRGB"))
                _safe_set_prop(img, "alpha_mode", meta.get("alpha_mode", "STRAIGHT"))
                try:
                    img.pack()
                except Exception:
                    pass
            else:
                img = self._create_blank_image(meta, fallback_name)

        if img is not None and meta.get("bake_recipe"):
            _apply_bake_recipe(getattr(img, "y_bake_info", None), meta["bake_recipe"])

        self._cache[asset_id] = img
        return img

    def load_baked_map_image(self, bmap_meta: Dict[str, Any], fallback_name: str = "Baked Map") -> Any:
        """Load and pack a `baked_maps` entry image (single or UDIM)."""
        bmap_id = bmap_meta.get("id") or fallback_name
        cache_key = f"__baked__::{bmap_id}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        files = bmap_meta.get("files") or []
        is_udim = bool(bmap_meta.get("is_udim", False))
        colorspace = _resolve_colorspace(bmap_meta.get("colorspace", "Non-Color"))
        alpha_mode = bmap_meta.get("alpha_mode", "STRAIGHT")
        target_name = bmap_meta.get("name") or fallback_name

        img = None
        if self.import_blank or not files:
            img = self._create_blank_image(bmap_meta, target_name)
        elif is_udim:
            disk_tiles = [self.extracted_files[f] for f in files if f in self.extracted_files]
            if disk_tiles:
                first_tile = sorted(disk_tiles)[0]
                img = bpy.data.images.load(first_tile, check_existing=False)
                img.source = "TILED"
                img.name = get_unique_name(target_name, bpy.data.images)
                img.colorspace_settings.name = colorspace
                _safe_set_prop(img, "alpha_mode", alpha_mode)
                try:
                    UDIM.pack_udim(img)
                except Exception:
                    try:
                        img.pack()
                    except Exception:
                        pass
            else:
                img = self._create_blank_image(bmap_meta, target_name)
        else:
            disk_path = self.extracted_files.get(files[0])
            if disk_path and os.path.isfile(disk_path):
                img = bpy.data.images.load(disk_path, check_existing=False)
                img.name = get_unique_name(target_name, bpy.data.images)
                img.colorspace_settings.name = colorspace
                _safe_set_prop(img, "alpha_mode", alpha_mode)
                try:
                    img.pack()
                except Exception:
                    pass
            else:
                img = self._create_blank_image(bmap_meta, target_name)

        self._cache[cache_key] = img
        return img


# ---------------------------------------------------------------------------
# Polymorphic Source Serialization (future-proof for custom generators)
# ---------------------------------------------------------------------------

def _get_live_hemi_vector(entity: Any, source_node: Any) -> List[float]:
    if source_node and source_node.type == "GROUP" and source_node.node_tree:
        norm = source_node.node_tree.nodes.get("Normal")
        if norm:
            return [float(v) for v in norm.outputs[0].default_value]
    return [float(v) for v in getattr(entity, "hemi_vector", (0.0, 0.0, 1.0))]


def serialize_entity_source(
    entity: Any,
    source_node: Any,
    entity_type: str,
    asset_ctx: AssetExportContext,
    entity_kind: str = "LAYER",
) -> Dict[str, Any]:
    if entity_type == "IMAGE":
        image = source_node.image if source_node else None
        segment_name = getattr(entity, "segment_name", "") if entity_kind != "OVERRIDE" else ""
        asset_id = asset_ctx.register_image(image, segment_name=segment_name, entity_type=entity_kind)
        return {
            "type": "IMAGE",
            "asset_id": asset_id,
            "interpolation": getattr(source_node, "interpolation", "Linear") if source_node else "Linear",
            "extension": getattr(source_node, "extension", "REPEAT") if source_node else "REPEAT",
            "projection": getattr(source_node, "projection", "FLAT") if source_node else "FLAT",
        }

    if entity_type == "COLOR":
        col = [1.0, 1.0, 1.0, 1.0]
        if source_node and source_node.outputs:
            col = [float(c) for c in source_node.outputs[0].default_value]
        return {"type": "COLOR", "color": col}

    if entity_type == "VCOL":
        attr_name = ""
        if entity_kind == "OVERRIDE":
            attr_name = getattr(entity, "override_vcol_name", "") or (
                get_source_vcol_name(source_node) if source_node else ""
            )
        else:
            attr_name = get_source_vcol_name(source_node) if source_node else ""
        result: Dict[str, Any] = {"type": "VCOL", "attribute_name": attr_name}
        obj = bpy.context.object if hasattr(bpy.context, "object") else None
        if obj and obj.type == "MESH" and attr_name:
            vcols = get_vertex_colors(obj)
            vc = vcols.get(attr_name)
            if vc is not None:
                if hasattr(vc, "data_type"):
                    result["data_type"] = vc.data_type
                if hasattr(vc, "domain"):
                    result["domain"] = vc.domain
        return result

    if entity_type == "HEMI":
        hemi_space = getattr(entity, "hemi_space", "OBJECT")
        if source_node and source_node.type == "GROUP" and source_node.node_tree:
            trans = source_node.node_tree.nodes.get("Vector Transform")
            if trans:
                hemi_space = trans.convert_from
        return {
            "type": "HEMI",
            "hemi_space": hemi_space,
            "hemi_vector": _get_live_hemi_vector(entity, source_node),
            "hemi_camera_ray_mask": bool(getattr(entity, "hemi_camera_ray_mask", False)),
            "hemi_use_prev_normal": bool(getattr(entity, "hemi_use_prev_normal", False)),
        }

    if entity_type == "EDGE_DETECT":
        radius = float(get_entity_prop_value(entity, "edge_detect_radius"))
        return {
            "type": "EDGE_DETECT",
            "edge_detect_radius": radius,
            "edge_detect_method": getattr(entity, "edge_detect_method", "CROSS"),
            "hemi_use_prev_normal": bool(getattr(entity, "hemi_use_prev_normal", False)),
        }

    if entity_type == "AO":
        return {
            "type": "AO",
            "ao_distance": float(get_entity_prop_value(entity, "ao_distance")),
            "hemi_use_prev_normal": bool(getattr(entity, "hemi_use_prev_normal", False)),
        }

    if entity_type == "OBJECT_INDEX":
        return {
            "type": "OBJECT_INDEX",
            "object_index": int(get_entity_prop_value(entity, "object_index")),
        }

    if entity_type == "COLOR_ID":
        col = get_entity_prop_value(entity, "color_id")
        return {
            "type": "COLOR_ID",
            "color_id": [float(col[0]), float(col[1]), float(col[2])],
        }

    if entity_type == "BACKFACE":
        return {"type": "BACKFACE"}

    if entity_type == "MODIFIER":
        mod_type = getattr(entity, "modifier_type", "INVERT")
        res: Dict[str, Any] = {"type": "MODIFIER", "modifier_type": mod_type}
        if mod_type == "RAMP" and source_node and source_node.type == "VALTORGB":
            res["color_ramp"] = serialize_color_ramp(source_node.color_ramp)
        elif mod_type == "CURVE" and source_node and source_node.type == "CURVE_RGB":
            res["curve_mapping"] = serialize_curve_mapping(source_node.mapping)
        return res

    if entity_type in PROCEDURAL_TEXTURE_TYPES:
        res = {"type": entity_type}
        if entity_type == "VORONOI":
            res["voronoi_feature"] = getattr(entity, "voronoi_feature", "F1")
        if source_node:
            res["node"] = serialize_procedural_node(source_node)
        return res

    return {"type": entity_type}


def _ensure_vcol_on_active_objects(attr_name: str, data_type: str = "BYTE_COLOR", domain: str = "CORNER") -> None:
    if not attr_name:
        return
    obj = bpy.context.object if hasattr(bpy.context, "object") else None
    if not obj or obj.type != "MESH":
        return
    if attr_name in get_vertex_colors(obj):
        return
    if not is_bl_newer_than(3, 3) and len(get_vertex_colors(obj)) >= 8:
        return
    try:
        new_vertex_color(obj, attr_name, data_type, domain, color_fill=(1.0, 1.0, 1.0, 1.0))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Modifiers Serialization / Deserialization
# ---------------------------------------------------------------------------

def serialize_ypaint_modifier(mod: Any, mod_tree: Any, channel_type: str) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "name": mod.name,
        "type": mod.type,
        "enable": bool(mod.enable),
        "shortcut": bool(mod.shortcut),
    }
    nodes = mod_tree.nodes if mod_tree else {}

    if mod.type == "INVERT":
        inv = nodes.get(mod.invert) if mod.invert else None
        if inv and mod.enable:
            data["invert_r_enable"] = inv.inputs[2].default_value > 0.5
            if channel_type == "VALUE":
                data["invert_a_enable"] = inv.inputs[3].default_value > 0.5
            else:
                data["invert_g_enable"] = inv.inputs[3].default_value > 0.5
                data["invert_b_enable"] = inv.inputs[4].default_value > 0.5
                data["invert_a_enable"] = inv.inputs[5].default_value > 0.5
        else:
            data["invert_r_enable"] = bool(mod.invert_r_enable)
            data["invert_g_enable"] = bool(mod.invert_g_enable)
            data["invert_b_enable"] = bool(mod.invert_b_enable)
            data["invert_a_enable"] = bool(mod.invert_a_enable)

    elif mod.type == "RGB_TO_INTENSITY":
        rgb2i = nodes.get(mod.rgb2i) if mod.rgb2i else None
        col = (
            rgb2i.inputs["RGB To Intensity Color"].default_value
            if rgb2i and mod.enable and "RGB To Intensity Color" in rgb2i.inputs
            else mod.rgb2i_col
        )
        data["rgb2i_col"] = [float(c) for c in col]

    elif mod.type == "OVERRIDE_COLOR":
        data["oc_col"] = [float(c) for c in mod.oc_col]
        data["oc_val"] = float(mod.oc_val)

    elif mod.type == "COLOR_RAMP":
        data["affect_color"] = bool(mod.affect_color)
        data["affect_alpha"] = bool(mod.affect_alpha)
        ramp_node = nodes.get(mod.color_ramp) if mod.color_ramp else None
        if ramp_node and ramp_node.type == "VALTORGB":
            data["color_ramp"] = serialize_color_ramp(ramp_node.color_ramp)

    elif mod.type == "RGB_CURVE":
        curve_node = nodes.get(mod.rgb_curve) if mod.rgb_curve else None
        if curve_node and curve_node.type == "CURVE_RGB":
            data["curve_mapping"] = serialize_curve_mapping(curve_node.mapping)

    elif mod.type == "HUE_SATURATION":
        hs = nodes.get(mod.huesat) if mod.huesat else None
        if hs and mod.enable:
            data["huesat_hue_val"] = float(hs.inputs["Hue"].default_value)
            data["huesat_saturation_val"] = float(hs.inputs["Saturation"].default_value)
            data["huesat_value_val"] = float(hs.inputs["Value"].default_value)
        else:
            data["huesat_hue_val"] = float(mod.huesat_hue_val)
            data["huesat_saturation_val"] = float(mod.huesat_saturation_val)
            data["huesat_value_val"] = float(mod.huesat_value_val)

    elif mod.type == "BRIGHT_CONTRAST":
        bc = nodes.get(mod.brightcon) if mod.brightcon else None
        if bc and mod.enable:
            data["brightness_value"] = float(bc.inputs["Bright"].default_value)
            data["contrast_value"] = float(bc.inputs["Contrast"].default_value)
        else:
            data["brightness_value"] = float(mod.brightness_value)
            data["contrast_value"] = float(mod.contrast_value)

    elif mod.type == "MULTIPLIER":
        data["use_clamp"] = bool(mod.use_clamp)
        data["multiplier_r_val"] = float(mod.multiplier_r_val)
        data["multiplier_g_val"] = float(mod.multiplier_g_val)
        data["multiplier_b_val"] = float(mod.multiplier_b_val)
        data["multiplier_a_val"] = float(mod.multiplier_a_val)

    elif mod.type == "MATH":
        data["math_meth"] = mod.math_meth
        data["use_clamp"] = bool(mod.use_clamp)
        data["affect_alpha"] = bool(mod.affect_alpha)
        math_node = nodes.get(mod.math) if mod.math else None
        if math_node and mod.enable:
            data["math_r_val"] = float(math_node.inputs[2].default_value)
            if channel_type == "VALUE" or len(math_node.inputs) == 4:
                data["math_a_val"] = float(math_node.inputs[3].default_value)
                data["math_g_val"] = float(mod.math_g_val)
                data["math_b_val"] = float(mod.math_b_val)
            else:
                data["math_g_val"] = float(math_node.inputs[3].default_value)
                data["math_b_val"] = float(math_node.inputs[4].default_value)
                data["math_a_val"] = float(math_node.inputs[5].default_value)
        else:
            data["math_r_val"] = float(mod.math_r_val)
            data["math_g_val"] = float(mod.math_g_val)
            data["math_b_val"] = float(mod.math_b_val)
            data["math_a_val"] = float(mod.math_a_val)

    return data


def deserialize_ypaint_modifiers(parent: Any, mods_data: List[Dict[str, Any]], channel_type: str) -> None:
    if not mods_data:
        return

    # CRITICAL: modifier_common.add_new_modifier inserts each new modifier at index 0.
    # Iterate in reverse so the final stack order matches the exported order.
    for mod_data in reversed(mods_data):
        mod_type = mod_data.get("type", "INVERT")
        mod = modifier_common.add_new_modifier(parent, mod_type)
        if mod_data.get("name"):
            mod.name = get_unique_name(mod_data["name"], parent.modifiers)
        _safe_set_prop(mod, "shortcut", mod_data.get("shortcut", False))

        mod_tree = get_mod_tree(parent)
        nodes = mod_tree.nodes if mod_tree else {}

        if mod_type == "INVERT":
            for k in ("invert_r_enable", "invert_g_enable", "invert_b_enable", "invert_a_enable"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            inv = nodes.get(mod.invert) if mod.invert else None
            if inv:
                inv.inputs[2].default_value = 1.0 if mod.invert_r_enable else 0.0
                if channel_type == "VALUE":
                    inv.inputs[3].default_value = 1.0 if mod.invert_a_enable else 0.0
                else:
                    inv.inputs[3].default_value = 1.0 if mod.invert_g_enable else 0.0
                    inv.inputs[4].default_value = 1.0 if mod.invert_b_enable else 0.0
                    inv.inputs[5].default_value = 1.0 if mod.invert_a_enable else 0.0

        elif mod_type == "RGB_TO_INTENSITY":
            if "rgb2i_col" in mod_data:
                _safe_set_prop(mod, "rgb2i_col", mod_data["rgb2i_col"])
            rgb2i = nodes.get(mod.rgb2i) if mod.rgb2i else None
            if rgb2i and "RGB To Intensity Color" in rgb2i.inputs:
                rgb2i.inputs["RGB To Intensity Color"].default_value = mod.rgb2i_col

        elif mod_type == "OVERRIDE_COLOR":
            if "oc_col" in mod_data:
                _safe_set_prop(mod, "oc_col", mod_data["oc_col"])
            if "oc_val" in mod_data:
                _safe_set_prop(mod, "oc_val", mod_data["oc_val"])

        elif mod_type == "COLOR_RAMP":
            if "affect_color" in mod_data:
                _safe_set_prop(mod, "affect_color", mod_data["affect_color"])
            if "affect_alpha" in mod_data:
                _safe_set_prop(mod, "affect_alpha", mod_data["affect_alpha"])
            modifier_common.check_modifier_nodes(mod, mod_tree)
            ramp_node = nodes.get(mod.color_ramp) if mod.color_ramp else None
            if ramp_node and ramp_node.type == "VALTORGB":
                deserialize_color_ramp(mod_data.get("color_ramp"), ramp_node.color_ramp)

        elif mod_type == "RGB_CURVE":
            curve_node = nodes.get(mod.rgb_curve) if mod.rgb_curve else None
            if curve_node and curve_node.type == "CURVE_RGB":
                deserialize_curve_mapping(mod_data.get("curve_mapping"), curve_node.mapping)

        elif mod_type == "HUE_SATURATION":
            for k in ("huesat_hue_val", "huesat_saturation_val", "huesat_value_val"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            hs = nodes.get(mod.huesat) if mod.huesat else None
            if hs:
                hs.inputs["Hue"].default_value = mod.huesat_hue_val
                hs.inputs["Saturation"].default_value = mod.huesat_saturation_val
                hs.inputs["Value"].default_value = mod.huesat_value_val

        elif mod_type == "BRIGHT_CONTRAST":
            for k in ("brightness_value", "contrast_value"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            bc = nodes.get(mod.brightcon) if mod.brightcon else None
            if bc:
                bc.inputs["Bright"].default_value = mod.brightness_value
                bc.inputs["Contrast"].default_value = mod.contrast_value

        elif mod_type == "MULTIPLIER":
            for k in ("use_clamp", "multiplier_r_val", "multiplier_g_val", "multiplier_b_val", "multiplier_a_val"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])

        elif mod_type == "MATH":
            for k in ("math_meth", "use_clamp", "affect_alpha", "math_r_val", "math_g_val", "math_b_val", "math_a_val"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            math_node = nodes.get(mod.math) if mod.math else None
            if math_node:
                math_node.inputs[2].default_value = mod.math_r_val
                if channel_type == "VALUE" or len(math_node.inputs) == 4:
                    math_node.inputs[3].default_value = mod.math_a_val
                else:
                    math_node.inputs[3].default_value = mod.math_g_val
                    math_node.inputs[4].default_value = mod.math_b_val
                    math_node.inputs[5].default_value = mod.math_a_val
                if math_node.node_tree:
                    for nname in ("Math.R", "Math.G", "Math.B", "Math.A"):
                        mn = math_node.node_tree.nodes.get(nname)
                        if mn:
                            mn.operation = mod.math_meth
                            mn.use_clamp = mod.use_clamp
                    mix_a = math_node.node_tree.nodes.get("Mix.A")
                    if mix_a:
                        mix_a.mute = not mod.affect_alpha

        # Apply enabled state last so node values are saved into PropertyGroup if disabled.
        if not mod_data.get("enable", True):
            mod.enable = False


def serialize_normalmap_modifier(mod: Any, tree: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "name": mod.name,
        "type": mod.type,
        "enable": bool(mod.enable),
    }
    if mod.type == "INVERT":
        for k in ("invert_r_enable", "invert_g_enable", "invert_b_enable", "invert_a_enable"):
            data[k] = bool(getattr(mod, k))
    elif mod.type == "MATH":
        data["math_meth"] = mod.math_meth
        data["use_clamp"] = bool(mod.use_clamp)
        data["affect_alpha"] = bool(mod.affect_alpha)
        for k in ("math_r_val", "math_g_val", "math_b_val", "math_a_val"):
            data[k] = float(getattr(mod, k))
    return data


def deserialize_normalmap_modifiers(layer: Any, ch: Any, mods_data: List[Dict[str, Any]]) -> None:
    if not mods_data:
        return
    tree = get_tree(layer)
    # CRITICAL: NormalMapModifier.add_new_normalmap_modifier also inserts at index 0.
    for mod_data in reversed(mods_data):
        mod_type = mod_data.get("type", "INVERT")
        NormalMapModifier.add_new_normalmap_modifier(ch, layer, mod_type)
        mod = ch.modifiers_1[0]
        if mod_data.get("name"):
            mod.name = get_unique_name(mod_data["name"], ch.modifiers_1)
        if mod_type == "INVERT":
            for k in ("invert_r_enable", "invert_g_enable", "invert_b_enable", "invert_a_enable"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            inv = tree.nodes.get(mod.invert) if mod.invert else None
            if inv:
                inv.inputs[2].default_value = 1.0 if mod.invert_r_enable else 0.0
                inv.inputs[3].default_value = 1.0 if mod.invert_g_enable else 0.0
                inv.inputs[4].default_value = 1.0 if mod.invert_b_enable else 0.0
                inv.inputs[5].default_value = 1.0 if mod.invert_a_enable else 0.0
        elif mod_type == "MATH":
            for k in ("math_meth", "use_clamp", "affect_alpha", "math_r_val", "math_g_val", "math_b_val", "math_a_val"):
                if k in mod_data:
                    _safe_set_prop(mod, k, mod_data[k])
            math_node = tree.nodes.get(mod.math) if mod.math else None
            if math_node:
                math_node.inputs[2].default_value = mod.math_r_val
                math_node.inputs[3].default_value = mod.math_g_val
                math_node.inputs[4].default_value = mod.math_b_val
                math_node.inputs[5].default_value = mod.math_a_val
                if math_node.node_tree:
                    for nname in ("Math.R", "Math.G", "Math.B", "Math.A"):
                        mn = math_node.node_tree.nodes.get(nname)
                        if mn:
                            mn.operation = mod.math_meth
                            mn.use_clamp = mod.use_clamp
                    mix_a = math_node.node_tree.nodes.get("Mix.A")
                    if mix_a:
                        mix_a.mute = not mod.affect_alpha
        mod.enable = bool(mod_data.get("enable", True))


def serialize_mask_modifier(mod: Any, mask_tree: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "name": mod.name,
        "type": mod.type,
        "enable": bool(mod.enable),
    }
    if mod.type == "RAMP":
        ramp_node = mask_tree.nodes.get(mod.ramp) if mask_tree and mod.ramp else None
        if ramp_node and ramp_node.type == "VALTORGB":
            data["color_ramp"] = serialize_color_ramp(ramp_node.color_ramp)
    elif mod.type == "CURVE":
        curve_node = mask_tree.nodes.get(mod.curve) if mask_tree and mod.curve else None
        if curve_node and curve_node.type == "CURVE_RGB":
            data["curve_mapping"] = serialize_curve_mapping(curve_node.mapping)
    return data


def deserialize_mask_modifiers(mask: Any, mods_data: List[Dict[str, Any]]) -> None:
    if not mods_data:
        return
    mask_tree = get_mask_tree(mask)
    # MaskModifier.add_new_mask_modifier appends to the end, so preserve forward order.
    for mod_data in mods_data:
        mod_type = mod_data.get("type", "INVERT")
        MaskModifier.add_new_mask_modifier(mask, mod_type)
        mod = mask.modifiers[-1]
        if mod_data.get("name"):
            mod.name = get_unique_name(mod_data["name"], mask.modifiers)
        if mod_type == "RAMP":
            ramp_node = mask_tree.nodes.get(mod.ramp) if mask_tree and mod.ramp else None
            if ramp_node and ramp_node.type == "VALTORGB":
                deserialize_color_ramp(mod_data.get("color_ramp"), ramp_node.color_ramp)
        elif mod_type == "CURVE":
            curve_node = mask_tree.nodes.get(mod.curve) if mask_tree and mod.curve else None
            if curve_node and curve_node.type == "CURVE_RGB":
                deserialize_curve_mapping(mod_data.get("curve_mapping"), curve_node.mapping)
        mod.enable = bool(mod_data.get("enable", True))


# ---------------------------------------------------------------------------
# Layer Channel + Transition Serialization / Deserialization
# ---------------------------------------------------------------------------

def _get_transition_ramp_node(tree: Any, ch: Any) -> Any:
    if not tree:
        return None
    tr_ramp = tree.nodes.get(ch.tr_ramp) if ch.tr_ramp else None
    if tr_ramp and tr_ramp.type == "GROUP" and tr_ramp.node_tree:
        ramp = tr_ramp.node_tree.nodes.get("_RAMP")
        if ramp and ramp.type == "VALTORGB":
            return ramp
    cache_ramp = tree.nodes.get(ch.cache_ramp) if ch.cache_ramp else None
    if cache_ramp and cache_ramp.type == "VALTORGB":
        return cache_ramp
    return None


def _get_transition_falloff_curve_node(tree: Any, ch: Any) -> Any:
    if not tree:
        return None
    tb_falloff = tree.nodes.get(ch.tb_falloff) if ch.tb_falloff else None
    if tb_falloff and tb_falloff.type == "GROUP" and tb_falloff.node_tree:
        curve = tb_falloff.node_tree.nodes.get("_curve")
        if curve and curve.type == "CURVE_RGB":
            return curve
        ori = tb_falloff.node_tree.nodes.get("_original")
        if ori and ori.type == "GROUP" and ori.node_tree:
            curve = ori.node_tree.nodes.get("_curve")
            if curve and curve.type == "CURVE_RGB":
                return curve
    cache_curve = tree.nodes.get(ch.cache_falloff_curve) if ch.cache_falloff_curve else None
    if cache_curve and cache_curve.type == "CURVE_RGB":
        return cache_curve
    return None


def serialize_layer_channel(
    layer: Any,
    ch: Any,
    root_ch: Any,
    asset_ctx: AssetExportContext,
) -> Dict[str, Any]:
    tree = get_tree(layer)
    mod_tree = get_mod_tree(ch)

    ch_data: Dict[str, Any] = {
        "enable": bool(ch.enable),
        "socket_input_name": ch.socket_input_name,
        "socket_input_1_name": ch.socket_input_1_name,
        "swizzle_input_mode": ch.swizzle_input_mode,
        "gamma_space": bool(ch.gamma_space),
        "use_clamp": bool(ch.use_clamp),
        "blend_type": ch.blend_type,
        "height_blend_type": ch.height_blend_type,
        "normal_blend_type": ch.normal_blend_type,
        "normal_space": ch.normal_space,
        "normal_convention": ch.normal_convention,
        "normal_map_base": ch.normal_map_base,
        "intensity_value": float(get_entity_prop_value(ch, "intensity_value", layer=layer)),
        "unpair_alpha": bool(ch.unpair_alpha),
        "write_height": bool(ch.write_height),
        "use_height_as_normal": bool(ch.use_height_as_normal),
        "normal_write_height": bool(ch.normal_write_height),
        "bump_distance": float(get_entity_prop_value(ch, "bump_distance", layer=layer)),
        "bump_midlevel": float(get_entity_prop_value(ch, "bump_midlevel", layer=layer)),
        "bump_smooth_multiplier": float(ch.bump_smooth_multiplier),
        "normal_bump_distance": float(get_entity_prop_value(ch, "normal_bump_distance", layer=layer)),
        "normal_strength": float(get_entity_prop_value(ch, "normal_strength", layer=layer)),
        "vdisp_strength": float(get_entity_prop_value(ch, "vdisp_strength", layer=layer)),
        "vdisp_enable_flip_yz": bool(ch.vdisp_enable_flip_yz),
        "invert_backface_normal": bool(ch.invert_backface_normal),
        "override": bool(ch.override),
        "override_type": ch.override_type,
        "override_color": _to_json_value(get_entity_prop_value(ch, "override_color", layer=layer)),
        "override_value": float(get_entity_prop_value(ch, "override_value", layer=layer)),
        "voronoi_feature": ch.voronoi_feature,
        "modifiers": [
            serialize_ypaint_modifier(m, mod_tree, root_ch.type)
            for m in ch.modifiers
        ],
        "modifiers_1": [
            serialize_normalmap_modifier(m, tree)
            for m in ch.modifiers_1
        ],
    }

    if ch.override and ch.override_type != "DEFAULT":
        ch_source = get_channel_source(ch, layer)
        ch_data["override_source"] = serialize_entity_source(
            ch, ch_source, ch.override_type, asset_ctx, entity_kind="OVERRIDE"
        )

    transitions: Dict[str, Any] = {}
    if ch.enable_transition_bump or ch.show_transition_bump:
        tb_data: Dict[str, Any] = {
            "enable": bool(ch.enable_transition_bump),
            "show": bool(ch.show_transition_bump),
            "value": float(get_entity_prop_value(ch, "transition_bump_value", layer=layer)),
            "second_edge_value": float(get_entity_prop_value(ch, "transition_bump_second_edge_value", layer=layer)),
            "distance": float(get_entity_prop_value(ch, "transition_bump_distance", layer=layer)),
            "chain": int(ch.transition_bump_chain),
            "flip": bool(ch.transition_bump_flip),
            "curved_offset": float(ch.transition_bump_curved_offset),
            "crease": bool(ch.transition_bump_crease),
            "crease_factor": float(get_entity_prop_value(ch, "transition_bump_crease_factor", layer=layer)),
            "crease_power": float(get_entity_prop_value(ch, "transition_bump_crease_power", layer=layer)),
            "fac": float(get_entity_prop_value(ch, "transition_bump_fac", layer=layer)),
            "second_fac": float(get_entity_prop_value(ch, "transition_bump_second_fac", layer=layer)),
            "falloff": bool(ch.transition_bump_falloff),
            "falloff_type": ch.transition_bump_falloff_type,
            "falloff_emulated_curve_fac": float(
                get_entity_prop_value(ch, "transition_bump_falloff_emulated_curve_fac", layer=layer)
            ),
        }
        falloff_curve = _get_transition_falloff_curve_node(tree, ch)
        if falloff_curve:
            tb_data["falloff_curve"] = serialize_curve_mapping(falloff_curve.mapping)
        transitions["bump"] = tb_data

    if ch.enable_transition_ramp or ch.show_transition_ramp:
        tr_data: Dict[str, Any] = {
            "enable": bool(ch.enable_transition_ramp),
            "show": bool(ch.show_transition_ramp),
            "intensity_value": float(get_entity_prop_value(ch, "transition_ramp_intensity_value", layer=layer)),
            "blend_type": ch.transition_ramp_blend_type,
            "intensity_unlink": bool(ch.transition_ramp_intensity_unlink),
        }
        ramp_node = _get_transition_ramp_node(tree, ch)
        if ramp_node:
            tr_data["color_ramp"] = serialize_color_ramp(ramp_node.color_ramp)
        transitions["ramp"] = tr_data

    if ch.enable_transition_ao or ch.show_transition_ao:
        tao_data: Dict[str, Any] = {
            "enable": bool(ch.enable_transition_ao),
            "show": bool(ch.show_transition_ao),
            "power": float(get_entity_prop_value(ch, "transition_ao_power", layer=layer)),
            "intensity": float(get_entity_prop_value(ch, "transition_ao_intensity", layer=layer)),
            "color": _to_json_value(get_entity_prop_value(ch, "transition_ao_color", layer=layer)),
            "inside_intensity": float(get_entity_prop_value(ch, "transition_ao_inside_intensity", layer=layer)),
            "blend_type": ch.transition_ao_blend_type,
            "intensity_unlink": bool(ch.transition_ao_intensity_unlink),
        }
        transitions["ao"] = tao_data

    if transitions:
        ch_data["transitions"] = transitions

    return ch_data


def _apply_override_source(
    layer: Any,
    ch: Any,
    root_ch: Any,
    override_src_data: Dict[str, Any],
    asset_ctx: AssetImportContext,
    warnings: List[str],
    modify_active_object: bool = True,
) -> None:
    ov_type = override_src_data.get("type", "DEFAULT")
    if ov_type == "GENERATOR":
        warnings.append(
            f"Channel override '{root_ch.name}' on layer '{layer.name}' uses custom generator "
            f"'{override_src_data.get('generator_id', 'unknown')}', which is not yet supported."
        )
        ch.override = False
        ch.override_type = "DEFAULT"
        return

    ch.override = True
    ch.override_type = ov_type
    check_override_layer_channel_nodes(root_ch, layer, ch)
    ch_source = get_channel_source(ch, layer)
    if not ch_source:
        return

    if ov_type == "IMAGE":
        img = asset_ctx.get_or_load_image(override_src_data.get("asset_id"), fallback_name=f"{layer.name}_{root_ch.name}")
        if img:
            ch_source.image = img
        _safe_set_prop(ch_source, "interpolation", override_src_data.get("interpolation"))
        _safe_set_prop(ch_source, "extension", override_src_data.get("extension"))
        _safe_set_prop(ch_source, "projection", override_src_data.get("projection"))
    elif ov_type == "VCOL":
        attr_name = override_src_data.get("attribute_name", "")
        ch.override_vcol_name = attr_name
        set_source_vcol_name(ch_source, attr_name)
        if modify_active_object:
            _ensure_vcol_on_active_objects(
                attr_name,
                override_src_data.get("data_type", "BYTE_COLOR"),
                override_src_data.get("domain", "CORNER"),
            )
    elif ov_type in PROCEDURAL_TEXTURE_TYPES:
        if ov_type == "VORONOI":
            _safe_set_prop(ch, "voronoi_feature", override_src_data.get("voronoi_feature"))
        deserialize_procedural_node(override_src_data.get("node"), ch_source)


def deserialize_layer_channel(
    layer: Any,
    ch: Any,
    root_ch: Any,
    ch_data: Dict[str, Any],
    asset_ctx: AssetImportContext,
    warnings: List[str],
    modify_active_object: bool = True,
) -> None:
    tree = get_tree(layer)

    direct_props = (
        "socket_input_name",
        "socket_input_1_name",
        "swizzle_input_mode",
        "gamma_space",
        "use_clamp",
        "blend_type",
        "height_blend_type",
        "normal_blend_type",
        "normal_space",
        "normal_convention",
        "normal_map_base",
        "unpair_alpha",
        "write_height",
        "use_height_as_normal",
        "normal_write_height",
        "bump_smooth_multiplier",
        "vdisp_enable_flip_yz",
        "invert_backface_normal",
        "voronoi_feature",
    )
    for key in direct_props:
        if key in ch_data:
            _safe_set_prop(ch, key, ch_data[key])

    ch.enable = bool(ch_data.get("enable", False))

    socket_props = (
        "intensity_value",
        "override_color",
        "override_value",
        "bump_distance",
        "bump_midlevel",
        "normal_bump_distance",
        "normal_strength",
        "vdisp_strength",
    )
    for key in socket_props:
        if key in ch_data:
            val = ch_data[key]
            try:
                set_entity_prop_value(ch, key, val, layer=layer)
            except Exception:
                _safe_set_prop(ch, key, val)

    # Override source
    if ch_data.get("override"):
        ov_src = ch_data.get("override_source")
        if ov_src and ov_src.get("type", "DEFAULT") != "DEFAULT":
            _apply_override_source(
                layer,
                ch,
                root_ch,
                ov_src,
                asset_ctx,
                warnings,
                modify_active_object=modify_active_object,
            )
        else:
            ch.override = True
            ch.override_type = "DEFAULT"
            check_override_layer_channel_nodes(root_ch, layer, ch)
    else:
        ch.override = False
        ch.override_type = "DEFAULT"

    # Modifiers
    deserialize_ypaint_modifiers(ch, ch_data.get("modifiers") or [], root_ch.type)
    deserialize_normalmap_modifiers(layer, ch, ch_data.get("modifiers_1") or [])

    # Transitions metadata (nodes are synchronized in _apply_layer_transitions_nodes)
    transitions = ch_data.get("transitions") or {}
    tb = transitions.get("bump")
    if tb:
        ch.show_transition_bump = bool(tb.get("show", tb.get("enable", False)))
        ch.enable_transition_bump = bool(tb.get("enable", False))
        _safe_set_prop(ch, "transition_bump_chain", tb.get("chain"))
        _safe_set_prop(ch, "transition_bump_flip", tb.get("flip"))
        _safe_set_prop(ch, "transition_bump_curved_offset", tb.get("curved_offset"))
        _safe_set_prop(ch, "transition_bump_crease", tb.get("crease"))
        _safe_set_prop(ch, "transition_bump_falloff", tb.get("falloff"))
        _safe_set_prop(ch, "transition_bump_falloff_type", tb.get("falloff_type"))
        for src_k, dst_k in (
            ("value", "transition_bump_value"),
            ("second_edge_value", "transition_bump_second_edge_value"),
            ("distance", "transition_bump_distance"),
            ("crease_factor", "transition_bump_crease_factor"),
            ("crease_power", "transition_bump_crease_power"),
            ("fac", "transition_bump_fac"),
            ("second_fac", "transition_bump_second_fac"),
            ("falloff_emulated_curve_fac", "transition_bump_falloff_emulated_curve_fac"),
        ):
            if src_k in tb:
                _safe_set_prop(ch, dst_k, tb[src_k])
        if tb.get("falloff_curve") and tree:
            cache = tree.nodes.get(ch.cache_falloff_curve) if ch.cache_falloff_curve else None
            if not cache:
                cache = check_new_node(tree, ch, "cache_falloff_curve", "ShaderNodeRGBCurve", "Falloff Curve Cache")
            deserialize_curve_mapping(tb["falloff_curve"], cache.mapping)

    tr = transitions.get("ramp")
    if tr:
        ch.show_transition_ramp = bool(tr.get("show", tr.get("enable", False)))
        ch.enable_transition_ramp = bool(tr.get("enable", False))
        _safe_set_prop(ch, "transition_ramp_blend_type", tr.get("blend_type"))
        _safe_set_prop(ch, "transition_ramp_intensity_unlink", tr.get("intensity_unlink"))
        if "intensity_value" in tr:
            _safe_set_prop(ch, "transition_ramp_intensity_value", tr["intensity_value"])
        if tr.get("color_ramp") and tree:
            cache = tree.nodes.get(ch.cache_ramp) if ch.cache_ramp else None
            if not cache:
                cache = check_new_node(tree, ch, "cache_ramp", "ShaderNodeValToRGB", "Ramp Cache")
            deserialize_color_ramp(tr["color_ramp"], cache.color_ramp)

    tao = transitions.get("ao")
    if tao:
        ch.show_transition_ao = bool(tao.get("show", tao.get("enable", False)))
        ch.enable_transition_ao = bool(tao.get("enable", False))
        _safe_set_prop(ch, "transition_ao_blend_type", tao.get("blend_type"))
        _safe_set_prop(ch, "transition_ao_intensity_unlink", tao.get("intensity_unlink"))
        for src_k, dst_k in (
            ("power", "transition_ao_power"),
            ("intensity", "transition_ao_intensity"),
            ("color", "transition_ao_color"),
            ("inside_intensity", "transition_ao_inside_intensity"),
        ):
            if src_k in tao:
                _safe_set_prop(ch, dst_k, tao[src_k])


def _apply_layer_transitions_nodes(layer: Any) -> None:
    """Create and hydrate transition nodes after all layer channels are configured."""
    tree = get_tree(layer)
    if not tree:
        return
    bump_ch = None
    for ch in layer.channels:
        if ch.enable_transition_bump and ch.enable:
            transition_common.check_transition_bump_nodes(layer, tree, ch)
            bump_ch = ch
    for ch in layer.channels:
        if ch.enable_transition_ramp and ch.enable:
            transition_common.check_transition_ramp_nodes(tree, layer, ch)
            tr_ramp = tree.nodes.get(ch.tr_ramp) if ch.tr_ramp else None
            if tr_ramp and tr_ramp.type == "GROUP" and tr_ramp.node_tree:
                ramp = tr_ramp.node_tree.nodes.get("_RAMP")
                cache = tree.nodes.get(ch.cache_ramp) if ch.cache_ramp else None
                if ramp and cache:
                    deserialize_color_ramp(serialize_color_ramp(cache.color_ramp), ramp.color_ramp)
        if ch.enable_transition_ao and ch.enable and bump_ch and bump_ch != ch:
            transition_common.check_transition_ao_nodes(tree, layer, ch, bump_ch=bump_ch)


# ---------------------------------------------------------------------------
# Mask Serialization / Deserialization
# ---------------------------------------------------------------------------

def _serialize_mapping_block(entity: Any) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        "texcoord_type": entity.texcoord_type,
        "uv_name": entity.uv_name,
        "projection_blend": float(getattr(entity, "projection_blend", 0.0)),
        "translation": [float(v) for v in entity.translation],
        "rotation": [float(v) for v in entity.rotation],
        "scale": [float(v) for v in entity.scale],
        "enable_uniform_scale": bool(entity.enable_uniform_scale),
        "uniform_scale_value": float(entity.uniform_scale_value),
        "enable_blur_vector": bool(entity.enable_blur_vector),
        "blur_vector_factor": float(entity.blur_vector_factor),
    }
    if entity.texcoord_type == "Decal":
        block["decal"] = {
            "decal_projection_type": getattr(entity, "decal_projection_type", "FLAT"),
            "decal_scale": [float(v) for v in getattr(entity, "decal_scale", (1.0, 1.0, 1.0))],
        }
    return block


def _apply_mapping_block(
    entity: Any,
    mapping: Dict[str, Any],
    default_uv: str,
    modify_active_object: bool = True,
) -> None:
    if not mapping:
        return
    if "texcoord_type" in mapping:
        _safe_set_prop(entity, "texcoord_type", mapping["texcoord_type"])
    uv_name = mapping.get("uv_name") or default_uv
    if uv_name:
        if modify_active_object:
            obj = bpy.context.object if hasattr(bpy.context, "object") else None
            if obj and obj.type == "MESH" and hasattr(obj.data, "uv_layers"):
                if uv_name not in obj.data.uv_layers:
                    uv_name = default_uv
        _safe_set_prop(entity, "uv_name", uv_name)
    for k in (
        "projection_blend",
        "translation",
        "rotation",
        "scale",
        "enable_uniform_scale",
        "uniform_scale_value",
        "enable_blur_vector",
        "blur_vector_factor",
    ):
        if k in mapping:
            _safe_set_prop(entity, k, mapping[k])
    decal = mapping.get("decal")
    if decal:
        _safe_set_prop(entity, "decal_projection_type", decal.get("decal_projection_type", "FLAT"))
        _safe_set_prop(entity, "decal_scale", decal.get("decal_scale", [1.0, 1.0, 1.0]))


def serialize_mask(layer: Any, mask: Any, yp: Any, asset_ctx: AssetExportContext) -> Dict[str, Any]:
    mask_source = get_mask_source(mask)
    mask_tree = get_mask_tree(mask)

    ch_map: Dict[str, Dict[str, bool]] = {}
    for idx, mc in enumerate(mask.channels):
        if idx < len(yp.channels):
            ch_map[yp.channels[idx].name] = {"enable": bool(mc.enable)}

    return {
        "name": mask.name,
        "enable": bool(mask.enable),
        "blend_type": mask.blend_type,
        "intensity_value": float(get_entity_prop_value(mask, "intensity_value", layer=layer)),
        "socket_input_name": mask.socket_input_name,
        "swizzle_input_mode": mask.swizzle_input_mode,
        "mapping": _serialize_mapping_block(mask),
        "source": serialize_entity_source(mask, mask_source, mask.type, asset_ctx, entity_kind="MASK"),
        "modifiers": [serialize_mask_modifier(m, mask_tree) for m in mask.modifiers],
        "channels": ch_map,
    }


def deserialize_mask(
    layer: Any,
    mask_data: Dict[str, Any],
    ch_map: Dict[str, str],
    yp: Any,
    asset_ctx: AssetImportContext,
    default_uv: str,
    warnings: List[str],
    set_new_decal_position: bool = True,
    modify_active_object: bool = True,
) -> Any:
    src_data = mask_data.get("source") or {"type": "NOISE"}
    mask_type = src_data.get("type", "NOISE")

    if mask_type == "GENERATOR":
        warnings.append(
            f"Mask '{mask_data.get('name', 'Mask')}' on layer '{layer.name}' uses custom generator "
            f"'{src_data.get('generator_id', 'unknown')}', which is not yet supported; falling back to disabled Noise mask."
        )
        mask_type = "NOISE"
        src_data = {"type": "NOISE"}
        mask_data = dict(mask_data)
        mask_data["enable"] = False

    mapping = mask_data.get("mapping") or {}
    texcoord_type = mapping.get("texcoord_type", "UV")
    uv_name = mapping.get("uv_name") or default_uv
    if modify_active_object:
        obj = bpy.context.object if hasattr(bpy.context, "object") else None
        if obj and obj.type == "MESH" and hasattr(obj.data, "uv_layers"):
            if uv_name not in obj.data.uv_layers:
                uv_name = default_uv

    image = None
    vcol_name = ""
    if mask_type == "IMAGE":
        image = asset_ctx.get_or_load_image(
            src_data.get("asset_id"),
            fallback_name=mask_data.get("name", "Imported Mask"),
        )
    elif mask_type == "VCOL":
        vcol_name = src_data.get("attribute_name", "")
        if modify_active_object:
            _ensure_vcol_on_active_objects(
                vcol_name,
                src_data.get("data_type", "BYTE_COLOR"),
                src_data.get("domain", "CORNER"),
            )

    mask = mask_common.add_new_mask(
        layer=layer,
        name=mask_data.get("name", "Mask"),
        mask_type=mask_type,
        texcoord_type=texcoord_type,
        uv_name=uv_name,
        image=image,
        vcol_name=vcol_name,
        object_index=int(src_data.get("object_index", 0)),
        blend_type=mask_data.get("blend_type", "MULTIPLY"),
        hemi_space=src_data.get("hemi_space", "WORLD"),
        hemi_use_prev_normal=bool(src_data.get("hemi_use_prev_normal", False)),
        color_id=tuple(src_data.get("color_id", (1.0, 0.0, 1.0))[:3]),
        edge_detect_radius=float(src_data.get("edge_detect_radius", 0.05)),
        edge_detect_method=src_data.get("edge_detect_method", "CROSS"),
        modifier_type=src_data.get("modifier_type", "INVERT"),
        interpolation=src_data.get("interpolation", "Linear"),
        ao_distance=float(src_data.get("ao_distance", 1.0)),
        socket_input_name=mask_data.get("socket_input_name", "Color"),
    )

    _safe_set_prop(mask, "swizzle_input_mode", mask_data.get("swizzle_input_mode", "RGB"))
    _apply_mapping_block(mask, mapping, default_uv, modify_active_object=modify_active_object)

    mask_source = get_mask_source(mask)
    if mask_type == "IMAGE" and mask_source:
        _safe_set_prop(mask_source, "interpolation", src_data.get("interpolation"))
        _safe_set_prop(mask_source, "extension", src_data.get("extension"))
        _safe_set_prop(mask_source, "projection", src_data.get("projection"))
    elif mask_type == "HEMI" and mask_source:
        _safe_set_prop(mask, "hemi_vector", src_data.get("hemi_vector", [0.0, 0.0, 1.0]))
        _safe_set_prop(mask, "hemi_camera_ray_mask", src_data.get("hemi_camera_ray_mask", False))
        load_hemi_props(mask, mask_source)
    elif mask_type == "MODIFIER" and mask_source:
        if mask.modifier_type == "RAMP" and mask_source.type == "VALTORGB":
            deserialize_color_ramp(src_data.get("color_ramp"), mask_source.color_ramp)
        elif mask.modifier_type == "CURVE" and mask_source.type == "CURVE_RGB":
            deserialize_curve_mapping(src_data.get("curve_mapping"), mask_source.mapping)
    elif mask_type in PROCEDURAL_TEXTURE_TYPES and mask_source:
        if mask_type == "VORONOI":
            _safe_set_prop(mask, "voronoi_feature", src_data.get("voronoi_feature"))
        deserialize_procedural_node(src_data.get("node"), mask_source)

    if "intensity_value" in mask_data:
        try:
            set_entity_prop_value(mask, "intensity_value", float(mask_data["intensity_value"]), layer=layer)
        except Exception:
            _safe_set_prop(mask, "intensity_value", float(mask_data["intensity_value"]))

    deserialize_mask_modifiers(mask, mask_data.get("modifiers") or [])

    # Channel mask enables mapped by channel name.
    exported_mch = mask_data.get("channels") or {}
    for exp_ch_name, mch_data in exported_mch.items():
        tgt_ch_name = ch_map.get(exp_ch_name)
        if not tgt_ch_name:
            continue
        tgt_idx = next((i for i, rc in enumerate(yp.channels) if rc.name == tgt_ch_name), -1)
        if 0 <= tgt_idx < len(mask.channels):
            mask.channels[tgt_idx].enable = bool(mch_data.get("enable", True))

    if mask.texcoord_type == "Decal":
        Decal.check_entity_decal_nodes(mask)
        if set_new_decal_position:
            decal_obj = Decal.get_decal_object(mask)
            if decal_obj:
                decal_obj.location = bpy.context.scene.cursor.location.copy()

    mask.enable = bool(mask_data.get("enable", True))
    return mask


# ---------------------------------------------------------------------------
# Layer Serialization / Package Export & Import
# ---------------------------------------------------------------------------

def serialize_layer(layer: Any, yp: Any, asset_ctx: AssetExportContext) -> Dict[str, Any]:
    source = get_layer_source(layer)
    mod_tree = get_mod_tree(layer)

    channels_dict: Dict[str, Dict[str, Any]] = {}
    for idx, ch in enumerate(layer.channels):
        if idx < len(yp.channels):
            root_ch = yp.channels[idx]
            channels_dict[root_ch.name] = serialize_layer_channel(layer, ch, root_ch, asset_ctx)

    data: Dict[str, Any] = {
        "name": layer.name,
        "type": layer.type,
        "enable": bool(layer.enable),
        "intensity_value": float(get_entity_prop_value(layer, "intensity_value", layer=layer)),
        "color_shortcut": bool(layer.color_shortcut),
        "divide_rgb_by_alpha": bool(layer.divide_rgb_by_alpha),
        "mapping": _serialize_mapping_block(layer),
        "source": serialize_entity_source(layer, source, layer.type, asset_ctx, entity_kind="LAYER"),
        "modifiers": [serialize_ypaint_modifier(m, mod_tree, "RGB") for m in layer.modifiers],
        "channels": channels_dict,
        "masks": [serialize_mask(layer, m, yp, asset_ctx) for m in layer.masks],
    }
    if layer.type == "GROUP":
        data["children"] = []
    return data


def _serialize_channel_descriptors(
    yp: Any,
    yp_node: Any = None,
    include_material_details: bool = False,
) -> List[Dict[str, Any]]:
    descs: List[Dict[str, Any]] = []
    for ch in yp.channels:
        desc: Dict[str, Any] = {
            "name": ch.name,
            "type": ch.type,
            "special_type": ch.special_type,
            "colorspace": getattr(ch, "colorspace", "LINEAR"),
            "use_clamp": bool(ch.use_clamp),
            "enable_smooth_bump": bool(ch.enable_smooth_bump),
        }
        if include_material_details:
            for prop_name in _ROOT_CHANNEL_MATERIAL_PROPS:
                if hasattr(ch, prop_name):
                    val = _to_json_value(getattr(ch, prop_name))
                    if val is not None:
                        desc[prop_name] = val
            desc["bake_target_name"] = getattr(ch, "bake_target_name", "")
            desc["modifiers"] = [
                serialize_ypaint_modifier(m, yp.id_data, ch.type)
                for m in ch.modifiers
            ]
            if yp_node is not None:
                ch_inp = yp_node.inputs.get(ch.name)
                if ch_inp is not None and hasattr(ch_inp, "default_value"):
                    desc["input_default_value"] = _to_json_value(ch_inp.default_value)
                mid_inp = yp_node.inputs.get(ch.name + io_suffix["MIDLEVEL"])
                if mid_inp is not None and hasattr(mid_inp, "default_value"):
                    desc["midlevel_default_value"] = float(mid_inp.default_value)
                scale_inp = yp_node.inputs.get(ch.name + io_suffix["SCALE"])
                if scale_inp is not None and hasattr(scale_inp, "default_value"):
                    desc["scale_default_value"] = float(scale_inp.default_value)
        descs.append(desc)
    return descs


# ---------------------------------------------------------------------------
# Material Settings, Bake Targets, Shader Wiring & Preview Helpers
# ---------------------------------------------------------------------------

def _serialize_material_settings(mat: Any) -> Dict[str, Any]:
    settings: Dict[str, Any] = {}
    for prop_name in _MATERIAL_SETTINGS_PROPS:
        if hasattr(mat, prop_name):
            val = _to_json_value(getattr(mat, prop_name))
            if val is not None:
                settings[prop_name] = val
    return settings


def _apply_material_settings(mat: Any, settings: Optional[Dict[str, Any]]) -> None:
    if not mat or not settings:
        return
    for prop_name, val in settings.items():
        if prop_name in _MATERIAL_SETTINGS_PROPS:
            _safe_set_prop(mat, prop_name, val)


def _serialize_yp_settings(yp: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    for prop_name in _YP_MATERIAL_PROPS:
        if hasattr(yp, prop_name):
            val = _to_json_value(getattr(yp, prop_name))
            if val is not None:
                data[prop_name] = val
    return data


def _apply_yp_settings(yp: Any, yp_data: Optional[Dict[str, Any]]) -> None:
    if not yp or not yp_data:
        return
    for prop_name, val in yp_data.items():
        if prop_name in _YP_MATERIAL_PROPS:
            _safe_set_prop(yp, prop_name, val)


def _serialize_bake_target_global_settings(yp: Any) -> Dict[str, Any]:
    gs = getattr(yp, "bake_target_global_settings", None)
    if gs is None:
        return {}
    data: Dict[str, Any] = {}
    for prop_name in _BAKE_TARGET_SHARED_PROPS + _BAKE_TARGET_GLOBAL_EXTRA_PROPS:
        if hasattr(gs, prop_name):
            val = _to_json_value(getattr(gs, prop_name))
            if val is not None:
                data[prop_name] = val
    if hasattr(gs, "uv_map"):
        data["uv_map"] = gs.uv_map
    return data


def _deserialize_bake_target_global_settings(
    yp: Any,
    settings_data: Optional[Dict[str, Any]],
    default_uv: str,
) -> None:
    gs = getattr(yp, "bake_target_global_settings", None)
    if gs is None:
        return
    if settings_data:
        for prop_name, val in settings_data.items():
            if prop_name in _BAKE_TARGET_SHARED_PROPS or prop_name in _BAKE_TARGET_GLOBAL_EXTRA_PROPS:
                _safe_set_prop(gs, prop_name, val)
        uv_map = settings_data.get("uv_map") or default_uv
    else:
        uv_map = default_uv
    if uv_map:
        _safe_set_prop(gs, "uv_map", uv_map)


def _serialize_bake_targets(yp: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for bt in getattr(yp, "bake_targets", ()):
        entry: Dict[str, Any] = {
            "name": bt.name,
            "data_type": getattr(bt, "data_type", "IMAGE"),
            "height_normalize": bool(getattr(bt, "height_normalize", True)),
            "normal_includes_height": bool(getattr(bt, "normal_includes_height", True)),
            "bake_settings": getattr(bt, "bake_settings", "GLOBAL"),
            "uv_map": getattr(bt, "uv_map", ""),
        }
        for prop_name in _BAKE_TARGET_SHARED_PROPS:
            if hasattr(bt, prop_name):
                val = _to_json_value(getattr(bt, prop_name))
                if val is not None:
                    entry[prop_name] = val

        slots: Dict[str, Dict[str, Any]] = {}
        for letter in ("r", "g", "b", "a"):
            btc = getattr(bt, letter, None)
            if btc is None:
                continue
            slots[letter] = {
                "channel_name": getattr(btc, "channel_name", ""),
                "subchannel_index": getattr(btc, "subchannel_index", "0"),
                "default_value": float(getattr(btc, "default_value", 0.0)),
                "normal_type": getattr(btc, "normal_type", "COMBINED"),
                "invert_value": bool(getattr(btc, "invert_value", False)),
            }
        entry["slots"] = slots
        result.append(entry)
    return result


def _deserialize_bake_targets(
    yp: Any,
    bt_list: Optional[List[Dict[str, Any]]],
    default_uv: str,
) -> Dict[str, str]:
    """Recreate bake targets and return `{exported_name: created_name}`."""
    bt_map: Dict[str, str] = {}
    if not bt_list:
        return bt_map

    for bt_data in bt_list:
        exp_name = bt_data.get("name", "Bake Target")
        bt = yp.bake_targets.add()
        new_name = get_unique_name(exp_name, yp.bake_targets)
        bt.name = new_name
        bt.original_name = new_name
        bt_map[exp_name] = new_name

        _safe_set_prop(bt, "data_type", bt_data.get("data_type", "IMAGE"))
        _safe_set_prop(bt, "height_normalize", bt_data.get("height_normalize", True))
        _safe_set_prop(bt, "normal_includes_height", bt_data.get("normal_includes_height", True))
        _safe_set_prop(bt, "bake_settings", bt_data.get("bake_settings", "GLOBAL"))
        uv_map = bt_data.get("uv_map") or default_uv
        if uv_map:
            _safe_set_prop(bt, "uv_map", uv_map)

        for prop_name in _BAKE_TARGET_SHARED_PROPS:
            if prop_name in bt_data:
                _safe_set_prop(bt, prop_name, bt_data[prop_name])

        slots = bt_data.get("slots") or {}
        for letter in ("r", "g", "b", "a"):
            slot_data = slots.get(letter)
            btc = getattr(bt, letter, None)
            if not slot_data or btc is None:
                continue
            _safe_set_prop(btc, "channel_name", slot_data.get("channel_name", ""))
            _safe_set_prop(btc, "subchannel_index", slot_data.get("subchannel_index", "0"))
            _safe_set_prop(btc, "default_value", slot_data.get("default_value", 0.0))
            _safe_set_prop(btc, "normal_type", slot_data.get("normal_type", "COMBINED"))
            _safe_set_prop(btc, "invert_value", slot_data.get("invert_value", False))

    return bt_map


def _is_ao_multiply_node(node: Any) -> bool:
    if not node:
        return False
    if node.type == "MIX" and getattr(node, "data_type", "RGBA") == "RGBA":
        return getattr(node, "blend_type", "") == "MULTIPLY"
    if node.type == "MIX_RGB":
        return getattr(node, "blend_type", "") == "MULTIPLY"
    return False


def _is_alpha_mix_shader(node: Any) -> bool:
    if not node or node.type != "MIX_SHADER":
        return False
    if len(node.inputs) < 2:
        return False
    return any(l.from_node.type == "BSDF_TRANSPARENT" for l in node.inputs[1].links)


def _serialize_disp_node_props(disp_node: Any) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    if not disp_node:
        return props
    if hasattr(disp_node, "space"):
        props["space"] = disp_node.space
    mid_inp = disp_node.inputs.get("Midlevel")
    if mid_inp is not None and not mid_inp.is_linked:
        props["midlevel"] = float(mid_inp.default_value)
    scale_inp = disp_node.inputs.get("Scale")
    if scale_inp is not None and not scale_inp.is_linked:
        props["scale"] = float(scale_inp.default_value)
    return props


def _serialize_material_shader(mat: Any, yp_node: Any, yp: Any) -> Dict[str, Any]:
    output = get_material_output(mat)
    main_bsdf = None
    if output:
        main_bsdf = get_closest_bsdf_backward(output, ["BSDF_PRINCIPLED", "BSDF_DIFFUSE", "EMISSION"])
        if main_bsdf is None:
            main_bsdf = get_closest_bsdf_backward(output)

    if main_bsdf is not None:
        node_info = serialize_procedural_node(main_bsdf)
        shader_data: Dict[str, Any] = {
            "type": main_bsdf.type,
            "bl_idname": node_info["bl_idname"],
            "properties": node_info["properties"],
            "inputs": node_info["inputs"],
            "connections": [],
        }
    else:
        shader_data = {
            "type": "BSDF_PRINCIPLED",
            "bl_idname": "ShaderNodeBsdfPrincipled",
            "properties": {},
            "inputs": {},
            "connections": [],
        }

    connections: List[Dict[str, Any]] = shader_data["connections"]
    handled_ao_channels = set()

    # Build quick lookup from output socket name -> root channel.
    ch_by_name = {ch.name: ch for ch in yp.channels}

    # Pass 1: detect AO Multiply nodes so color + AO merge into a single structured entry.
    for ch in yp.channels:
        outp = yp_node.outputs.get(ch.name)
        if not outp:
            continue
        for link in outp.links:
            to_node = link.to_node
            if not _is_ao_multiply_node(to_node):
                continue
            mixcol0, mixcol1, mixout = get_mix_color_indices(to_node)
            if link.to_socket != to_node.inputs[mixcol0]:
                continue
            ao_ch_name = ""
            if to_node.inputs[mixcol1].links:
                ao_link = to_node.inputs[mixcol1].links[0]
                if ao_link.from_node == yp_node and ao_link.from_socket.name in ch_by_name:
                    ao_ch_name = ao_link.from_socket.name
            for out_link in to_node.outputs[mixout].links:
                if main_bsdf and out_link.to_node == main_bsdf:
                    conn: Dict[str, Any] = {
                        "channel": ch.name,
                        "target": "SHADER_INPUT",
                        "socket": out_link.to_socket.name,
                        "via": "AO_MULTIPLY",
                        "ao_channel": ao_ch_name,
                        "ao_factor": float(to_node.inputs[0].default_value),
                    }
                    connections.append(conn)
                    if ao_ch_name:
                        handled_ao_channels.add(ao_ch_name)

    # Pass 2: record all remaining direct/displacement/alpha/output links.
    for ch in yp.channels:
        outp = yp_node.outputs.get(ch.name)
        if not outp:
            continue
        for link in outp.links:
            to_node = link.to_node
            to_sock = link.to_socket

            if ch.name in handled_ao_channels and _is_ao_multiply_node(to_node):
                continue

            if main_bsdf and to_node == main_bsdf:
                if ch.special_type == "ALPHA" and to_sock.name == "Alpha":
                    connections.append({"channel": ch.name, "target": "ALPHA"})
                else:
                    connections.append({
                        "channel": ch.name,
                        "target": "SHADER_INPUT",
                        "socket": to_sock.name,
                    })
            elif _is_alpha_mix_shader(to_node) and to_sock == to_node.inputs[0]:
                connections.append({"channel": ch.name, "target": "ALPHA"})
            elif channel_common.is_node_a_displacement(to_node, is_vector_disp=False):
                disp_conn = {"channel": ch.name, "target": "DISPLACEMENT"}
                disp_conn.update(_serialize_disp_node_props(to_node))
                connections.append(disp_conn)
            elif channel_common.is_node_a_displacement(to_node, is_vector_disp=True):
                vdisp_conn = {"channel": ch.name, "target": "VECTOR_DISPLACEMENT"}
                vdisp_conn.update(_serialize_disp_node_props(to_node))
                connections.append(vdisp_conn)
            elif output and to_node == output:
                connections.append({
                    "channel": ch.name,
                    "target": "MATERIAL_OUTPUT",
                    "socket": to_sock.name,
                })

    return shader_data


def _create_main_bsdf_node(nodes: Any, shader_data: Dict[str, Any], warnings: List[str]) -> Any:
    shader_type = shader_data.get("type", "BSDF_PRINCIPLED")
    bl_idname = shader_data.get("bl_idname", "")

    if shader_type == "BSDF_PRINCIPLED":
        if not is_bl_newer_than(2, 79):
            bsdf = nodes.new("ShaderNodeGroup")
            bsdf.node_tree = get_node_tree_lib(lib.BL278_BSDF)
            return bsdf
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        if "Subsurface Radius" in bsdf.inputs:
            bsdf.inputs["Subsurface Radius"].default_value = (1.0, 0.2, 0.1)
        if "Subsurface Color" in bsdf.inputs:
            bsdf.inputs["Subsurface Color"].default_value = (0.8, 0.8, 0.8, 1.0)
        return bsdf
    if shader_type == "BSDF_DIFFUSE":
        return nodes.new("ShaderNodeBsdfDiffuse")
    if shader_type == "EMISSION":
        return nodes.new("ShaderNodeEmission")

    if bl_idname:
        try:
            return nodes.new(bl_idname)
        except Exception as exc:
            warnings.append(
                f"Shader node {bl_idname!r} could not be created ({exc}); falling back to Principled BSDF."
            )
    else:
        warnings.append(
            f"Unsupported shader type {shader_type!r}; falling back to Principled BSDF."
        )
    return nodes.new("ShaderNodeBsdfPrincipled")


def _apply_shader_inputs_and_props(bsdf_node: Any, shader_data: Dict[str, Any]) -> None:
    for pid, val in (shader_data.get("properties") or {}).items():
        _safe_set_prop(bsdf_node, pid, val)

    available_names = {inp.name for inp in bsdf_node.inputs}
    for sock_name, val in (shader_data.get("inputs") or {}).items():
        resolved = package_format.resolve_shader_socket_name(sock_name, available_names)
        if not resolved:
            continue
        inp = bsdf_node.inputs.get(resolved)
        if inp is None or inp.is_linked or not hasattr(inp, "default_value"):
            continue
        if inp.bl_idname in {"NodeSocketVirtual", "NodeSocketShader"}:
            continue
        _safe_set_prop(inp, "default_value", val)


def _wire_default_shader_connections(mat: Any, yp_node: Any, main_bsdf: Any, yp: Any) -> None:
    links = mat.node_tree.links
    available_names = {inp.name for inp in main_bsdf.inputs}
    color_ch = yp.channels.get("Color")
    if color_ch and color_ch.name in yp_node.outputs and len(main_bsdf.inputs) > 0:
        links.new(yp_node.outputs[color_ch.name], main_bsdf.inputs[0])

    for ch in yp.channels:
        outp = yp_node.outputs.get(ch.name)
        if not outp:
            continue
        if ch.name in ("Metallic", "Roughness", "Normal"):
            resolved = package_format.resolve_shader_socket_name(ch.name, available_names)
            if resolved:
                links.new(outp, main_bsdf.inputs[resolved])
        elif ch.name == "Emission":
            resolved = package_format.resolve_shader_socket_name("Emission Color", available_names)
            if resolved:
                links.new(outp, main_bsdf.inputs[resolved])
        elif ch.special_type == "ALPHA":
            channel_common.do_alpha_setup(mat, yp_node, ch)
        elif ch.special_type == "HEIGHT" and not ch.use_height_as_bump:
            channel_common.do_displacement_node_setup(mat, yp_node, ch, is_vector_disp=False)
        elif ch.special_type == "VDISP":
            channel_common.do_displacement_node_setup(mat, yp_node, ch, is_vector_disp=True)


def _build_material_shader(
    mat: Any,
    yp_node: Any,
    yp: Any,
    shader_data: Optional[Dict[str, Any]],
    warnings: List[str],
) -> Any:
    shader_data = shader_data or {}
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    main_bsdf = _create_main_bsdf_node(nodes, shader_data, warnings)
    mat_out = nodes.new(type="ShaderNodeOutputMaterial")
    mat_out.is_active_output = True

    connections = shader_data.get("connections")
    has_ao_multiply = isinstance(connections, list) and any(
        c.get("via") == "AO_MULTIPLY" for c in connections
    )

    loc = Vector((0.0, 0.0))
    yp_node.location = loc.copy()
    loc.x += 200.0
    if has_ao_multiply:
        loc.x += 200.0
    main_bsdf.location = loc.copy()
    if main_bsdf.type == "BSDF_PRINCIPLED" and is_bl_newer_than(2, 80):
        loc.x += 270.0
    else:
        loc.x += 200.0
    mat_out.location = loc.copy()

    if len(main_bsdf.outputs) > 0 and len(mat_out.inputs) > 0:
        links.new(main_bsdf.outputs[0], mat_out.inputs[0])

    _apply_shader_inputs_and_props(main_bsdf, shader_data)

    if not connections:
        _wire_default_shader_connections(mat, yp_node, main_bsdf, yp)
        return main_bsdf

    available_bsdf_inputs = {inp.name for inp in main_bsdf.inputs}

    # Wire in dependency order: SHADER_INPUT -> ALPHA -> DISPLACEMENT/VDISP -> MATERIAL_OUTPUT.
    shader_input_conns = [c for c in connections if c.get("target") == "SHADER_INPUT"]
    alpha_conns = [c for c in connections if c.get("target") == "ALPHA"]
    disp_conns = [c for c in connections if c.get("target") in ("DISPLACEMENT", "VECTOR_DISPLACEMENT")]
    output_conns = [c for c in connections if c.get("target") == "MATERIAL_OUTPUT"]

    for conn in shader_input_conns:
        ch_name = conn.get("channel", "")
        outp = yp_node.outputs.get(ch_name)
        sock_name = conn.get("socket", "")
        resolved = package_format.resolve_shader_socket_name(sock_name, available_bsdf_inputs)
        if not outp or not resolved:
            continue
        target_inp = main_bsdf.inputs[resolved]

        if conn.get("via") == "AO_MULTIPLY":
            ao_ch_name = conn.get("ao_channel", "")
            ao_outp = yp_node.outputs.get(ao_ch_name) if ao_ch_name else None
            ao_mul = channel_common.create_ao_node(mat, yp_node)
            ao_mixcol0, ao_mixcol1, ao_mixout = get_mix_color_indices(ao_mul)
            if "ao_factor" in conn:
                _safe_set_prop(ao_mul.inputs[0], "default_value", float(conn["ao_factor"]))
            links.new(outp, ao_mul.inputs[ao_mixcol0])
            if ao_outp is not None:
                links.new(ao_outp, ao_mul.inputs[ao_mixcol1])
            links.new(ao_mul.outputs[ao_mixout], target_inp)
        else:
            links.new(outp, target_inp)

    for conn in alpha_conns:
        ch_name = conn.get("channel", "")
        ch = yp.channels.get(ch_name)
        if ch:
            channel_common.do_alpha_setup(mat, yp_node, ch)

    for conn in disp_conns:
        ch_name = conn.get("channel", "")
        ch = yp.channels.get(ch_name)
        if not ch:
            continue
        is_vdisp = conn.get("target") == "VECTOR_DISPLACEMENT"
        disp_node = channel_common.do_displacement_node_setup(mat, yp_node, ch, is_vector_disp=is_vdisp)
        if disp_node:
            if "space" in conn:
                _safe_set_prop(disp_node, "space", conn["space"])
            mid_inp = disp_node.inputs.get("Midlevel")
            if mid_inp is not None and not mid_inp.is_linked and "midlevel" in conn:
                _safe_set_prop(mid_inp, "default_value", float(conn["midlevel"]))
            scale_inp = disp_node.inputs.get("Scale")
            if scale_inp is not None and not scale_inp.is_linked and "scale" in conn:
                _safe_set_prop(scale_inp, "default_value", float(conn["scale"]))

    for conn in output_conns:
        ch_name = conn.get("channel", "")
        outp = yp_node.outputs.get(ch_name)
        sock_name = conn.get("socket", "")
        to_sock = mat_out.inputs.get(sock_name)
        if outp and to_sock:
            links.new(outp, to_sock)

    return main_bsdf


def _aim_object_at(obj: Any, target: Vector) -> None:
    direction = target - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def _save_preview_pixels_to_png(preview: Any) -> Optional[bytes]:
    w, h = int(preview.image_size[0]), int(preview.image_size[1])
    if w < 64 or h < 64:
        return None
    pixels = preview.image_pixels_float
    expected_len = w * h * 4
    if len(pixels) != expected_len:
        return None
    # Skip uninitialized / all-zero previews quickly.
    if not any(pixels[i] > 0.0 for i in range(0, expected_len, 16)):
        return None

    tmp_img = None
    tmp_path = None
    try:
        tmp_img = bpy.data.images.new("__ucup_preview_tmp__", width=w, height=h, alpha=True)
        tmp_img.pixels.foreach_set(pixels)
        fd, tmp_path = tempfile.mkstemp(prefix="ucup_preview_", suffix=".png")
        os.close(fd)
        tmp_img.filepath_raw = tmp_path
        tmp_img.file_format = "PNG"
        tmp_img.save()
        with open(tmp_path, "rb") as fh:
            data = fh.read()
        if data.startswith(_PNG_MAGIC):
            return data
        return None
    finally:
        if tmp_img is not None:
            try:
                bpy.data.images.remove(tmp_img, do_unlink=True)
            except Exception:
                pass
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def render_material_preview_png(mat: Any, size: int = 256) -> Tuple[Optional[bytes], Optional[str]]:
    """Return `(png_bytes, warning)` for a material thumbnail."""
    try:
        # Fast path: reuse Blender's already-rendered material preview when valid.
        preview = getattr(mat, "preview", None)
        if preview is not None:
            try:
                fast_bytes = _save_preview_pixels_to_png(preview)
                if fast_bytes is not None:
                    return fast_bytes, None
            except Exception:
                pass

        # Fallback / headless render path using an isolated temporary scene.
        preview_scene = None
        created_objects: List[Any] = []
        created_meshes: List[Any] = []
        created_cameras: List[Any] = []
        created_lights: List[Any] = []
        created_worlds: List[Any] = []
        tmp_path = None

        try:
            preview_scene = bpy.data.scenes.new("__ucup_preview_scene__")

            # Smooth UV sphere with UVs.
            sphere_mesh = bpy.data.meshes.new("__ucup_preview_sphere_mesh__")
            created_meshes.append(sphere_mesh)
            bm = bmesh.new()
            try:
                bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0, calc_uvs=True)
            except TypeError:
                try:
                    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, diameter=1.0, calc_uvs=True)
                except TypeError:
                    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0)
            for face in bm.faces:
                face.smooth = True
            bm.to_mesh(sphere_mesh)
            bm.free()
            sphere_mesh.materials.append(mat)

            sphere_obj = bpy.data.objects.new("__ucup_preview_sphere__", sphere_mesh)
            created_objects.append(sphere_obj)
            preview_scene.collection.objects.link(sphere_obj)

            origin = Vector((0.0, 0.0, 0.0))

            # Camera.
            cam_data = bpy.data.cameras.new("__ucup_preview_cam_data__")
            cam_data.lens = 50.0
            created_cameras.append(cam_data)
            cam_obj = bpy.data.objects.new("__ucup_preview_cam__", cam_data)
            cam_obj.location = Vector((0.0, -3.0, 0.55))
            _aim_object_at(cam_obj, origin)
            created_objects.append(cam_obj)
            preview_scene.collection.objects.link(cam_obj)
            preview_scene.camera = cam_obj

            # 3-point area lighting.
            light_specs = (
                ("key", Vector((3.0, -3.0, 3.5)), 250.0, 2.5, (1.0, 0.98, 0.95)),
                ("fill", Vector((-3.5, -2.0, 1.5)), 90.0, 3.0, (0.9, 0.95, 1.0)),
                ("rim", Vector((0.0, 3.5, 2.5)), 160.0, 2.5, (1.0, 1.0, 1.0)),
            )
            for label, loc, energy, area_size, color in light_specs:
                ldata = bpy.data.lights.new(f"__ucup_preview_{label}_data__", type="AREA")
                ldata.energy = energy
                ldata.size = area_size
                ldata.color = color
                created_lights.append(ldata)
                lobj = bpy.data.objects.new(f"__ucup_preview_{label}__", ldata)
                lobj.location = loc
                _aim_object_at(lobj, origin)
                created_objects.append(lobj)
                preview_scene.collection.objects.link(lobj)

            # Dark neutral world.
            world = bpy.data.worlds.new("__ucup_preview_world__")
            world.use_nodes = True
            created_worlds.append(world)
            if world.node_tree:
                bg = next((n for n in world.node_tree.nodes if n.type == "BACKGROUND"), None)
                if bg:
                    bg.inputs[0].default_value = (0.08, 0.08, 0.08, 1.0)
                    bg.inputs[1].default_value = 1.0
            preview_scene.world = world

            # Render settings (prefer CPU Cycles for headless reliability).
            rd = preview_scene.render
            if hasattr(preview_scene, "cycles"):
                rd.engine = "CYCLES"
                preview_scene.cycles.device = "CPU"
                preview_scene.cycles.samples = 16
                if hasattr(preview_scene.cycles, "use_denoising"):
                    preview_scene.cycles.use_denoising = False
            elif is_bl_newer_than(4, 2):
                rd.engine = "BLENDER_EEVEE_NEXT"
            else:
                rd.engine = "BLENDER_EEVEE"

            fd, tmp_path = tempfile.mkstemp(prefix="ucup_preview_", suffix=".png")
            os.close(fd)
            rd.resolution_x = size
            rd.resolution_y = size
            rd.resolution_percentage = 100
            rd.film_transparent = True
            rd.image_settings.file_format = "PNG"
            rd.image_settings.color_mode = "RGBA"
            rd.filepath = tmp_path

            bpy.ops.render.render(write_still=True, scene=preview_scene.name)

            with open(tmp_path, "rb") as fh:
                png_bytes = fh.read()
            if not png_bytes.startswith(_PNG_MAGIC):
                return None, "Rendered material preview did not produce a valid PNG."
            return png_bytes, None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if preview_scene is not None:
                try:
                    bpy.data.scenes.remove(preview_scene, do_unlink=True)
                except Exception:
                    pass
            for obj in created_objects:
                try:
                    bpy.data.objects.remove(obj, do_unlink=True)
                except Exception:
                    pass
            for mesh in created_meshes:
                try:
                    bpy.data.meshes.remove(mesh, do_unlink=True)
                except Exception:
                    pass
            for cam in created_cameras:
                try:
                    bpy.data.cameras.remove(cam, do_unlink=True)
                except Exception:
                    pass
            for ldata in created_lights:
                try:
                    bpy.data.lights.remove(ldata, do_unlink=True)
                except Exception:
                    pass
            for world in created_worlds:
                try:
                    bpy.data.worlds.remove(world, do_unlink=True)
                except Exception:
                    pass
    except Exception as exc:
        return None, f"Failed to render material preview: {exc}"


def export_layers_to_package(
    yp: Any,
    filepath: str,
    layer_name: str = "",
    package_name: str = "",
    author: str = "",
    tags: Optional[List[str]] = None,
    license_id: str = "",
    include_baked_textures: bool = True,
    preview_bytes: Optional[bytes] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Export the active layer/group (or all layers) to a `.bmat` archive."""
    if len(yp.layers) == 0:
        raise ValueError("Cannot export: there are no layers in this Ucupaint node.")

    if not filepath.lower().endswith(package_format.PACKAGE_EXTENSION):
        filepath = filepath + package_format.PACKAGE_EXTENSION

    if layer_name:
        root_layer = yp.layers.get(layer_name)
        if not root_layer:
            raise ValueError(f"Layer {layer_name!r} not found.")
        root_idx = get_layer_index_by_name(yp, root_layer.name)
        children, child_ids = get_list_of_all_children_and_child_ids(root_layer)
        selected_pairs = [(root_idx, root_layer)] + list(zip(child_ids, children))
        default_pkg_name = root_layer.name
    else:
        selected_pairs = [(i, l) for i, l in enumerate(yp.layers)]
        default_pkg_name = yp.id_data.name

    with tempfile.TemporaryDirectory(prefix="ucup_export_") as temp_dir:
        asset_ctx = AssetExportContext(temp_dir, include_baked_textures=include_baked_textures)

        flat_entries: List[Tuple[int, int, Dict[str, Any]]] = []
        for orig_idx, layer in selected_pairs:
            layer_dict = serialize_layer(layer, yp, asset_ctx)
            flat_entries.append((orig_idx, int(layer.parent_idx), layer_dict))

        nested_layers = package_format.build_layer_tree(flat_entries)

        data: Dict[str, Any] = {
            "channels": _serialize_channel_descriptors(yp),
            "assets": asset_ctx.assets,
            "layers": nested_layers,
        }

        manifest = package_format.build_manifest(
            kind=package_format.PACKAGE_KIND_LAYER_GROUP,
            name=package_name or default_pkg_name,
            ucupaint_version=get_current_version_str(),
            blender_version=get_current_blender_version_str(),
            author=author,
            license_id=license_id,
            tags=tags,
            preview=package_format.PREVIEW_FILENAME if preview_bytes is not None else None,
        )

        package_format.write_package_zip(
            filepath=filepath,
            manifest=manifest,
            data=data,
            file_paths=asset_ctx.file_paths,
            preview_bytes=preview_bytes,
        )

    return filepath, manifest


def _import_layers_into_yp(
    context: Any,
    yp: Any,
    data: Dict[str, Any],
    extracted_files: Dict[str, str],
    ch_map: Dict[str, str],
    warnings: List[str],
    target_mat: Any = None,
    import_blank_images: bool = False,
    set_new_decal_position: bool = True,
    allow_empty: bool = False,
    modify_active_object: bool = True,
    yp_node: Any = None,
) -> Tuple[List[Any], AssetImportContext]:
    """Internal helper to deserialize a layer tree into `yp`."""
    tree = yp.id_data
    obj = context.object if context else None
    mat = target_mat if target_mat is not None else (obj.active_material if obj else None)

    asset_ctx = AssetImportContext(
        assets_meta=data.get("assets") or {},
        extracted_files=extracted_files,
        import_blank=import_blank_images,
    )

    flattened = package_format.flatten_layer_tree(data.get("layers") or [], base_parent_idx=-1)
    if not flattened:
        if allow_empty:
            return [], asset_ctx
        raise ValueError("Package contains no layers to import.")

    default_uv = get_default_uv_name(obj if modify_active_object else None, yp)
    if not default_uv:
        default_uv = "UVMap"
    if len(yp.layers) > 0:
        active_layer = yp.layers[yp.active_layer_index]
        insert_base_idx = yp.active_layer_index
        base_parent_idx = active_layer.parent_idx
    else:
        insert_base_idx = 0
        base_parent_idx = -1

    parent_dict = get_parent_dict(yp)
    imported_names: List[str] = []
    created_layers_by_pos: List[str] = []

    ori_halt_update = yp.halt_update
    ori_halt_reconnect = yp.halt_reconnect
    yp.halt_update = True
    yp.halt_reconnect = True

    try:
        for pos, (rel_parent, layer_data) in enumerate(flattened):
            src_data = layer_data.get("source") or {"type": layer_data.get("type", "COLOR")}
            layer_type = src_data.get("type", layer_data.get("type", "COLOR"))

            if layer_type == "GENERATOR":
                warnings.append(
                    f"Layer '{layer_data.get('name', 'Layer')}' uses custom generator "
                    f"'{src_data.get('generator_id', 'unknown')}', which is not yet supported; "
                    f"falling back to a disabled Solid Color layer."
                )
                layer_type = "COLOR"
                src_data = {"type": "COLOR", "color": [1.0, 0.0, 1.0, 1.0]}
                layer_data = dict(layer_data)
                layer_data["enable"] = False

            mapping = layer_data.get("mapping") or {}
            texcoord_type = mapping.get("texcoord_type", "UV")
            uv_name = mapping.get("uv_name") or default_uv
            if modify_active_object and obj and obj.type == "MESH" and hasattr(obj.data, "uv_layers"):
                if uv_name not in obj.data.uv_layers:
                    uv_name = default_uv

            image = None
            vcol = None
            solid_color = (1.0, 1.0, 1.0)
            if layer_type == "IMAGE":
                image = asset_ctx.get_or_load_image(
                    src_data.get("asset_id"),
                    fallback_name=layer_data.get("name", "Imported Layer"),
                )
            elif layer_type == "COLOR":
                c = src_data.get("color", [1.0, 1.0, 1.0, 1.0])
                solid_color = (float(c[0]), float(c[1]), float(c[2]))
            elif layer_type == "VCOL":
                attr_name = src_data.get("attribute_name", "")
                if modify_active_object:
                    _ensure_vcol_on_active_objects(
                        attr_name,
                        src_data.get("data_type", "BYTE_COLOR"),
                        src_data.get("domain", "CORNER"),
                    )
                    if obj and obj.type == "MESH" and attr_name:
                        vcol = get_vertex_colors(obj).get(attr_name)

            # Resolve parent index for nested groups.
            if rel_parent == -1:
                designated_parent = base_parent_idx
            else:
                parent_layer_name = created_layers_by_pos[rel_parent]
                designated_parent = get_layer_index_by_name(yp, parent_layer_name)

            layer = layer_common.add_new_layer(
                group_tree=tree,
                layer_name=layer_data.get("name", "Layer"),
                layer_type=layer_type,
                channel_idx=-1,
                blend_type="MIX",
                normal_blend_type="MIX",
                normal_map_type="BUMP_MAP",
                texcoord_type=texcoord_type,
                uv_name=uv_name,
                image=image,
                vcol=vcol,
                solid_color=solid_color,
                hemi_space=src_data.get("hemi_space", "WORLD"),
                hemi_use_prev_normal=bool(src_data.get("hemi_use_prev_normal", False)),
                use_divider_alpha=bool(layer_data.get("divide_rgb_by_alpha", False)),
                interpolation=src_data.get("interpolation", "Linear"),
                edge_detect_radius=float(src_data.get("edge_detect_radius", 0.05)),
                edge_detect_method=src_data.get("edge_detect_method", "CROSS"),
                ao_distance=float(src_data.get("ao_distance", 1.0)),
                enable=bool(layer_data.get("enable", True)),
                use_designated_idx=True,
                designated_index=insert_base_idx + pos,
                designated_parent_idx=designated_parent,
                mat=mat,
            )

            # Keep halt flags on (add_new_layer unsets halt_reconnect).
            yp.halt_update = True
            yp.halt_reconnect = True

            created_layers_by_pos.append(layer.name)
            imported_names.append(layer.name)

            # Layer source node specifics
            layer_source = get_layer_source(layer)
            if layer_type == "IMAGE" and layer_source:
                _safe_set_prop(layer_source, "interpolation", src_data.get("interpolation"))
                _safe_set_prop(layer_source, "extension", src_data.get("extension"))
                _safe_set_prop(layer_source, "projection", src_data.get("projection"))
            elif layer_type == "VCOL" and layer_source and src_data.get("attribute_name"):
                set_source_vcol_name(layer_source, src_data["attribute_name"])
            elif layer_type == "COLOR" and layer_source and layer_source.outputs:
                _safe_set_prop(layer_source.outputs[0], "default_value", src_data.get("color", [1.0, 1.0, 1.0, 1.0]))
            elif layer_type == "HEMI" and layer_source:
                _safe_set_prop(layer, "hemi_vector", src_data.get("hemi_vector", [0.0, 0.0, 1.0]))
                _safe_set_prop(layer, "hemi_camera_ray_mask", src_data.get("hemi_camera_ray_mask", False))
                load_hemi_props(layer, layer_source)
            elif layer_type in PROCEDURAL_TEXTURE_TYPES and layer_source:
                if layer_type == "VORONOI":
                    _safe_set_prop(layer, "voronoi_feature", src_data.get("voronoi_feature"))
                deserialize_procedural_node(src_data.get("node"), layer_source)

            # Layer properties & mapping
            _safe_set_prop(layer, "color_shortcut", layer_data.get("color_shortcut", True))
            _safe_set_prop(layer, "divide_rgb_by_alpha", layer_data.get("divide_rgb_by_alpha", False))
            _apply_mapping_block(layer, mapping, default_uv, modify_active_object=modify_active_object)
            if mat and layer.uv_name:
                check_uvmap_on_other_objects_with_same_mat(mat, layer.uv_name)

            if "intensity_value" in layer_data:
                try:
                    set_entity_prop_value(layer, "intensity_value", float(layer_data["intensity_value"]), layer=layer)
                except Exception:
                    _safe_set_prop(layer, "intensity_value", float(layer_data["intensity_value"]))

            # Layer-level modifiers
            deserialize_ypaint_modifiers(layer, layer_data.get("modifiers") or [], "RGB")

            # Reset channel enables before restoring matched channels.
            for ch in layer.channels:
                ch.enable = False

            exported_layer_channels = layer_data.get("channels") or {}
            for exp_ch_name, ch_data in exported_layer_channels.items():
                tgt_ch_name = ch_map.get(exp_ch_name)
                if not tgt_ch_name:
                    continue
                tgt_idx = next((i for i, rc in enumerate(yp.channels) if rc.name == tgt_ch_name), -1)
                if 0 <= tgt_idx < len(layer.channels):
                    deserialize_layer_channel(
                        layer,
                        layer.channels[tgt_idx],
                        yp.channels[tgt_idx],
                        ch_data,
                        asset_ctx,
                        warnings,
                        modify_active_object=modify_active_object,
                    )

            # Transitions (after all channels are populated)
            _apply_layer_transitions_nodes(layer)

            # Masks
            for mask_data in layer_data.get("masks") or []:
                deserialize_mask(
                    layer,
                    mask_data,
                    ch_map,
                    yp,
                    asset_ctx,
                    default_uv,
                    warnings,
                    set_new_decal_position=set_new_decal_position,
                    modify_active_object=modify_active_object,
                )

            if layer.texcoord_type == "Decal":
                Decal.check_entity_decal_nodes(layer)
                if set_new_decal_position and obj and modify_active_object:
                    decal_obj = Decal.get_decal_object(layer)
                    if decal_obj:
                        decal_obj.location = context.scene.cursor.location.copy()

        # Ensure pre-existing non-imported layers keep valid parent links.
        for lay in yp.layers:
            if lay.name in imported_names:
                continue
            if lay.name in parent_dict:
                lay.parent_idx = get_layer_index_by_name(yp, parent_dict[lay.name])

        # Rebuild IO, connections, and node layouts cleanly once.
        check_uv_nodes(yp)
        for lname in imported_names:
            lay = yp.layers.get(lname)
            if not lay:
                continue
            check_all_layer_channel_io_and_nodes(lay)
            reconnect_layer_nodes(lay)
            rearrange_layer_nodes(lay)

        check_start_end_root_ch_nodes(tree)
        reconnect_yp_nodes(tree)
        rearrange_yp_nodes(tree)
    finally:
        yp.halt_update = ori_halt_update
        yp.halt_reconnect = ori_halt_reconnect

    imported_layers = [yp.layers.get(n) for n in imported_names if yp.layers.get(n)]
    return imported_layers, asset_ctx


def import_layers_from_package(
    context: Any,
    yp: Any,
    filepath: str,
    create_missing_channels: bool = False,
    import_blank_images: bool = False,
    rebake_bakeds: bool = False,
    set_new_decal_position: bool = True,
) -> Tuple[List[Any], List[str]]:
    """Import layers or a layer group from a `.bmat` archive into `yp`."""
    warnings: List[str] = []
    tree = yp.id_data
    obj = context.object
    mat = obj.active_material if obj else None

    with tempfile.TemporaryDirectory(prefix="ucup_import_") as temp_dir:
        manifest, data, extracted_files = package_format.read_package_zip(
            filepath=filepath,
            extract_assets_dir=temp_dir,
        )

        if manifest["kind"] not in (
            package_format.PACKAGE_KIND_LAYER_GROUP,
            package_format.PACKAGE_KIND_MATERIAL,
        ):
            raise ValueError(
                f"Package kind {manifest['kind']!r} cannot be imported as layers."
            )

        exported_channels = data.get("channels") or []
        target_channels = _serialize_channel_descriptors(yp)
        ch_map, unmatched = package_format.match_channels(exported_channels, target_channels)

        if unmatched:
            if create_missing_channels:
                for ech in unmatched:
                    non_color = _canonical_colorspace(ech.get("colorspace", "Non-Color")) == "Non-Color"
                    new_ch = channel_common.create_new_yp_channel(
                        tree,
                        name=ech["name"],
                        channel_type=ech.get("type", "RGB"),
                        non_color=non_color,
                        enable=False,
                        special_type=ech.get("special_type", "NONE"),
                    )
                    if "use_clamp" in ech:
                        _safe_set_prop(new_ch, "use_clamp", ech["use_clamp"])
                    ch_map[ech["name"]] = new_ch.name
            else:
                missing_names = ", ".join(ech["name"] for ech in unmatched)
                warnings.append(f"Skipped unmatched channel(s): {missing_names}")

        imported_layers, asset_ctx = _import_layers_into_yp(
            context=context,
            yp=yp,
            data=data,
            extracted_files=extracted_files,
            ch_map=ch_map,
            warnings=warnings,
            target_mat=mat,
            import_blank_images=import_blank_images,
            set_new_decal_position=set_new_decal_position,
            allow_empty=False,
            modify_active_object=True,
        )

    if imported_layers:
        yp.active_layer_index = get_layer_index(imported_layers[0])
    ListItem.refresh_list_items(yp)

    if rebake_bakeds and asset_ctx.has_baked_assets and is_bl_newer_than(2, 80):
        try:
            imported_ids = [get_layer_index(l) for l in imported_layers]
            bpy.ops.wm.y_rebake_specific_layers(layer_ids=str(imported_ids))
        except Exception as exc:
            warnings.append(f"Failed to rebake imported baked images: {exc}")

    return imported_layers, warnings


def _serialize_baked_maps(
    yp: Any,
    shader_data: Dict[str, Any],
    asset_ctx: AssetExportContext,
) -> List[Dict[str, Any]]:
    """Bundle baked bake-target images and standardized PBR slot metadata."""
    tree = yp.id_data
    ch_to_socket: Dict[str, str] = {}
    for conn in shader_data.get("connections") or []:
        ch_name = conn.get("channel", "")
        target = conn.get("target", "")
        if target == "SHADER_INPUT" and ch_name:
            ch_to_socket[ch_name] = conn.get("socket", "")
            if conn.get("via") == "AO_MULTIPLY" and conn.get("ao_channel"):
                ch_to_socket[conn["ao_channel"]] = "Ambient Occlusion"
        elif target == "ALPHA" and ch_name:
            ch_to_socket[ch_name] = "Alpha"
        elif target == "DISPLACEMENT" and ch_name:
            ch_to_socket[ch_name] = "Displacement"
        elif target == "VECTOR_DISPLACEMENT" and ch_name:
            ch_to_socket[ch_name] = "Vector Displacement"

    baked_maps: List[Dict[str, Any]] = []
    for bt in getattr(yp, "bake_targets", ()):
        if getattr(bt, "data_type", "IMAGE") != "IMAGE":
            continue
        baked_node_name = getattr(bt, "baked_node", "")
        bt_node = tree.nodes.get(baked_node_name) if baked_node_name else None
        if not bt_node or bt_node.type != "TEX_IMAGE" or not bt_node.image:
            continue

        baked_id, rel_files, is_udim, colorspace, alpha_mode, is_float, size = (
            asset_ctx.export_baked_map_image(bt_node.image, bt.name)
        )

        channels_meta: Dict[str, Dict[str, Any]] = {}
        has_normal_rgb = False
        for letter in ("r", "g", "b", "a"):
            btc = getattr(bt, letter, None)
            if btc is None:
                continue
            ch_name = getattr(btc, "channel_name", "")
            root_ch = yp.channels.get(ch_name) if ch_name else None
            special_type = root_ch.special_type if root_ch else "NONE"
            shader_socket = ch_to_socket.get(ch_name, "")
            role = (
                package_format.infer_pbr_channel_role(ch_name, special_type, shader_socket)
                if ch_name
                else "NONE"
            )
            if letter in ("r", "g", "b") and role == "NORMAL":
                has_normal_rgb = True
            channels_meta[letter] = {
                "channel": ch_name,
                "role": role,
                "subchannel": int(getattr(btc, "subchannel_index", "0")),
                "invert": bool(getattr(btc, "invert_value", False)),
                "default": float(getattr(btc, "default_value", 0.0)),
            }

        normal_convention: Optional[str] = None
        if has_normal_rgb:
            g_invert = bool(channels_meta.get("g", {}).get("invert", False))
            normal_convention = "DIRECTX" if g_invert else "OPENGL"

        max_height: Optional[float] = None
        max_node_name = getattr(bt, "max_value_node", "")
        max_node = tree.nodes.get(max_node_name) if max_node_name else None
        if max_node and max_node.outputs:
            try:
                max_height = float(max_node.outputs[0].default_value)
            except Exception:
                max_height = None

        entry: Dict[str, Any] = {
            "id": baked_id,
            "name": bt.name,
            "bake_target_name": bt.name,
            "files": rel_files,
            "is_udim": is_udim,
            "colorspace": colorspace,
            "alpha_mode": alpha_mode,
            "is_float": is_float,
            "size": size,
            "interpolation": getattr(bt_node, "interpolation", getattr(bt, "interpolation", "Linear")),
            "uv_map": BakeTarget.get_bake_target_uv_name(bt),
            "height_normalize": bool(getattr(bt, "height_normalize", True)),
            "normal_includes_height": bool(getattr(bt, "normal_includes_height", True)),
            "normal_convention": normal_convention,
            "max_height": max_height,
            "channels": channels_meta,
        }
        baked_maps.append(entry)

    return baked_maps


def _new_separate_color_node(nodes: Any) -> Any:
    if is_bl_newer_than(3, 3):
        return nodes.new("ShaderNodeSeparateColor")
    return nodes.new("ShaderNodeSeparateRGB")


def _new_combine_color_node(nodes: Any) -> Any:
    if is_bl_newer_than(3, 3):
        return nodes.new("ShaderNodeCombineColor")
    return nodes.new("ShaderNodeCombineRGB")


def _import_material_baked_only(
    context: Any,
    manifest: Dict[str, Any],
    data: Dict[str, Any],
    extracted_files: Dict[str, str],
    material_name: str = "",
    assign_to_active_object: bool = False,
    import_blank_images: bool = False,
) -> Tuple[Any, None, List[str]]:
    """Build a lightweight Blender material wired directly to bundled `baked_maps`."""
    warnings: List[str] = []
    baked_maps = data.get("baked_maps") or []
    if not baked_maps:
        raise ValueError("This .bmat package does not contain baked maps.")

    mat_payload = data.get("material") or {}
    shader_data = mat_payload.get("shader") or {}
    desired_mat_name = (
        material_name.strip()
        if material_name and material_name.strip()
        else (mat_payload.get("name") or manifest.get("name") or "Imported Material")
    )
    new_mat_name = get_unique_name(desired_mat_name, bpy.data.materials)
    mat = bpy.data.materials.new(new_mat_name)
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True

    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    for n in list(nodes):
        nodes.remove(n)

    main_bsdf = _create_main_bsdf_node(nodes, shader_data, warnings)
    main_bsdf.location = (200.0, 0.0)
    mat_out = nodes.new(type="ShaderNodeOutputMaterial")
    mat_out.is_active_output = True
    mat_out.location = (520.0, 0.0)
    if main_bsdf.outputs and mat_out.inputs:
        links.new(main_bsdf.outputs[0], mat_out.inputs[0])

    _apply_shader_inputs_and_props(main_bsdf, shader_data)
    _apply_material_settings(mat, mat_payload.get("settings"))

    asset_ctx = AssetImportContext(
        assets_meta=data.get("assets") or {},
        extracted_files=extracted_files,
        import_blank=import_blank_images,
    )

    sep_cache: Dict[str, Any] = {}
    role_sockets: Dict[str, Any] = {}
    role_meta: Dict[str, Dict[str, Any]] = {}

    def _get_sep_node(tex_node: Any) -> Any:
        sep = sep_cache.get(tex_node.name)
        if sep is None:
            sep = _new_separate_color_node(nodes)
            sep.location = (tex_node.location.x + 280.0, tex_node.location.y)
            links.new(tex_node.outputs["Color"], sep.inputs[0])
            sep_cache[tex_node.name] = sep
        return sep

    def _apply_invert(socket: Any, loc: Tuple[float, float]) -> Any:
        inv = nodes.new("ShaderNodeMath")
        inv.operation = "SUBTRACT"
        inv.inputs[0].default_value = 1.0
        inv.location = loc
        links.new(socket, inv.inputs[1])
        return inv.outputs[0]

    tex_y = 300.0
    for bmap in baked_maps:
        img = asset_ctx.load_baked_map_image(bmap, fallback_name=bmap.get("name", "Baked Map"))
        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.label = bmap.get("name", "Baked Map")
        tex_node.image = img
        _safe_set_prop(tex_node, "interpolation", bmap.get("interpolation", "Linear"))
        tex_node.location = (-480.0, tex_y)
        tex_y -= 300.0

        ch_slots = bmap.get("channels") or {}
        r_slot = ch_slots.get("r") or {}
        g_slot = ch_slots.get("g") or {}
        b_slot = ch_slots.get("b") or {}
        a_slot = ch_slots.get("a") or {}

        # Detect full RGB (non-packed) channel sharing R/G/B.
        is_full_rgb = (
            bool(r_slot.get("channel"))
            and r_slot.get("channel") == g_slot.get("channel") == b_slot.get("channel")
            and int(r_slot.get("subchannel", 0)) == 0
            and int(g_slot.get("subchannel", 1)) == 1
            and int(b_slot.get("subchannel", 2)) == 2
            and not r_slot.get("invert", False)
            and not b_slot.get("invert", False)
            and (
                not g_slot.get("invert", False)
                or r_slot.get("role") == "NORMAL"
            )
        )

        if is_full_rgb:
            role = r_slot.get("role", "OTHER")
            if role not in ("NONE", "OTHER") and role not in role_sockets:
                role_sockets[role] = tex_node.outputs["Color"]
                role_meta[role] = bmap
        else:
            for idx, letter in enumerate(("r", "g", "b")):
                slot = ch_slots.get(letter) or {}
                role = slot.get("role", "NONE")
                if role in ("NONE", "OTHER") or role in role_sockets:
                    continue
                sep = _get_sep_node(tex_node)
                out_sock = sep.outputs[idx]
                if slot.get("invert", False):
                    out_sock = _apply_invert(
                        out_sock,
                        (sep.location.x + 170.0, sep.location.y - idx * 110.0),
                    )
                role_sockets[role] = out_sock
                role_meta[role] = bmap

        a_role = a_slot.get("role", "NONE")
        if a_role not in ("NONE", "OTHER") and a_role not in role_sockets:
            out_sock = tex_node.outputs["Alpha"]
            if a_slot.get("invert", False):
                out_sock = _apply_invert(
                    out_sock,
                    (tex_node.location.x + 280.0, tex_node.location.y - 160.0),
                )
            role_sockets[a_role] = out_sock
            role_meta[a_role] = bmap

    available_bsdf = {inp.name for inp in main_bsdf.inputs}

    # Base Color (+ optional AO multiply).
    color_sock = role_sockets.get("BASE_COLOR")
    ao_sock = role_sockets.get("AO")
    if color_sock and main_bsdf.inputs:
        if ao_sock:
            ao_mul = channel_common.simple_new_mix_node(mat.node_tree)
            ao_mul.blend_type = "MULTIPLY"
            ao_mul.label = get_addon_title() + " AO Multiply"
            ao_mul.inputs[0].default_value = 1.0
            ao_mul.location = (0.0, 220.0)
            mix0, mix1, mix_out = get_mix_color_indices(ao_mul)
            links.new(color_sock, ao_mul.inputs[mix0])
            links.new(ao_sock, ao_mul.inputs[mix1])
            links.new(ao_mul.outputs[mix_out], main_bsdf.inputs[0])
        else:
            links.new(color_sock, main_bsdf.inputs[0])

    # Scalar & emissive PBR sockets.
    for role, target_name in (
        ("METALLIC", "Metallic"),
        ("ROUGHNESS", "Roughness"),
        ("EMISSIVE", "Emission Color"),
        ("SPECULAR", "Specular IOR Level"),
        ("COAT", "Coat Weight"),
    ):
        sock = role_sockets.get(role)
        resolved = package_format.resolve_shader_socket_name(target_name, available_bsdf)
        if sock and resolved:
            links.new(sock, main_bsdf.inputs[resolved])
            if role == "EMISSIVE" and "Emission Strength" in main_bsdf.inputs:
                sinp = main_bsdf.inputs["Emission Strength"]
                if not sinp.is_linked and sinp.default_value == 0.0:
                    sinp.default_value = 1.0

    # Alpha.
    alpha_sock = role_sockets.get("ALPHA")
    if alpha_sock:
        if "Alpha" in main_bsdf.inputs:
            links.new(alpha_sock, main_bsdf.inputs["Alpha"])
        else:
            mix_shader = nodes.new("ShaderNodeMixShader")
            mix_shader.location = (390.0, 0.0)
            transp = nodes.new("ShaderNodeBsdfTransparent")
            transp.location = (200.0, 140.0)
            mat_out.location = (600.0, 0.0)
            links.new(alpha_sock, mix_shader.inputs[0])
            links.new(transp.outputs[0], mix_shader.inputs[1])
            links.new(main_bsdf.outputs[0], mix_shader.inputs[2])
            links.new(mix_shader.outputs[0], mat_out.inputs[0])

    # Normal (flip green if exported as DirectX so Blender renders OpenGL tangent normals).
    normal_sock = role_sockets.get("NORMAL")
    normal_resolved = package_format.resolve_shader_socket_name("Normal", available_bsdf)
    if normal_sock and normal_resolved:
        n_meta = role_meta.get("NORMAL") or {}
        if n_meta.get("normal_convention") == "DIRECTX":
            n_sep = _new_separate_color_node(nodes)
            n_sep.location = (-160.0, -280.0)
            n_inv = _apply_invert(n_sep.outputs[1], (-20.0, -320.0))
            n_comb = _new_combine_color_node(nodes)
            n_comb.location = (110.0, -280.0)
            links.new(normal_sock, n_sep.inputs[0])
            links.new(n_sep.outputs[0], n_comb.inputs[0])
            links.new(n_inv, n_comb.inputs[1])
            links.new(n_sep.outputs[2], n_comb.inputs[2])
            normal_sock = n_comb.outputs[0]

        nmap = nodes.new("ShaderNodeNormalMap")
        nmap.location = (0.0, -240.0)
        if n_meta.get("uv_map"):
            nmap.uv_map = n_meta["uv_map"]
        links.new(normal_sock, nmap.inputs["Color"])
        links.new(nmap.outputs["Normal"], main_bsdf.inputs[normal_resolved])

    # Height displacement (when material uses true displacement rather than bump-only).
    height_sock = role_sockets.get("HEIGHT")
    use_disp = any(c.get("target") == "DISPLACEMENT" for c in (shader_data.get("connections") or []))
    if not use_disp:
        for ch_desc in data.get("channels") or []:
            if ch_desc.get("special_type") == "HEIGHT" and not ch_desc.get("use_height_as_bump", True):
                use_disp = True
                break
    if height_sock and use_disp and "Displacement" in mat_out.inputs:
        h_meta = role_meta.get("HEIGHT") or {}
        disp = nodes.new("ShaderNodeDisplacement")
        disp.location = (300.0, -260.0)
        disp.inputs["Midlevel"].default_value = 0.5 if h_meta.get("height_normalize", True) else 0.0
        max_h = h_meta.get("max_height")
        disp.inputs["Scale"].default_value = float(max_h) if max_h is not None else 1.0
        links.new(height_sock, disp.inputs["Height"])
        links.new(disp.outputs[0], mat_out.inputs["Displacement"])

    # Vector displacement.
    vdisp_sock = role_sockets.get("VDISP")
    if vdisp_sock and "Displacement" in mat_out.inputs and not mat_out.inputs["Displacement"].is_linked:
        vdisp = nodes.new("ShaderNodeVectorDisplacement")
        vdisp.location = (300.0, -340.0)
        vdisp.inputs["Scale"].default_value = 1.0
        links.new(vdisp_sock, vdisp.inputs["Vector"])
        links.new(vdisp.outputs[0], mat_out.inputs["Displacement"])

    obj = context.object if context else None
    if assign_to_active_object and obj and obj.data and hasattr(obj.data, "materials"):
        if len(obj.material_slots) > 0:
            obj.material_slots[obj.active_material_index].material = mat
        else:
            obj.data.materials.append(mat)
    else:
        mat.use_fake_user = True

    return mat, None, warnings


def _restore_baked_maps_into_yp(
    yp: Any,
    baked_maps: List[Dict[str, Any]],
    bt_map: Dict[str, str],
    asset_ctx: AssetImportContext,
    warnings: List[str],
) -> bool:
    """Restore bundled baked maps onto `yp.bake_targets` and enable `yp.use_baked`."""
    tree = yp.id_data
    restored_any = False

    for bmap in baked_maps:
        exp_bt_name = bmap.get("bake_target_name", "")
        mapped_name = bt_map.get(exp_bt_name, exp_bt_name)
        bt = yp.bake_targets.get(mapped_name) or yp.bake_targets.get(bmap.get("name", ""))
        if not bt:
            warnings.append(
                f"Baked map '{bmap.get('name', 'Baked Map')}' could not be matched to a bake target."
            )
            continue

        img = asset_ctx.load_baked_map_image(bmap, fallback_name=bt.name)
        if not img:
            continue
        if hasattr(img, "y_bake_info"):
            img.y_bake_info.is_baked = True
            img.y_bake_info.is_baked_channel = True

        bt_node = check_new_node(tree, bt, "baked_node", "ShaderNodeTexImage")
        bt_node.image = img
        _safe_set_prop(bt_node, "interpolation", bmap.get("interpolation", "Linear"))

        max_height = bmap.get("max_height")
        if max_height is not None:
            max_node = check_new_node(tree, bt, "max_value_node", "ShaderNodeValue")
            max_node.outputs[0].default_value = float(max_height)

        restored_any = True

    if restored_any:
        BakeTarget.check_channel_bake_target_nodes(yp)
        yp.use_baked = True

    return restored_any


def export_material_to_package(
    mat: Any,
    yp_node: Any,
    filepath: str,
    package_name: str = "",
    author: str = "",
    tags: Optional[List[str]] = None,
    license_id: str = "",
    include_baked_textures: bool = True,
    include_baked_maps: bool = True,
    include_preview: bool = True,
) -> Tuple[str, Dict[str, Any], List[str]]:
    """Export a full Ucupaint material (shader, channels, bake targets, layers, baked maps, preview) to `.bmat`."""
    if not mat:
        raise ValueError("Cannot export: no material provided.")
    if not yp_node or not yp_node.node_tree or not yp_node.node_tree.yp.is_ypaint_node:
        raise ValueError("Cannot export: invalid Ucupaint node.")

    yp = yp_node.node_tree.yp
    warnings: List[str] = []

    if not filepath.lower().endswith(package_format.PACKAGE_EXTENSION):
        filepath = filepath + package_format.PACKAGE_EXTENSION

    selected_pairs = [(i, l) for i, l in enumerate(yp.layers)]

    with tempfile.TemporaryDirectory(prefix="ucup_export_") as temp_dir:
        asset_ctx = AssetExportContext(temp_dir, include_baked_textures=include_baked_textures)

        flat_entries: List[Tuple[int, int, Dict[str, Any]]] = []
        for orig_idx, layer in selected_pairs:
            layer_dict = serialize_layer(layer, yp, asset_ctx)
            flat_entries.append((orig_idx, int(layer.parent_idx), layer_dict))

        nested_layers = package_format.build_layer_tree(flat_entries)
        shader_data = _serialize_material_shader(mat, yp_node, yp)

        material_payload: Dict[str, Any] = {
            "name": mat.name,
            "tree_name": yp.id_data.name,
            "settings": _serialize_material_settings(mat),
            "yp": _serialize_yp_settings(yp),
            "shader": shader_data,
            "bake_targets": _serialize_bake_targets(yp),
            "bake_target_global_settings": _serialize_bake_target_global_settings(yp),
        }

        data: Dict[str, Any] = {
            "channels": _serialize_channel_descriptors(yp, yp_node=yp_node, include_material_details=True),
            "assets": asset_ctx.assets,
            "layers": nested_layers,
            "material": material_payload,
        }

        baked_maps: List[Dict[str, Any]] = []
        if include_baked_maps:
            baked_maps = _serialize_baked_maps(yp, shader_data, asset_ctx)
            if baked_maps:
                data["baked_maps"] = baked_maps
            else:
                warnings.append(
                    "Include Baked Maps was enabled, but no baked channel textures were found. "
                    "Bake the Ucupaint node first to bundle baked maps."
                )

        preview_bytes: Optional[bytes] = None
        if include_preview:
            preview_bytes, preview_warn = render_material_preview_png(mat)
            if preview_warn:
                warnings.append(preview_warn)

        manifest = package_format.build_manifest(
            kind=package_format.PACKAGE_KIND_MATERIAL,
            name=package_name or mat.name,
            ucupaint_version=get_current_version_str(),
            blender_version=get_current_blender_version_str(),
            author=author,
            license_id=license_id,
            tags=tags,
            preview=package_format.PREVIEW_FILENAME if preview_bytes is not None else None,
            has_baked_maps=bool(baked_maps),
        )

        package_format.write_package_zip(
            filepath=filepath,
            manifest=manifest,
            data=data,
            file_paths=asset_ctx.file_paths,
            preview_bytes=preview_bytes,
        )

    return filepath, manifest, warnings


def import_material_from_package(
    context: Any,
    filepath: str,
    material_name: str = "",
    assign_to_active_object: bool = False,
    import_blank_images: bool = False,
    rebake_bakeds: bool = False,
    set_new_decal_position: bool = True,
    import_mode: str = IMPORT_MODE_LAYERS,
) -> Tuple[Any, Any, List[str]]:
    """Import a Ucupaint material from a `.bmat` package.

    `import_mode` controls how packages with baked maps are loaded:
      - `"LAYERS"`: load the full editable Ucupaint layer stack only (default).
      - `"BAKED"`: create a lightweight material wired directly to the baked maps.
      - `"BOTH"`: load all Ucupaint layers and restore the baked maps (`yp.use_baked = True`).

    By default the new material is created in `bpy.data.materials` with
    `use_fake_user = True` without modifying or assigning it to the active object.
    """
    if import_mode not in _VALID_IMPORT_MODES:
        raise ValueError(
            f"Unsupported import_mode {import_mode!r} (expected one of {_VALID_IMPORT_MODES})."
        )

    warnings: List[str] = []
    obj = context.object if context else None

    with tempfile.TemporaryDirectory(prefix="ucup_import_") as temp_dir:
        manifest, data, extracted_files = package_format.read_package_zip(
            filepath=filepath,
            extract_assets_dir=temp_dir,
        )

        if manifest["kind"] != package_format.PACKAGE_KIND_MATERIAL:
            raise ValueError(
                f"Package kind {manifest['kind']!r} is not a material package "
                f"(expected {package_format.PACKAGE_KIND_MATERIAL!r})."
            )

        if import_mode == IMPORT_MODE_BAKED:
            return _import_material_baked_only(
                context=context,
                manifest=manifest,
                data=data,
                extracted_files=extracted_files,
                material_name=material_name,
                assign_to_active_object=assign_to_active_object,
                import_blank_images=import_blank_images,
            )

        mat_payload = data.get("material") or {}
        desired_mat_name = (
            material_name.strip()
            if material_name and material_name.strip()
            else (mat_payload.get("name") or manifest.get("name") or "Imported Material")
        )
        new_mat_name = get_unique_name(desired_mat_name, bpy.data.materials)
        mat = bpy.data.materials.new(new_mat_name)
        if hasattr(mat, "use_nodes"):
            mat.use_nodes = True

        # Clear default nodes so we build a clean shader graph.
        for n in list(mat.node_tree.nodes):
            mat.node_tree.nodes.remove(n)

        desired_tree_name = mat_payload.get("tree_name") or (Root.YP_GROUP_PREFIX + mat.name)
        unique_tree_name = get_unique_name(desired_tree_name, bpy.data.node_groups)
        group_tree = Root.create_new_group_tree(mat, unique_tree_name)
        yp = group_tree.yp

        yp_node = mat.node_tree.nodes.new(type="ShaderNodeGroup")
        yp_node.node_tree = group_tree
        yp_node.select = True
        mat.node_tree.nodes.active = yp_node
        mat.yp.active_ypaint_node = yp_node.name

        ori_halt_update = yp.halt_update
        ori_halt_reconnect = yp.halt_reconnect
        yp.halt_update = True
        yp.halt_reconnect = True

        try:
            default_uv = (
                get_default_uv_name(obj, yp)
                if assign_to_active_object and obj and obj.type == "MESH"
                else "UVMap"
            )
            _apply_yp_settings(yp, mat_payload.get("yp"))
            _deserialize_bake_target_global_settings(
                yp, mat_payload.get("bake_target_global_settings"), default_uv
            )

            exported_channels = data.get("channels") or []
            exported_bts = mat_payload.get("bake_targets")
            has_exported_bts = bool(exported_bts)

            ch_map: Dict[str, str] = {}
            for ech in exported_channels:
                exp_name = ech["name"]
                non_color = _canonical_colorspace(ech.get("colorspace", "Non-Color")) == "Non-Color"
                new_ch = channel_common.create_new_yp_channel(
                    group_tree,
                    name=exp_name,
                    channel_type=ech.get("type", "RGB"),
                    non_color=non_color,
                    enable=False,
                    special_type=ech.get("special_type", "NONE"),
                    add_bake_target=not has_exported_bts,
                )
                # create_new_yp_channel resets halt_reconnect internally.
                yp.halt_update = True
                yp.halt_reconnect = True

                ch_name = new_ch.name
                ch_map[exp_name] = ch_name
                new_ch = yp.channels.get(ch_name)

                for prop_name in _ROOT_CHANNEL_MATERIAL_PROPS:
                    if prop_name in ech and hasattr(new_ch, prop_name):
                        if getattr(new_ch, prop_name) != ech[prop_name]:
                            _safe_set_prop(new_ch, prop_name, ech[prop_name])

                if ech.get("modifiers"):
                    deserialize_ypaint_modifiers(new_ch, ech["modifiers"], new_ch.type)

            # Update alpha_pair_name if channel names shifted during creation.
            for ech in exported_channels:
                new_ch = yp.channels.get(ch_map[ech["name"]])
                if new_ch and new_ch.alpha_pair_name in ch_map:
                    mapped_pair = ch_map[new_ch.alpha_pair_name]
                    if new_ch.alpha_pair_name != mapped_pair:
                        new_ch.alpha_pair_name = mapped_pair

            # Recreate bake targets and remap channel references.
            bt_map: Dict[str, str] = {}
            if has_exported_bts:
                bt_map = _deserialize_bake_targets(yp, exported_bts, default_uv)
                for bt in yp.bake_targets:
                    for letter in ("r", "g", "b", "a"):
                        btc = getattr(bt, letter, None)
                        if btc and btc.channel_name in ch_map:
                            btc.channel_name = ch_map[btc.channel_name]
                for ech in exported_channels:
                    new_ch = yp.channels.get(ch_map[ech["name"]])
                    exp_bt_name = ech.get("bake_target_name", "")
                    if new_ch and exp_bt_name in bt_map:
                        new_ch.bake_target_name = bt_map[exp_bt_name]
                BakeTarget.validate_channel_bake_targets(yp)

            # Build group node IO sockets before applying clamp/smooth-bump or wiring the shader.
            check_all_channel_ios(yp, reconnect=False, yp_node=yp_node, do_process_layers=False)
            yp.halt_update = True
            yp.halt_reconnect = True

            # Apply properties whose update callbacks expect TREE_START/TREE_END sockets to exist.
            for ech in exported_channels:
                new_ch = yp.channels.get(ch_map[ech["name"]])
                if not new_ch:
                    continue
                if "use_clamp" in ech and bool(new_ch.use_clamp) != bool(ech["use_clamp"]):
                    _safe_set_prop(new_ch, "use_clamp", ech["use_clamp"])
                if "enable_smooth_bump" in ech and bool(new_ch.enable_smooth_bump) != bool(ech["enable_smooth_bump"]):
                    _safe_set_prop(new_ch, "enable_smooth_bump", ech["enable_smooth_bump"])

            # Restore socket default values on the Ucupaint group node.
            for ech in exported_channels:
                new_ch = yp.channels.get(ch_map[ech["name"]])
                if not new_ch:
                    continue
                ch_inp = yp_node.inputs.get(new_ch.name)
                if "input_default_value" in ech and ch_inp is not None:
                    _safe_set_prop(ch_inp, "default_value", ech["input_default_value"])
                elif ch_inp is not None:
                    channel_common.set_input_default_value(yp_node, new_ch)

                mid_inp = yp_node.inputs.get(new_ch.name + io_suffix["MIDLEVEL"])
                if mid_inp is not None and "midlevel_default_value" in ech:
                    _safe_set_prop(mid_inp, "default_value", float(ech["midlevel_default_value"]))
                scale_inp = yp_node.inputs.get(new_ch.name + io_suffix["SCALE"])
                if scale_inp is not None and "scale_default_value" in ech:
                    _safe_set_prop(scale_inp, "default_value", float(ech["scale_default_value"]))

            # Build shader graph and apply material-level settings.
            _build_material_shader(mat, yp_node, yp, mat_payload.get("shader"), warnings)
            _apply_material_settings(mat, mat_payload.get("settings"))

            # Import layers (empty layer list is allowed for material templates).
            imported_layers, asset_ctx = _import_layers_into_yp(
                context=context,
                yp=yp,
                data=data,
                extracted_files=extracted_files,
                ch_map=ch_map,
                warnings=warnings,
                target_mat=mat,
                import_blank_images=import_blank_images,
                set_new_decal_position=set_new_decal_position,
                allow_empty=True,
                modify_active_object=assign_to_active_object,
                yp_node=yp_node,
            )
            yp.halt_update = True
            yp.halt_reconnect = True

            # Optionally restore bundled baked maps before final IO rebuild.
            if import_mode == IMPORT_MODE_BOTH and data.get("baked_maps"):
                _restore_baked_maps_into_yp(
                    yp=yp,
                    baked_maps=data["baked_maps"],
                    bt_map=bt_map,
                    asset_ctx=asset_ctx,
                    warnings=warnings,
                )

            # Sync linear/modifier nodes and rebuild IO + connections cleanly.
            modifier_common.check_yp_modifier_linear_nodes(yp)
            check_yp_linear_nodes(yp)
            check_uv_nodes(yp)
            check_all_channel_ios(yp, reconnect=True, yp_node=yp_node)
        finally:
            yp.halt_update = ori_halt_update
            yp.halt_reconnect = ori_halt_reconnect

    if imported_layers:
        yp.active_layer_index = get_layer_index(imported_layers[0])
    ListItem.refresh_list_items(yp, repoint_active=bool(imported_layers))

    assigned = False
    if assign_to_active_object and obj and obj.data and hasattr(obj.data, "materials"):
        if len(obj.material_slots) > 0:
            obj.material_slots[obj.active_material_index].material = mat
        else:
            obj.data.materials.append(mat)
        assigned = True
    else:
        mat.use_fake_user = True

    if rebake_bakeds and asset_ctx.has_baked_assets and is_bl_newer_than(2, 80):
        if assigned:
            try:
                imported_ids = [get_layer_index(l) for l in imported_layers]
                bpy.ops.wm.y_rebake_specific_layers(layer_ids=str(imported_ids))
            except Exception as exc:
                warnings.append(f"Failed to rebake imported baked images: {exc}")
        else:
            warnings.append(
                "Skipped rebaking imported baked images because the material is not assigned to the active object."
            )

    return mat, yp_node, warnings


# ---------------------------------------------------------------------------
# Blender Operators
# ---------------------------------------------------------------------------

class YExportLayerPackage(bpy.types.Operator, ExportHelper):
    bl_idname = "wm.y_export_layer_package"
    bl_label = "Export Layer / Group (.bmat)"
    bl_description = "Export active layer, layer group, or all layers as a portable .bmat package"
    bl_options = {"REGISTER"}

    filename_ext = package_format.PACKAGE_EXTENSION
    filter_glob: StringProperty(
        default="*" + package_format.PACKAGE_EXTENSION,
        options={"HIDDEN"},
    )

    export_scope: EnumProperty(
        name="Scope",
        items=(
            ("ACTIVE", "Active Layer / Group", "Export the active layer (and its children if it is a group)"),
            ("ALL", "All Layers", "Export all layers in this Ucupaint node"),
        ),
        default="ACTIVE",
    )

    package_name: StringProperty(
        name="Package Name",
        description="Display name stored in manifest.json (defaults to layer/node name)",
        default="",
    )

    author: StringProperty(
        name="Author",
        description="Optional author name stored in manifest.json",
        default="",
    )

    tags: StringProperty(
        name="Tags",
        description="Optional comma-separated tags stored in manifest.json",
        default="",
    )

    include_baked_textures: BoolProperty(
        name="Include Baked Textures",
        description="Bundle baked image pixels in addition to bake recipes (uncheck for smaller smart packages)",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        group_node = get_active_ypaint_node()
        return group_node is not None and len(group_node.node_tree.yp.layers) > 0

    @classmethod
    def description(cls, context, properties):
        return get_operator_description(cls)

    def invoke(self, context, event):
        node = get_active_ypaint_node()
        yp = node.node_tree.yp
        if self.export_scope == "ACTIVE":
            layer = ListItem.get_active_layer(yp)
            default_name = layer.name if layer else node.node_tree.name
        else:
            default_name = node.node_tree.name

        if not self.package_name:
            self.package_name = default_name
        if not self.filepath:
            self.filepath = _sanitize_filename(default_name) + package_format.PACKAGE_EXTENSION
        return super().invoke(context, event)

    def execute(self, context):
        node = get_active_ypaint_node()
        if not node:
            self.report({"ERROR"}, "No active " + get_addon_title() + " node!")
            return {"CANCELLED"}

        yp = node.node_tree.yp
        layer_name = ""
        if self.export_scope == "ACTIVE":
            layer = ListItem.get_active_layer(yp)
            if not layer:
                self.report({"ERROR"}, "Cannot export a base layer!")
                return {"CANCELLED"}
            layer_name = layer.name

        tag_list = [t.strip() for t in self.tags.split(",") if t.strip()]
        try:
            out_path, _manifest = export_layers_to_package(
                yp=yp,
                filepath=self.filepath,
                layer_name=layer_name,
                package_name=self.package_name,
                author=self.author,
                tags=tag_list,
                include_baked_textures=self.include_baked_textures,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}

        self.report({"INFO"}, f"Exported package to {out_path}")
        return {"FINISHED"}


class YImportLayerPackage(bpy.types.Operator, ImportHelper):
    bl_idname = "wm.y_import_layer_package"
    bl_label = "Import Layer / Group (.bmat)"
    bl_description = "Import layers or a layer group from a .bmat package into the active Ucupaint node"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = package_format.PACKAGE_EXTENSION
    filter_glob: StringProperty(
        default="*" + package_format.PACKAGE_EXTENSION,
        options={"HIDDEN"},
    )

    create_missing_channels: BoolProperty(
        name="Create Missing Channels",
        description="Automatically create channels referenced by the package that do not exist on this node",
        default=False,
    )

    import_blank_images: BoolProperty(
        name="Import Blank Images",
        description="Create blank images instead of loading bundled image pixels",
        default=False,
    )

    rebake_bakeds: BoolProperty(
        name="Rebake Baked Images",
        description="Automatically rebake imported baked maps onto the active object",
        default=False,
    )

    set_new_decal_position: BoolProperty(
        name="Place Decals at 3D Cursor",
        description="Position imported decal empties at the 3D Cursor",
        default=True,
    )

    skip_bank_prompt: BoolProperty(
        name="Skip Bank Prompt",
        default=False,
        options={"HIDDEN"},
    )

    @classmethod
    def poll(cls, context):
        return context.object is not None and get_active_ypaint_node() is not None

    @classmethod
    def description(cls, context, properties):
        return get_operator_description(cls)

    def execute(self, context):
        node = get_active_ypaint_node()
        if not node:
            self.report({"ERROR"}, "No active " + get_addon_title() + " node!")
            return {"CANCELLED"}

        from . import package_bank

        needs_bank_prompt = (
            not self.skip_bank_prompt
            and not package_bank.is_path_inside_bank(
                self.filepath, package_bank.get_bank_directory(create=False)
            )
        )
        if needs_bank_prompt:
            bpy.ops.wm.y_import_layer_bank_choice(
                "INVOKE_DEFAULT",
                filepath=self.filepath,
                create_missing_channels=self.create_missing_channels,
                import_blank_images=self.import_blank_images,
                rebake_bakeds=self.rebake_bakeds,
                set_new_decal_position=self.set_new_decal_position,
            )
            return {"FINISHED"}

        yp = node.node_tree.yp
        try:
            imported_layers, warnings = import_layers_from_package(
                context=context,
                yp=yp,
                filepath=self.filepath,
                create_missing_channels=self.create_missing_channels,
                import_blank_images=self.import_blank_images,
                rebake_bakeds=self.rebake_bakeds,
                set_new_decal_position=self.set_new_decal_position,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Import failed: {exc}")
            return {"CANCELLED"}

        for msg in warnings:
            self.report({"WARNING"}, msg)
        self.report({"INFO"}, f"Imported {len(imported_layers)} layer(s) from {os.path.basename(self.filepath)}")
        return {"FINISHED"}


class YExportMaterialPackage(bpy.types.Operator, ExportHelper):
    bl_idname = "wm.y_export_material_package"
    bl_label = "Export Material (.bmat)"
    bl_description = "Export the active material with its Ucupaint shader, channels, bake targets, layers, and preview as a .bmat package"
    bl_options = {"REGISTER"}

    filename_ext = package_format.PACKAGE_EXTENSION
    filter_glob: StringProperty(
        default="*" + package_format.PACKAGE_EXTENSION,
        options={"HIDDEN"},
    )

    package_name: StringProperty(
        name="Package Name",
        description="Display name stored in manifest.json (defaults to material name)",
        default="",
    )

    author: StringProperty(
        name="Author",
        description="Optional author name stored in manifest.json",
        default="",
    )

    tags: StringProperty(
        name="Tags",
        description="Optional comma-separated tags stored in manifest.json",
        default="",
    )

    license_id: StringProperty(
        name="License",
        description="Optional license identifier stored in manifest.json (e.g. CC0-1.0, CC-BY-4.0)",
        default="",
    )

    include_baked_textures: BoolProperty(
        name="Include Baked Textures",
        description="Bundle baked image pixels in addition to bake recipes",
        default=True,
    )

    include_baked_maps: BoolProperty(
        name="Include Baked Maps",
        description="Bundle baked bake-target channel maps in the .bmat archive (for UE5 / game engines or fast baked import in Blender)",
        default=True,
    )

    include_preview: BoolProperty(
        name="Include Preview Thumbnail",
        description="Render and bundle a preview.png thumbnail inside the package",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        mat = get_active_material()
        node = get_active_ypaint_node()
        return mat is not None and node is not None

    @classmethod
    def description(cls, context, properties):
        return get_operator_description(cls)

    def invoke(self, context, event):
        mat = get_active_material()
        default_name = mat.name if mat else "Material"
        if not self.package_name:
            self.package_name = default_name
        if not self.filepath:
            self.filepath = _sanitize_filename(default_name) + package_format.PACKAGE_EXTENSION
        return super().invoke(context, event)

    def execute(self, context):
        mat = get_active_material()
        node = get_active_ypaint_node()
        if not mat or not node:
            self.report({"ERROR"}, "No active material with " + get_addon_title() + " node!")
            return {"CANCELLED"}

        tag_list = [t.strip() for t in self.tags.split(",") if t.strip()]
        try:
            out_path, _manifest, warnings = export_material_to_package(
                mat=mat,
                yp_node=node,
                filepath=self.filepath,
                package_name=self.package_name,
                author=self.author,
                tags=tag_list,
                license_id=self.license_id,
                include_baked_textures=self.include_baked_textures,
                include_baked_maps=self.include_baked_maps,
                include_preview=self.include_preview,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Material export failed: {exc}")
            return {"CANCELLED"}

        for msg in warnings:
            self.report({"WARNING"}, msg)
        self.report({"INFO"}, f"Exported material package to {out_path}")
        return {"FINISHED"}


class YImportMaterialPackage(bpy.types.Operator, ImportHelper):
    bl_idname = "wm.y_import_material_package"
    bl_label = "Import Material (.bmat)"
    bl_description = "Import a Ucupaint material from a .bmat package into the current blend file"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = package_format.PACKAGE_EXTENSION
    filter_glob: StringProperty(
        default="*" + package_format.PACKAGE_EXTENSION,
        options={"HIDDEN"},
    )

    material_name: StringProperty(
        name="Material Name",
        description="Optional override name for the imported material (defaults to package name)",
        default="",
    )

    assign_to_active_object: BoolProperty(
        name="Assign to Active Object",
        description="Assign the imported material to the active object's material slot (off keeps it available without applying)",
        default=False,
    )

    import_blank_images: BoolProperty(
        name="Import Blank Images",
        description="Create blank images instead of loading bundled image pixels",
        default=False,
    )

    rebake_bakeds: BoolProperty(
        name="Rebake Baked Images",
        description="Automatically rebake imported baked maps (requires assigning to active object)",
        default=False,
    )

    set_new_decal_position: BoolProperty(
        name="Place Decals at 3D Cursor",
        description="Position imported decal empties at the 3D Cursor",
        default=True,
    )

    import_mode: EnumProperty(
        name="Import Mode",
        items=(
            ("ASK", "Ask if Baked Maps Present", "Prompt when the package includes baked maps"),
            ("BAKED", "Baked Maps Only", "Create a lightweight material using only the baked textures"),
            ("LAYERS", "Ucupaint Layers Only", "Load the full editable Ucupaint layer stack"),
            ("BOTH", "Both (Layers + Baked Maps)", "Load all Ucupaint layers and restore the baked maps"),
        ),
        default="ASK",
    )

    skip_bank_prompt: BoolProperty(
        name="Skip Bank Prompt",
        default=False,
        options={"HIDDEN"},
    )

    @classmethod
    def poll(cls, context):
        return True

    @classmethod
    def description(cls, context, properties):
        return get_operator_description(cls)

    def execute(self, context):
        from . import package_bank

        if self.import_mode == "ASK":
            try:
                has_baked = package_format.package_has_baked_maps(self.filepath)
            except Exception as exc:
                traceback.print_exc()
                self.report({"ERROR"}, f"Failed to inspect package: {exc}")
                return {"CANCELLED"}
            needs_bank_prompt = (
                not self.skip_bank_prompt
                and not package_bank.is_path_inside_bank(
                    self.filepath, package_bank.get_bank_directory(create=False)
                )
            )
            if has_baked or needs_bank_prompt:
                bpy.ops.wm.y_import_material_baked_choice(
                    "INVOKE_DEFAULT",
                    filepath=self.filepath,
                    material_name=self.material_name,
                    assign_to_active_object=self.assign_to_active_object,
                    import_blank_images=self.import_blank_images,
                    rebake_bakeds=self.rebake_bakeds,
                    set_new_decal_position=self.set_new_decal_position,
                    show_baked_options=has_baked,
                    show_bank_options=needs_bank_prompt,
                )
                return {"FINISHED"}
            resolved_mode = IMPORT_MODE_LAYERS
        else:
            resolved_mode = self.import_mode

        try:
            mat, _yp_node, warnings = import_material_from_package(
                context=context,
                filepath=self.filepath,
                material_name=self.material_name,
                assign_to_active_object=self.assign_to_active_object,
                import_blank_images=self.import_blank_images,
                rebake_bakeds=self.rebake_bakeds,
                set_new_decal_position=self.set_new_decal_position,
                import_mode=resolved_mode,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Material import failed: {exc}")
            return {"CANCELLED"}

        for msg in warnings:
            self.report({"WARNING"}, msg)
        if self.assign_to_active_object:
            self.report({"INFO"}, f"Imported and assigned material '{mat.name}'")
        else:
            self.report({"INFO"}, f"Imported material '{mat.name}' (available in material list)")
        return {"FINISHED"}


def _bank_folder_items_proxy(self, context):
    from . import package_bank
    return package_bank.get_bank_folder_choice_items(self, context)


class YImportLayerBankChoice(bpy.types.Operator):
    bl_idname = "wm.y_import_layer_bank_choice"
    bl_label = "Import .bmat Layer / Group"
    bl_description = "Optionally save a copy of this .bmat package to your global asset bank"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    filepath: StringProperty(options={"HIDDEN"})
    create_missing_channels: BoolProperty(options={"HIDDEN"}, default=False)
    import_blank_images: BoolProperty(options={"HIDDEN"}, default=False)
    rebake_bakeds: BoolProperty(options={"HIDDEN"}, default=False)
    set_new_decal_position: BoolProperty(options={"HIDDEN"}, default=True)

    save_to_bank: BoolProperty(
        name="Save Copy to Global Bank",
        description="Copy this .bmat file into your global asset bank for reuse in other projects",
        default=False,
    )
    bank_folder: EnumProperty(
        name="Bank Folder",
        description="Folder inside the global bank where the copy will be saved",
        items=_bank_folder_items_proxy,
    )
    new_bank_folder: StringProperty(
        name="New Subfolder",
        description="Subfolder name to create inside the global bank (e.g. Masks or Dirt/EdgeWear)",
        default="",
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.label(text="Save this .bmat file to your Global Asset Bank?", icon="ASSET_MANAGER")
        col.prop(self, "save_to_bank")
        if self.save_to_bank:
            col.prop(self, "bank_folder")
            from . import package_bank
            if self.bank_folder == package_bank.FOLDER_NEW:
                col.prop(self, "new_bank_folder")

    def execute(self, context):
        node = get_active_ypaint_node()
        if not node:
            self.report({"ERROR"}, "No active " + get_addon_title() + " node!")
            return {"CANCELLED"}

        yp = node.node_tree.yp
        try:
            imported_layers, warnings = import_layers_from_package(
                context=context,
                yp=yp,
                filepath=self.filepath,
                create_missing_channels=self.create_missing_channels,
                import_blank_images=self.import_blank_images,
                rebake_bakeds=self.rebake_bakeds,
                set_new_decal_position=self.set_new_decal_position,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Import failed: {exc}")
            return {"CANCELLED"}

        if self.save_to_bank:
            from . import package_bank
            try:
                subfolder = (
                    self.new_bank_folder
                    if self.bank_folder == package_bank.FOLDER_NEW
                    else self.bank_folder
                )
                saved_path = package_bank.save_package_to_bank(
                    self.filepath,
                    package_bank.get_bank_directory(create=True),
                    subfolder=subfolder,
                )
                try:
                    package_bank.sync_bank_to_asset_browser(context=context)
                except Exception:
                    pass
                self.report({"INFO"}, f"Saved copy to bank: {saved_path}")
            except Exception as exc:
                warnings.append(f"Imported successfully, but failed to save copy to bank: {exc}")

        for msg in warnings:
            self.report({"WARNING"}, msg)
        self.report({"INFO"}, f"Imported {len(imported_layers)} layer(s) from {os.path.basename(self.filepath)}")
        return {"FINISHED"}


class YImportMaterialBakedChoice(bpy.types.Operator):
    bl_idname = "wm.y_import_material_baked_choice"
    bl_label = "Import .bmat Material"
    bl_description = "Choose import options and whether to save a copy to the global asset bank"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    filepath: StringProperty(options={"HIDDEN"})
    material_name: StringProperty(options={"HIDDEN"}, default="")
    assign_to_active_object: BoolProperty(options={"HIDDEN"}, default=False)
    import_blank_images: BoolProperty(options={"HIDDEN"}, default=False)
    rebake_bakeds: BoolProperty(options={"HIDDEN"}, default=False)
    set_new_decal_position: BoolProperty(options={"HIDDEN"}, default=True)
    show_baked_options: BoolProperty(options={"HIDDEN"}, default=True)
    show_bank_options: BoolProperty(options={"HIDDEN"}, default=False)

    import_mode: EnumProperty(
        name="Import Option",
        items=(
            ("BAKED", "Use Baked Maps Only", "Create a lightweight Blender material wired directly to the baked textures"),
            ("LAYERS", "Load Ucupaint Layers Only", "Load the full editable Ucupaint layer stack"),
            ("BOTH", "Both (Layers + Baked Maps)", "Load all Ucupaint layers and restore the baked maps"),
        ),
        default="BOTH",
    )

    save_to_bank: BoolProperty(
        name="Save Copy to Global Bank",
        description="Copy this .bmat file into your global asset bank for reuse in other projects",
        default=False,
    )
    bank_folder: EnumProperty(
        name="Bank Folder",
        description="Folder inside the global bank where the copy will be saved",
        items=_bank_folder_items_proxy,
    )
    new_bank_folder: StringProperty(
        name="New Subfolder",
        description="Subfolder name to create inside the global bank (e.g. Metals or Metals/Painted)",
        default="",
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        if self.show_baked_options:
            col = layout.column(align=True)
            col.label(text="This .bmat material contains baked maps.", icon="INFO")
            col.label(text="How would you like to import it?")
            layout.prop(self, "import_mode", expand=True)

        if self.show_bank_options:
            if self.show_baked_options:
                layout.separator()
            box = layout.box()
            box.label(text="Global Asset Bank", icon="ASSET_MANAGER")
            box.prop(self, "save_to_bank")
            if self.save_to_bank:
                box.prop(self, "bank_folder")
                from . import package_bank
                if self.bank_folder == package_bank.FOLDER_NEW:
                    box.prop(self, "new_bank_folder")

    def execute(self, context):
        resolved_mode = self.import_mode if self.show_baked_options else IMPORT_MODE_LAYERS
        try:
            mat, _yp_node, warnings = import_material_from_package(
                context=context,
                filepath=self.filepath,
                material_name=self.material_name,
                assign_to_active_object=self.assign_to_active_object,
                import_blank_images=self.import_blank_images,
                rebake_bakeds=self.rebake_bakeds,
                set_new_decal_position=self.set_new_decal_position,
                import_mode=resolved_mode,
            )
        except Exception as exc:
            traceback.print_exc()
            self.report({"ERROR"}, f"Material import failed: {exc}")
            return {"CANCELLED"}

        if self.show_bank_options and self.save_to_bank:
            from . import package_bank
            try:
                subfolder = (
                    self.new_bank_folder
                    if self.bank_folder == package_bank.FOLDER_NEW
                    else self.bank_folder
                )
                saved_path = package_bank.save_package_to_bank(
                    self.filepath,
                    package_bank.get_bank_directory(create=True),
                    subfolder=subfolder,
                )
                try:
                    package_bank.sync_bank_to_asset_browser(context=context)
                except Exception:
                    pass
                self.report({"INFO"}, f"Saved copy to bank: {saved_path}")
            except Exception as exc:
                warnings.append(f"Imported successfully, but failed to save copy to bank: {exc}")

        for msg in warnings:
            self.report({"WARNING"}, msg)
        if self.assign_to_active_object:
            self.report({"INFO"}, f"Imported and assigned material '{mat.name}'")
        else:
            self.report({"INFO"}, f"Imported material '{mat.name}' (available in material list)")
        return {"FINISHED"}


classes = (
    YExportLayerPackage,
    YImportLayerPackage,
    YImportLayerBankChoice,
    YExportMaterialPackage,
    YImportMaterialPackage,
    YImportMaterialBakedChoice,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in classes:
        bpy.utils.unregister_class(cls)
