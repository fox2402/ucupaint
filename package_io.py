"""Export and import Ucupaint layers and layer groups using `.ucup` packages."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import traceback
from typing import Any, Dict, List, Optional, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import (
    Decal,
    ListItem,
    MaskModifier,
    NormalMapModifier,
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
    get_active_ypaint_node,
    get_addon_title,
    get_channel_source,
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
    get_mod_tree,
    get_noncolor_name,
    get_operator_description,
    get_parent_dict,
    get_source_vcol_name,
    get_srgb_name,
    get_tree,
    get_unique_name,
    get_vertex_colors,
    is_bl_newer_than,
    is_mapping_possible,
    load_hemi_props,
    new_vertex_color,
    remove_datablock,
    set_entity_prop_value,
    set_source_vcol_name,
)
from .input_outputs import check_all_layer_channel_io_and_nodes, check_start_end_root_ch_nodes
from .node_arrangements import rearrange_layer_nodes, rearrange_yp_nodes
from .node_connections import reconnect_layer_nodes, reconnect_yp_nodes
from .subtree import check_uv_nodes, check_override_layer_channel_nodes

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
                rel_path = f"assets/{filename}"
                self.file_paths[rel_path] = disk_path
                rel_files.append(rel_path)
        return rel_files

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
            _apply_override_source(layer, ch, root_ch, ov_src, asset_ctx, warnings)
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


def _apply_mapping_block(entity: Any, mapping: Dict[str, Any], default_uv: str) -> None:
    if not mapping:
        return
    if "texcoord_type" in mapping:
        _safe_set_prop(entity, "texcoord_type", mapping["texcoord_type"])
    uv_name = mapping.get("uv_name") or default_uv
    if uv_name:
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
    _apply_mapping_block(mask, mapping, default_uv)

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


def _serialize_channel_descriptors(yp: Any) -> List[Dict[str, Any]]:
    descs: List[Dict[str, Any]] = []
    for ch in yp.channels:
        descs.append({
            "name": ch.name,
            "type": ch.type,
            "special_type": ch.special_type,
            "colorspace": getattr(ch, "colorspace", "LINEAR"),
            "use_clamp": bool(ch.use_clamp),
            "enable_smooth_bump": bool(ch.enable_smooth_bump),
        })
    return descs


def export_layers_to_package(
    yp: Any,
    filepath: str,
    layer_name: str = "",
    package_name: str = "",
    author: str = "",
    tags: Optional[List[str]] = None,
    license_id: str = "",
    include_baked_textures: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    """Export the active layer/group (or all layers) to a `.ucup` archive."""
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
        )

        package_format.write_package_zip(
            filepath=filepath,
            manifest=manifest,
            data=data,
            file_paths=asset_ctx.file_paths,
        )

    return filepath, manifest


def import_layers_from_package(
    context: Any,
    yp: Any,
    filepath: str,
    create_missing_channels: bool = False,
    import_blank_images: bool = False,
    rebake_bakeds: bool = False,
    set_new_decal_position: bool = True,
) -> Tuple[List[Any], List[str]]:
    """Import layers or a layer group from a `.ucup` archive into `yp`."""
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

        asset_ctx = AssetImportContext(
            assets_meta=data.get("assets") or {},
            extracted_files=extracted_files,
            import_blank=import_blank_images,
        )

        flattened = package_format.flatten_layer_tree(data.get("layers") or [], base_parent_idx=-1)
        if not flattened:
            raise ValueError("Package contains no layers to import.")

        default_uv = get_default_uv_name(obj, yp)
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
                if obj and obj.type == "MESH" and hasattr(obj.data, "uv_layers"):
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
                _apply_mapping_block(layer, mapping, default_uv)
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
                    )

                if layer.texcoord_type == "Decal":
                    Decal.check_entity_decal_nodes(layer)
                    if set_new_decal_position and obj:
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


# ---------------------------------------------------------------------------
# Blender Operators
# ---------------------------------------------------------------------------

class YExportLayerPackage(bpy.types.Operator, ExportHelper):
    bl_idname = "wm.y_export_layer_package"
    bl_label = "Export Layer / Group (.ucup)"
    bl_description = "Export active layer, layer group, or all layers as a portable .ucup package"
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
    bl_label = "Import Layer / Group (.ucup)"
    bl_description = "Import layers or a layer group from a .ucup package into the active Ucupaint node"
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


classes = (
    YExportLayerPackage,
    YImportLayerPackage,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in classes:
        bpy.utils.unregister_class(cls)
