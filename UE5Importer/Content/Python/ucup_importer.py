"""Pure-Python `.ucup` reader & Unreal Engine 5 one-click material importer.

The module is split into two layers:
  1. Pure-Python extraction & import-planning helpers (testable outside UE5).
  2. UE5 Editor automation helpers (lazy `import unreal` inside functions).
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple

SUPPORTED_MAJOR_VERSION = 1
MANIFEST_FILENAME = "manifest.json"
DEFAULT_ENTRY_FILENAME = "data.json"
ALLOWED_BAKED_PREFIX = "baked/"

_INVALID_ASSET_CHARS_RE = re.compile(r"[^A-Za-z0-9_]+")

# Mapping from standardized `.ucup` PBR channel roles to UE5 MaterialProperty names.
_ROLE_TO_UE_PIN = {
    "BASE_COLOR": "MP_BASE_COLOR",
    "METALLIC": "MP_METALLIC",
    "ROUGHNESS": "MP_ROUGHNESS",
    "AO": "MP_AMBIENT_OCCLUSION",
    "NORMAL": "MP_NORMAL",
    "EMISSIVE": "MP_EMISSIVE_COLOR",
    "SPECULAR": "MP_SPECULAR",
}

_ROLE_TO_MASTER_PARAM = {
    "BASE_COLOR": "BaseColor",
    "NORMAL": "Normal",
    "EMISSIVE": "Emissive",
    "ALPHA": "Alpha",
    "METALLIC": "Metallic",
    "ROUGHNESS": "Roughness",
    "AO": "AO",
    "HEIGHT": "Height",
}


# ---------------------------------------------------------------------------
# Layer 1: Pure-Python `.ucup` parsing & UE5 import planning
# ---------------------------------------------------------------------------

def validate_archive_member_path(member_path: str) -> str:
    """Validate and normalize a ZIP member path against Zip Slip traversal."""
    if not isinstance(member_path, str):
        raise ValueError(f"Archive path must be a string, got {type(member_path).__name__}")
    if "\x00" in member_path:
        raise ValueError(f"Archive path contains null byte: {member_path!r}")

    normalized = member_path.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        raise ValueError(f"Archive path must be relative and non-empty: {member_path!r}")

    first_segment = normalized.split("/", 1)[0]
    if ":" in first_segment:
        raise ValueError(f"Archive path must not contain a drive letter: {member_path!r}")

    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError(f"Archive path is empty after normalization: {member_path!r}")
    if any(p == ".." for p in parts):
        raise ValueError(f"Archive path traversal is not allowed: {member_path!r}")

    result = posixpath.join(*parts)
    if result.startswith("/") or result.startswith(".."):
        raise ValueError(f"Invalid normalized archive path: {member_path!r}")
    return result


def sanitize_ue_asset_name(name: str, fallback: str = "Asset") -> str:
    """Convert an arbitrary string into a valid Unreal asset identifier."""
    cleaned = _INVALID_ASSET_CHARS_RE.sub("_", (name or "").strip()).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


def _parse_major_version(version_str: str) -> int:
    if not isinstance(version_str, str):
        raise ValueError(f"Invalid format_version: {version_str!r}")
    parts = version_str.strip().split(".")
    if not parts or not parts[0].isdigit():
        raise ValueError(f"Invalid semantic version: {version_str!r}")
    return int(parts[0])


def _is_full_rgb_normal_or_color(ch_slots: Dict[str, Dict[str, Any]]) -> Tuple[bool, str]:
    r_slot = ch_slots.get("r") or {}
    g_slot = ch_slots.get("g") or {}
    b_slot = ch_slots.get("b") or {}
    r_ch = r_slot.get("channel", "")
    is_full = (
        bool(r_ch)
        and r_ch == g_slot.get("channel", "") == b_slot.get("channel", "")
        and int(r_slot.get("subchannel", 0)) == 0
        and int(g_slot.get("subchannel", 1)) == 1
        and int(b_slot.get("subchannel", 2)) == 2
    )
    if is_full:
        return True, r_slot.get("role", "OTHER")
    return False, ""


def _determine_texture_settings(bmap: Dict[str, Any]) -> Dict[str, Any]:
    """Compute UE5 texture compression, sRGB, sampler type, and green-flip settings."""
    ch_slots = bmap.get("channels") or {}
    is_full, full_role = _is_full_rgb_normal_or_color(ch_slots)
    roles = {
        (slot or {}).get("role", "NONE")
        for key, slot in ch_slots.items()
        if key in ("r", "g", "b", "a")
    }

    if (is_full and full_role == "NORMAL") or ("NORMAL" in roles and not (roles - {"NORMAL", "NONE"})):
        conv = (bmap.get("normal_convention") or "OPENGL").upper()
        return {
            "srgb": False,
            "compression": "TC_NORMALMAP",
            "sampler_type": "NORMAL",
            "flip_green_channel": conv == "OPENGL",
            "is_orm_like": False,
            "primary_role": "NORMAL",
        }

    is_color_like = is_full and full_role in ("BASE_COLOR", "EMISSIVE")
    if is_color_like:
        return {
            "srgb": True,
            "compression": "TC_DEFAULT",
            "sampler_type": "COLOR",
            "flip_green_channel": False,
            "is_orm_like": False,
            "primary_role": full_role,
        }

    mask_roles = roles & {"AO", "ROUGHNESS", "METALLIC", "SPECULAR", "COAT", "HEIGHT"}
    is_orm_like = len(mask_roles) >= 2 or (
        not is_full and bool(mask_roles) and "BASE_COLOR" not in roles and "EMISSIVE" not in roles
    )
    return {
        "srgb": False,
        "compression": "TC_MASKS" if is_orm_like else "TC_DEFAULT",
        "sampler_type": "MASKS" if is_orm_like else "LINEAR_COLOR",
        "flip_green_channel": False,
        "is_orm_like": is_orm_like,
        "primary_role": full_role if is_full else ("ORM" if is_orm_like else next(iter(mask_roles), "OTHER")),
    }


def _determine_blend_mode(settings: Dict[str, Any], has_alpha: bool) -> str:
    if not has_alpha:
        return "BLEND_OPAQUE"

    blend_method = (settings.get("blend_method") or "").upper()
    surface_method = (settings.get("surface_render_method") or "").upper()

    if blend_method == "CLIP":
        return "BLEND_MASKED"
    if blend_method == "BLEND" or surface_method == "BLENDED":
        return "BLEND_TRANSLUCENT"
    if blend_method == "HASHED" or surface_method == "DITHERED":
        return "BLEND_MASKED"
    return "BLEND_MASKED"


def build_ue_import_plan(
    manifest: Dict[str, Any],
    data: Dict[str, Any],
    extracted_files: Dict[str, str],
) -> Dict[str, Any]:
    """Build a pure-Python UE5 import plan from a parsed `.ucup` material package."""
    kind = manifest.get("kind")
    if kind != "material":
        raise ValueError(f"Expected a 'material' .ucup package, got kind={kind!r}.")

    baked_maps = data.get("baked_maps") or []
    if not baked_maps:
        raise ValueError(
            "This .ucup material does not contain baked maps. "
            "Bake the Ucupaint node in Blender and export with 'Include Baked Maps' enabled."
        )

    mat_payload = data.get("material") or {}
    mat_raw_name = mat_payload.get("name") or manifest.get("name") or "UcupaintMaterial"
    mat_name = sanitize_ue_asset_name(mat_raw_name, fallback="UcupaintMaterial")
    mat_asset_name = f"M_{mat_name}"
    mat_settings = mat_payload.get("settings") or {}
    shader_inputs = (mat_payload.get("shader") or {}).get("inputs") or {}

    textures: List[Dict[str, Any]] = []
    connections: List[Dict[str, Any]] = []
    connected_roles = set()
    has_alpha = False
    ao_connection: Optional[Dict[str, Any]] = None

    for bmap in baked_maps:
        files = bmap.get("files") or []
        if not files:
            continue
        first_rel = validate_archive_member_path(files[0])
        disk_path = extracted_files.get(first_rel)
        if not disk_path:
            continue

        raw_map_name = bmap.get("name") or bmap.get("id") or "Map"
        safe_map_name = sanitize_ue_asset_name(raw_map_name, fallback="Map")
        if safe_map_name.lower().startswith(mat_name.lower() + "_"):
            tex_asset_name = f"T_{safe_map_name}"
        else:
            tex_asset_name = f"T_{mat_name}_{safe_map_name}"

        tex_settings = _determine_texture_settings(bmap)
        tex_id = bmap["id"]
        textures.append({
            "id": tex_id,
            "name": raw_map_name,
            "asset_name": tex_asset_name,
            "param_name": _ROLE_TO_MASTER_PARAM.get(tex_settings["primary_role"], safe_map_name),
            "disk_path": disk_path,
            "files": list(files),
            "is_udim": bool(bmap.get("is_udim", False)),
            "srgb": tex_settings["srgb"],
            "compression": tex_settings["compression"],
            "sampler_type": tex_settings["sampler_type"],
            "flip_green_channel": tex_settings["flip_green_channel"],
            "is_orm_like": tex_settings["is_orm_like"],
            "primary_role": tex_settings["primary_role"],
            "normal_convention": bmap.get("normal_convention"),
        })

        ch_slots = bmap.get("channels") or {}
        is_full, full_role = _is_full_rgb_normal_or_color(ch_slots)
        if is_full and full_role not in ("NONE", "OTHER") and full_role not in connected_roles:
            pin = _ROLE_TO_UE_PIN.get(full_role)
            if pin:
                conn = {
                    "texture_id": tex_id,
                    "role": full_role,
                    "output_pin": "RGB",
                    "ue_pin": pin,
                    "invert": False,
                }
                connections.append(conn)
                connected_roles.add(full_role)
                if full_role == "AO":
                    ao_connection = conn
        else:
            for letter, out_pin in (("r", "R"), ("g", "G"), ("b", "B")):
                slot = ch_slots.get(letter) or {}
                role = slot.get("role", "NONE")
                if role in ("NONE", "OTHER") or role in connected_roles:
                    continue
                pin = _ROLE_TO_UE_PIN.get(role)
                if not pin:
                    continue
                conn = {
                    "texture_id": tex_id,
                    "role": role,
                    "output_pin": out_pin,
                    "ue_pin": pin,
                    "invert": bool(slot.get("invert", False)),
                }
                connections.append(conn)
                connected_roles.add(role)
                if role == "AO":
                    ao_connection = conn

        a_slot = ch_slots.get("a") or {}
        if a_slot.get("role") == "ALPHA" and "ALPHA" not in connected_roles:
            has_alpha = True
            connected_roles.add("ALPHA")
            connections.append({
                "texture_id": tex_id,
                "role": "ALPHA",
                "output_pin": "A",
                "ue_pin": "__ALPHA__",
                "invert": bool(a_slot.get("invert", False)),
            })

    blend_mode = _determine_blend_mode(mat_settings, has_alpha)
    alpha_ue_pin = "MP_OPACITY" if blend_mode == "BLEND_TRANSLUCENT" else "MP_OPACITY_MASK"
    for conn in connections:
        if conn["ue_pin"] == "__ALPHA__":
            conn["ue_pin"] = alpha_ue_pin

    scalar_defaults: Dict[str, float] = {}
    for src_key, ue_pin in (
        ("Metallic", "MP_METALLIC"),
        ("Roughness", "MP_ROUGHNESS"),
        ("Specular IOR Level", "MP_SPECULAR"),
        ("Specular", "MP_SPECULAR"),
    ):
        role_match = src_key.split()[0].upper()
        if role_match in connected_roles:
            continue
        if src_key in shader_inputs and ue_pin not in scalar_defaults:
            try:
                scalar_defaults[ue_pin] = float(shader_inputs[src_key])
            except (TypeError, ValueError):
                pass

    return {
        "material_name": mat_name,
        "material_asset_name": mat_asset_name,
        "two_sided": not bool(mat_settings.get("use_backface_culling", False)),
        "blend_mode": blend_mode,
        "textures": textures,
        "connections": connections,
        "has_ao": ao_connection is not None,
        "scalar_defaults": scalar_defaults,
        "manifest": manifest,
    }


def extract_ucup_for_ue(ucup_path: str, extract_dir: str) -> Dict[str, Any]:
    """Safely extract `baked/*` maps from a `.ucup` archive and build a UE5 import plan."""
    if not os.path.isfile(ucup_path):
        raise FileNotFoundError(f"Package file not found: {ucup_path}")

    abs_root = os.path.realpath(extract_dir)
    os.makedirs(abs_root, exist_ok=True)
    extracted_files: Dict[str, str] = {}

    with zipfile.ZipFile(ucup_path, mode="r") as zf:
        members: Dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            safe_name = validate_archive_member_path(info.filename)
            members[safe_name] = info

        if MANIFEST_FILENAME not in members:
            raise ValueError(f"Package is missing {MANIFEST_FILENAME!r}.")

        manifest = json.loads(zf.read(members[MANIFEST_FILENAME]).decode("utf-8"))
        major = _parse_major_version(manifest.get("format_version", ""))
        if major != SUPPORTED_MAJOR_VERSION:
            raise ValueError(
                f"Unsupported .ucup format_version {manifest.get('format_version')!r} "
                f"(supported major: {SUPPORTED_MAJOR_VERSION})."
            )

        entry_path = validate_archive_member_path(manifest.get("entry", DEFAULT_ENTRY_FILENAME))
        if entry_path not in members:
            raise ValueError(f"Package is missing entry file {entry_path!r}.")

        data = json.loads(zf.read(members[entry_path]).decode("utf-8"))

        for safe_name, info in members.items():
            if not safe_name.startswith(ALLOWED_BAKED_PREFIX):
                continue
            target_path = os.path.realpath(os.path.join(abs_root, *safe_name.split("/")))
            if os.path.commonpath([abs_root, target_path]) != abs_root:
                raise ValueError(
                    f"Refusing to extract archive member outside target directory: {info.filename!r}"
                )
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with zf.open(info, mode="r") as src, open(target_path, mode="wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    dst.write(chunk)
            extracted_files[safe_name] = target_path

    return build_ue_import_plan(manifest, data, extracted_files)


# ---------------------------------------------------------------------------
# Layer 2: Unreal Engine 5 Editor API integration (lazy `import unreal`)
# ---------------------------------------------------------------------------

def pick_ucup_file() -> Optional[str]:
    """Open a native OS file picker for selecting a `.ucup` material package."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        path = filedialog.askopenfilename(
            title="Import Ucupaint Material (.ucup)",
            filetypes=[("Ucupaint Packages", "*.ucup"), ("All Files", "*.*")],
        )
        return path or None
    finally:
        root.destroy()


def get_selected_content_browser_folder(default: str = "/Game/Materials") -> str:
    """Return the currently selected Content Browser folder, or `default`."""
    import unreal

    try:
        paths = unreal.EditorUtilityLibrary.get_selected_folder_paths()
        if paths:
            return str(paths[0])
    except Exception:
        pass
    try:
        util = unreal.EditorAssetLibrary
        _ = util  # Keep graceful fallback if path API differs across UE5 versions.
        selected = unreal.EditorUtilityLibrary.get_selected_path_view_folder_paths()
        if selected:
            return str(selected[0])
    except Exception:
        pass
    return default


def _ue_compression_enum(name: str):
    import unreal

    return getattr(unreal.TextureCompressionSettings, name, unreal.TextureCompressionSettings.TC_DEFAULT)


def _ue_sampler_enum(name: str):
    import unreal

    mapping = {
        "COLOR": unreal.MaterialSamplerType.SAMPLERTYPE_COLOR,
        "LINEAR_COLOR": unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR,
        "NORMAL": unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL,
        "MASKS": unreal.MaterialSamplerType.SAMPLERTYPE_MASKS,
    }
    return mapping.get(name, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)


def _ue_blend_mode_enum(name: str):
    import unreal

    return getattr(unreal.BlendMode, name, unreal.BlendMode.BLEND_OPAQUE)


def _ue_material_property_enum(name: str):
    import unreal

    return getattr(unreal.MaterialProperty, name, None)


def import_textures_to_ue(plan: Dict[str, Any], dest_folder: str) -> Dict[str, Any]:
    """Import all baked textures in `plan` into `dest_folder` and configure UE5 settings."""
    import unreal

    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    tex_folder = f"{dest_folder.rstrip('/')}/Textures"
    tasks = []
    for tex in plan["textures"]:
        task = unreal.AssetImportTask()
        task.filename = tex["disk_path"]
        task.destination_path = tex_folder
        task.destination_name = tex["asset_name"]
        task.replace_existing = True
        task.automated = True
        task.save = True
        tasks.append(task)

    asset_tools.import_asset_tasks(tasks)

    texture_assets: Dict[str, Any] = {}
    for tex in plan["textures"]:
        asset_path = f"{tex_folder}/{tex['asset_name']}"
        tex_obj = unreal.EditorAssetLibrary.load_asset(asset_path)
        if tex_obj is None:
            unreal.log_warning(f"UcupaintImporter: Failed to load imported texture {asset_path}")
            continue

        tex_obj.set_editor_property("srgb", bool(tex["srgb"]))
        tex_obj.set_editor_property("compression_settings", _ue_compression_enum(tex["compression"]))
        if tex["compression"] == "TC_NORMALMAP":
            tex_obj.set_editor_property("flip_green_channel", bool(tex["flip_green_channel"]))
        unreal.EditorAssetLibrary.save_loaded_asset(tex_obj)
        texture_assets[tex["id"]] = tex_obj

    return texture_assets


def create_ue_material(
    plan: Dict[str, Any],
    texture_assets: Dict[str, Any],
    dest_folder: str,
    master_material_path: Optional[str] = None,
) -> Any:
    """Create and wire a UE5 Material (or Material Instance Constant) from `plan`."""
    import unreal

    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    mel = unreal.MaterialEditingLibrary
    dest_root = dest_folder.rstrip("/")

    if master_material_path:
        master = unreal.EditorAssetLibrary.load_asset(master_material_path)
        if master is None:
            raise ValueError(f"Master material not found: {master_material_path}")
        mi_name = f"MI_{plan['material_name']}"
        mi_factory = unreal.MaterialInstanceConstantFactoryNew()
        mi = asset_tools.create_asset(mi_name, dest_root, unreal.MaterialInstanceConstant, mi_factory)
        mel.set_material_instance_parent(mi, master)
        for tex in plan["textures"]:
            tex_obj = texture_assets.get(tex["id"])
            if tex_obj is not None:
                mel.set_material_instance_texture_parameter_value(mi, tex["param_name"], tex_obj)
        unreal.EditorAssetLibrary.save_loaded_asset(mi)
        return mi

    mat_name = plan["material_asset_name"]
    mat_factory = unreal.MaterialFactoryNew()
    mat = asset_tools.create_asset(mat_name, dest_root, unreal.Material, mat_factory)
    mat.set_editor_property("blend_mode", _ue_blend_mode_enum(plan["blend_mode"]))
    mat.set_editor_property("two_sided", bool(plan["two_sided"]))

    tex_exprs: Dict[str, Any] = {}
    node_y = -250
    for tex in plan["textures"]:
        tex_obj = texture_assets.get(tex["id"])
        if tex_obj is None:
            continue
        expr = mel.create_material_expression(
            mat,
            unreal.MaterialExpressionTextureSampleParameter2D,
            -480,
            node_y,
        )
        expr.set_editor_property("parameter_name", tex["param_name"])
        expr.set_editor_property("texture", tex_obj)
        expr.set_editor_property("sampler_type", _ue_sampler_enum(tex["sampler_type"]))
        tex_exprs[tex["id"]] = expr
        node_y += 280

    for conn in plan["connections"]:
        expr = tex_exprs.get(conn["texture_id"])
        ue_prop = _ue_material_property_enum(conn["ue_pin"])
        if expr is None or ue_prop is None:
            continue

        source_expr = expr
        source_output = conn["output_pin"]
        if conn.get("invert"):
            one_minus = mel.create_material_expression(
                mat,
                unreal.MaterialExpressionOneMinus,
                -180,
                expr.get_editor_property("material_expression_editor_y"),
            )
            mel.connect_material_expressions(expr, source_output, one_minus, "")
            source_expr = one_minus
            source_output = ""

        mel.connect_material_property(source_expr, source_output, ue_prop)

    # Wire scalar defaults for unwired PBR pins (e.g. Metallic, Roughness, Specular).
    const_y = 200
    for ue_pin, val in plan.get("scalar_defaults", {}).items():
        ue_prop = _ue_material_property_enum(ue_pin)
        if ue_prop is None:
            continue
        const_expr = mel.create_material_expression(
            mat,
            unreal.MaterialExpressionConstant,
            -180,
            const_y,
        )
        const_expr.set_editor_property("r", float(val))
        mel.connect_material_property(const_expr, "", ue_prop)
        const_y += 120

    mel.layout_material_expressions(mat)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_loaded_asset(mat)
    return mat


def import_ucup_material(
    ucup_path: str,
    dest_folder: Optional[str] = None,
    master_material_path: Optional[str] = None,
) -> Any:
    """One-shot entry point: extract `.ucup`, import baked textures, and build a UE5 material."""
    import unreal

    if not dest_folder:
        dest_folder = get_selected_content_browser_folder()

    with tempfile.TemporaryDirectory(prefix="ucup_ue5_") as temp_dir:
        plan = extract_ucup_for_ue(ucup_path, temp_dir)
        dest_mat_folder = f"{dest_folder.rstrip('/')}/{plan['material_name']}"
        texture_assets = import_textures_to_ue(plan, dest_mat_folder)
        material_asset = create_ue_material(
            plan,
            texture_assets,
            dest_mat_folder,
            master_material_path=master_material_path,
        )

    unreal.log(
        f"UcupaintImporter: Imported '{plan['material_name']}' "
        f"({len(texture_assets)} texture(s)) into {dest_mat_folder}"
    )
    return material_asset


def import_ucup_material_dialog(dest_folder: Optional[str] = None) -> Any:
    """Prompt the user for a `.ucup` file and import it into `dest_folder`."""
    import unreal

    ucup_path = pick_ucup_file()
    if not ucup_path:
        return None
    try:
        return import_ucup_material(ucup_path, dest_folder=dest_folder)
    except Exception as exc:
        unreal.log_error(f"UcupaintImporter: Import failed: {exc}")
        raise


def import_ucup_material_dialog_from_selection() -> Any:
    """Prompt the user for a `.ucup` file and import it into the selected Content Browser folder."""
    return import_ucup_material_dialog(dest_folder=get_selected_content_browser_folder())
