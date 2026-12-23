"""Pure-Python `.bmat` package container, validation, tree, and channel helpers.

This module intentionally has zero `bpy` imports so it can be unit-tested
outside Blender and reused by external tooling.
"""

from __future__ import annotations

import copy
import json
import os
import posixpath
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

FORMAT_VERSION = "1.0.0"
SUPPORTED_MAJOR_VERSION = 1
PACKAGE_EXTENSION = ".bmat"

PACKAGE_KIND_LAYER_GROUP = "layer_group"
PACKAGE_KIND_MATERIAL = "material"
PACKAGE_KIND_GENERATOR = "generator"
SUPPORTED_KINDS = {
    PACKAGE_KIND_LAYER_GROUP,
    PACKAGE_KIND_MATERIAL,
    PACKAGE_KIND_GENERATOR,
}

MANIFEST_FILENAME = "manifest.json"
DEFAULT_ENTRY_FILENAME = "data.json"
PREVIEW_FILENAME = "preview.png"

ALLOWED_ASSET_PREFIXES = ("assets/", "generators/", "baked/")
SPECIAL_CHANNEL_TYPES = {"NORMAL", "HEIGHT", "ALPHA", "VDISP"}

PBR_CHANNEL_ROLES = {
    "BASE_COLOR",
    "METALLIC",
    "ROUGHNESS",
    "AO",
    "NORMAL",
    "EMISSIVE",
    "ALPHA",
    "HEIGHT",
    "VDISP",
    "SPECULAR",
    "COAT",
    "OTHER",
    "NONE",
}

_PBR_NAME_TO_ROLE: Dict[str, str] = {
    "base color": "BASE_COLOR",
    "color": "BASE_COLOR",
    "albedo": "BASE_COLOR",
    "diffuse": "BASE_COLOR",
    "metallic": "METALLIC",
    "metalness": "METALLIC",
    "roughness": "ROUGHNESS",
    "ambient occlusion": "AO",
    "occlusion": "AO",
    "ao": "AO",
    "emission": "EMISSIVE",
    "emission color": "EMISSIVE",
    "emissive": "EMISSIVE",
    "alpha": "ALPHA",
    "opacity": "ALPHA",
    "normal": "NORMAL",
    "bump": "NORMAL",
    "height": "HEIGHT",
    "displacement": "HEIGHT",
    "specular": "SPECULAR",
    "specular ior level": "SPECULAR",
    "coat": "COAT",
    "coat weight": "COAT",
    "clearcoat": "COAT",
}


def infer_pbr_channel_role(
    ch_name: str,
    special_type: str = "NONE",
    shader_socket: str = "",
) -> str:
    """Infer a standardized PBR role for a baked channel slot."""
    if not ch_name or not ch_name.strip():
        return "NONE"

    sp = (special_type or "NONE").upper()
    if sp in ("NORMAL", "ALPHA", "HEIGHT", "VDISP"):
        return sp

    if shader_socket:
        sock_role = _PBR_NAME_TO_ROLE.get(shader_socket.strip().lower())
        if sock_role:
            return sock_role

    name_role = _PBR_NAME_TO_ROLE.get(ch_name.strip().lower())
    if name_role:
        return name_role

    return "OTHER"

# Bidirectional mapping between Blender 3.x and 4.x Principled BSDF socket names.
PRINCIPLED_SOCKET_ALIASES: Dict[str, Tuple[str, ...]] = {
    "Emission Color": ("Emission",),
    "Emission": ("Emission Color",),
    "Specular IOR Level": ("Specular",),
    "Specular": ("Specular IOR Level",),
    "Subsurface Weight": ("Subsurface",),
    "Subsurface": ("Subsurface Weight",),
    "Coat Weight": ("Clearcoat",),
    "Clearcoat": ("Coat Weight",),
    "Coat Roughness": ("Clearcoat Roughness",),
    "Clearcoat Roughness": ("Coat Roughness",),
    "Coat IOR": ("Clearcoat IOR",),
    "Clearcoat IOR": ("Coat IOR",),
    "Coat Normal": ("Clearcoat Normal",),
    "Clearcoat Normal": ("Coat Normal",),
    "Sheen Weight": ("Sheen",),
    "Sheen": ("Sheen Weight",),
    "Sheen Tint": ("Sheen Tint",),
    "Transmission Weight": ("Transmission",),
    "Transmission": ("Transmission Weight",),
}


def resolve_shader_socket_name(socket_name: str, available_names: Any) -> Optional[str]:
    """Resolve a shader socket name against `available_names`, handling BSDF aliases."""
    if socket_name in available_names:
        return socket_name
    for alias in PRINCIPLED_SOCKET_ALIASES.get(socket_name, ()):
        if alias in available_names:
            return alias
    return None

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def parse_semver(version_str: str) -> Tuple[int, int, int]:
    """Parse a `MAJOR.MINOR.PATCH` semantic version string."""
    if not isinstance(version_str, str):
        raise ValueError(f"Version must be a string, got {type(version_str).__name__}")
    match = _SEMVER_RE.match(version_str.strip())
    if not match:
        raise ValueError(f"Invalid semantic version: {version_str!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_format_compatible(version_str: str) -> bool:
    """Return True if the package format version is compatible with this reader."""
    major, _minor, _patch = parse_semver(version_str)
    return major == SUPPORTED_MAJOR_VERSION


def validate_archive_member_path(member_path: str) -> str:
    """Validate and normalize a ZIP member path against Zip Slip traversal.

    Returns the normalized POSIX relative path.
    Raises ValueError if the path is unsafe or invalid.
    """
    if not isinstance(member_path, str):
        raise ValueError(f"Archive path must be a string, got {type(member_path).__name__}")
    if "\x00" in member_path:
        raise ValueError(f"Archive path contains null byte: {member_path!r}")

    normalized = member_path.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        raise ValueError(f"Archive path must be relative and non-empty: {member_path!r}")

    # Reject Windows drive letters such as "C:foo" or "C:/foo".
    first_segment = normalized.split("/", 1)[0]
    if ":" in first_segment:
        raise ValueError(f"Archive path must not contain a drive letter: {member_path!r}")

    # Collapse redundant separators / '.' while rejecting any '..' traversal.
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError(f"Archive path is empty after normalization: {member_path!r}")
    if any(p == ".." for p in parts):
        raise ValueError(f"Archive path traversal is not allowed: {member_path!r}")

    result = posixpath.join(*parts)
    if result.startswith("/") or result.startswith(".."):
        raise ValueError(f"Invalid normalized archive path: {member_path!r}")
    return result


def validate_manifest(manifest: Any) -> None:
    """Validate a `.bmat` manifest dictionary."""
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must contain a JSON object")

    required_keys = ("format_version", "kind", "name")
    for key in required_keys:
        if key not in manifest:
            raise ValueError(f"manifest.json is missing required key: {key!r}")

    fmt_ver = manifest["format_version"]
    if not is_format_compatible(fmt_ver):
        raise ValueError(
            f"Unsupported package format_version {fmt_ver!r} "
            f"(supported major version: {SUPPORTED_MAJOR_VERSION})"
        )

    kind = manifest["kind"]
    if kind not in SUPPORTED_KINDS:
        raise ValueError(
            f"Unsupported package kind {kind!r} "
            f"(expected one of {sorted(SUPPORTED_KINDS)})"
        )

    if not isinstance(manifest["name"], str) or not manifest["name"].strip():
        raise ValueError("manifest.json 'name' must be a non-empty string")

    entry = manifest.get("entry", DEFAULT_ENTRY_FILENAME)
    validate_archive_member_path(entry)

    preview = manifest.get("preview")
    if preview is not None:
        validate_archive_member_path(preview)


def validate_layer_group_data(data: Any) -> None:
    """Validate a `layer_group` (or layer-bearing `material`) payload dict."""
    if not isinstance(data, dict):
        raise ValueError("Package entry JSON must contain an object")

    for key in ("channels", "assets", "layers"):
        if key not in data:
            raise ValueError(f"Package data is missing required key: {key!r}")

    if not isinstance(data["channels"], list):
        raise ValueError("Package data 'channels' must be a list")
    if not isinstance(data["assets"], dict):
        raise ValueError("Package data 'assets' must be an object")
    if not isinstance(data["layers"], list):
        raise ValueError("Package data 'layers' must be a list")

    for idx, ch in enumerate(data["channels"]):
        if not isinstance(ch, dict) or "name" not in ch or "type" not in ch:
            raise ValueError(f"channels[{idx}] must be an object with 'name' and 'type'")

    for asset_id, asset in data["assets"].items():
        if not isinstance(asset, dict):
            raise ValueError(f"assets[{asset_id!r}] must be an object")
        for fpath in asset.get("files", []):
            validate_archive_member_path(fpath)

    def _validate_layer_list(layers: List[Any], path_prefix: str) -> None:
        for i, layer in enumerate(layers):
            loc = f"{path_prefix}[{i}]"
            if not isinstance(layer, dict):
                raise ValueError(f"{loc} must be an object")
            if "name" not in layer or "type" not in layer:
                raise ValueError(f"{loc} must contain 'name' and 'type'")
            children = layer.get("children")
            if children is not None:
                if not isinstance(children, list):
                    raise ValueError(f"{loc}.children must be a list")
                _validate_layer_list(children, f"{loc}.children")
            masks = layer.get("masks")
            if masks is not None and not isinstance(masks, list):
                raise ValueError(f"{loc}.masks must be a list")

    _validate_layer_list(data["layers"], "layers")


def validate_material_data(data: Any) -> None:
    """Validate a `material` payload dict."""
    validate_layer_group_data(data)

    if "material" not in data:
        return

    mat_data = data["material"]
    if not isinstance(mat_data, dict):
        raise ValueError("Package data 'material' must be an object")

    for dict_key in ("settings", "yp", "shader", "bake_target_global_settings"):
        if dict_key in mat_data and not isinstance(mat_data[dict_key], dict):
            raise ValueError(f"material.{dict_key} must be an object")

    shader = mat_data.get("shader")
    if isinstance(shader, dict) and "connections" in shader:
        conns = shader["connections"]
        if not isinstance(conns, list):
            raise ValueError("material.shader.connections must be a list")
        for idx, conn in enumerate(conns):
            if not isinstance(conn, dict):
                raise ValueError(f"material.shader.connections[{idx}] must be an object")
            if not isinstance(conn.get("channel"), str) or not isinstance(conn.get("target"), str):
                raise ValueError(
                    f"material.shader.connections[{idx}] must contain string 'channel' and 'target'"
                )

    if "bake_targets" in mat_data:
        bts = mat_data["bake_targets"]
        if not isinstance(bts, list):
            raise ValueError("material.bake_targets must be a list")
        for idx, bt in enumerate(bts):
            if not isinstance(bt, dict):
                raise ValueError(f"material.bake_targets[{idx}] must be an object")
            bt_name = bt.get("name")
            if not isinstance(bt_name, str) or not bt_name.strip():
                raise ValueError(f"material.bake_targets[{idx}].name must be a non-empty string")

    if "baked_maps" in data:
        baked_maps = data["baked_maps"]
        if not isinstance(baked_maps, list):
            raise ValueError("Package data 'baked_maps' must be a list")
        for idx, bmap in enumerate(baked_maps):
            loc = f"baked_maps[{idx}]"
            if not isinstance(bmap, dict):
                raise ValueError(f"{loc} must be an object")
            for req_str in ("id", "name"):
                val = bmap.get(req_str)
                if not isinstance(val, str) or not val.strip():
                    raise ValueError(f"{loc}.{req_str} must be a non-empty string")
            files = bmap.get("files")
            if not isinstance(files, list):
                raise ValueError(f"{loc}.files must be a list")
            for fpath in files:
                validate_archive_member_path(fpath)
            channels = bmap.get("channels")
            if not isinstance(channels, dict):
                raise ValueError(f"{loc}.channels must be an object")
            for slot_key, slot_val in channels.items():
                if slot_key not in ("r", "g", "b", "a"):
                    raise ValueError(f"{loc}.channels contains invalid slot key {slot_key!r}")
                if not isinstance(slot_val, dict):
                    raise ValueError(f"{loc}.channels[{slot_key!r}] must be an object")


def migrate_package_data(manifest: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    """Run JSON-to-JSON format migrations prior to Blender deserialization.

    For v1.0.0 this is a pass-through hook for future schema evolution.
    """
    _major, _minor, _patch = parse_semver(manifest["format_version"])
    return data


def build_manifest(
    kind: str,
    name: str,
    ucupaint_version: str = "",
    blender_version: str = "",
    author: str = "",
    license_id: str = "",
    tags: Optional[List[str]] = None,
    preview: Optional[str] = None,
    entry: str = DEFAULT_ENTRY_FILENAME,
    dependencies: Optional[Dict[str, Any]] = None,
    has_baked_maps: Optional[bool] = None,
) -> Dict[str, Any]:
    """Construct a validated manifest dict for a `.bmat` package."""
    manifest: Dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "kind": kind,
        "name": name.strip() if name and name.strip() else "Untitled",
        "author": author,
        "license": license_id,
        "tags": list(tags) if tags else [],
        "ucupaint_version": ucupaint_version,
        "blender_version": blender_version,
        "entry": validate_archive_member_path(entry),
        "dependencies": dependencies if dependencies is not None else {"generators": []},
    }
    if preview:
        manifest["preview"] = validate_archive_member_path(preview)
    if has_baked_maps is not None:
        manifest["has_baked_maps"] = bool(has_baked_maps)
    validate_manifest(manifest)
    return manifest


def write_package_zip(
    filepath: str,
    manifest: Dict[str, Any],
    data: Dict[str, Any],
    binary_files: Optional[Dict[str, bytes]] = None,
    file_paths: Optional[Dict[str, str]] = None,
    preview_bytes: Optional[bytes] = None,
) -> None:
    """Write a `.bmat` ZIP archive safely."""
    validate_manifest(manifest)
    entry_path = validate_archive_member_path(manifest.get("entry", DEFAULT_ENTRY_FILENAME))

    if manifest["kind"] == PACKAGE_KIND_LAYER_GROUP:
        validate_layer_group_data(data)
    elif manifest["kind"] == PACKAGE_KIND_MATERIAL:
        validate_material_data(data)

    parent_dir = os.path.dirname(os.path.abspath(filepath))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    with zipfile.ZipFile(filepath, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            MANIFEST_FILENAME,
            json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        zf.writestr(
            entry_path,
            json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
        )

        if preview_bytes is not None:
            preview_member = validate_archive_member_path(
                manifest.get("preview", PREVIEW_FILENAME)
            )
            zf.writestr(preview_member, preview_bytes)

        if binary_files:
            for member_path, payload in binary_files.items():
                safe_member = validate_archive_member_path(member_path)
                zf.writestr(safe_member, payload)

        if file_paths:
            for member_path, disk_path in file_paths.items():
                safe_member = validate_archive_member_path(member_path)
                zf.write(disk_path, arcname=safe_member)


def inspect_package_manifest(filepath: str) -> Dict[str, Any]:
    """Read and validate only `manifest.json` from a `.bmat` archive."""
    with zipfile.ZipFile(filepath, mode="r") as zf:
        try:
            raw_manifest = zf.read(MANIFEST_FILENAME)
        except KeyError as exc:
            raise ValueError(f"Package is missing {MANIFEST_FILENAME!r}") from exc

    manifest = json.loads(raw_manifest.decode("utf-8"))
    validate_manifest(manifest)
    return manifest


def read_package_preview(filepath: str) -> Optional[bytes]:
    """Read raw preview image bytes from a `.bmat` archive if present."""
    with zipfile.ZipFile(filepath, mode="r") as zf:
        try:
            raw_manifest = zf.read(MANIFEST_FILENAME)
        except KeyError as exc:
            raise ValueError(f"Package is missing {MANIFEST_FILENAME!r}") from exc

        manifest = json.loads(raw_manifest.decode("utf-8"))
        validate_manifest(manifest)

        preview_path = manifest.get("preview")
        if not preview_path:
            return None
        safe_preview = validate_archive_member_path(preview_path)
        for info in zf.infolist():
            if info.is_dir():
                continue
            if validate_archive_member_path(info.filename) == safe_preview:
                return zf.read(info)
    return None


def package_has_baked_maps(filepath: str) -> bool:
    """Return True if a `.bmat` package contains baked channel maps."""
    with zipfile.ZipFile(filepath, mode="r") as zf:
        members_by_safe: Dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            safe_name = validate_archive_member_path(info.filename)
            members_by_safe[safe_name] = info

        if MANIFEST_FILENAME not in members_by_safe:
            raise ValueError(f"Package is missing {MANIFEST_FILENAME!r}")

        manifest = json.loads(zf.read(members_by_safe[MANIFEST_FILENAME]).decode("utf-8"))
        validate_manifest(manifest)

        if isinstance(manifest.get("has_baked_maps"), bool):
            return manifest["has_baked_maps"]

        entry_path = validate_archive_member_path(manifest.get("entry", DEFAULT_ENTRY_FILENAME))
        if entry_path not in members_by_safe:
            return False

        data = json.loads(zf.read(members_by_safe[entry_path]).decode("utf-8"))
        return bool(data.get("baked_maps"))


def read_package_zip(
    filepath: str,
    extract_assets_dir: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, str]]:
    """Read a `.bmat` ZIP archive and optionally extract asset/generator files.

    Returns `(manifest, data, extracted_files)` where `extracted_files` maps
    normalized archive relative paths to extracted absolute disk paths.
    """
    extracted_files: Dict[str, str] = {}

    with zipfile.ZipFile(filepath, mode="r") as zf:
        members_by_safe: Dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            safe_name = validate_archive_member_path(info.filename)
            members_by_safe[safe_name] = info

        if MANIFEST_FILENAME not in members_by_safe:
            raise ValueError(f"Package is missing {MANIFEST_FILENAME!r}")

        manifest = json.loads(zf.read(members_by_safe[MANIFEST_FILENAME]).decode("utf-8"))
        validate_manifest(manifest)

        entry_path = validate_archive_member_path(manifest.get("entry", DEFAULT_ENTRY_FILENAME))
        if entry_path not in members_by_safe:
            raise ValueError(f"Package is missing entry file {entry_path!r}")

        data = json.loads(zf.read(members_by_safe[entry_path]).decode("utf-8"))
        data = migrate_package_data(manifest, data)

        if manifest["kind"] == PACKAGE_KIND_LAYER_GROUP:
            validate_layer_group_data(data)
        elif manifest["kind"] == PACKAGE_KIND_MATERIAL:
            validate_material_data(data)

        if extract_assets_dir is not None:
            abs_root = os.path.realpath(extract_assets_dir)
            os.makedirs(abs_root, exist_ok=True)

            for safe_name, info in members_by_safe.items():
                if not any(safe_name.startswith(prefix) for prefix in ALLOWED_ASSET_PREFIXES):
                    continue
                target_path = os.path.realpath(os.path.join(abs_root, *safe_name.split("/")))
                # Defense-in-depth check: ensure resolved path stays inside abs_root.
                if os.path.commonpath([abs_root, target_path]) != abs_root:
                    raise ValueError(
                        f"Refusing to extract member outside target directory: {info.filename!r}"
                    )
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                with zf.open(info, mode="r") as src, open(target_path, mode="wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        dst.write(chunk)
                extracted_files[safe_name] = target_path

    return manifest, data, extracted_files


def build_layer_tree(flat_entries: List[Tuple[int, int, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Convert flat `(orig_index, parent_idx, layer_dict)` entries into a nested tree.

    Preserves the input order among siblings. Entries whose `parent_idx` is `-1`
    or is not present in `flat_entries` become roots.
    """
    nodes_by_idx: Dict[int, Dict[str, Any]] = {}
    ordered_entries: List[Tuple[int, int, Dict[str, Any]]] = []

    for orig_idx, parent_idx, layer_dict in flat_entries:
        node = copy.deepcopy(layer_dict)
        if node.get("type") == "GROUP" or "children" in node:
            node.setdefault("children", [])
        nodes_by_idx[orig_idx] = node
        ordered_entries.append((orig_idx, parent_idx, node))

    roots: List[Dict[str, Any]] = []
    for _orig_idx, parent_idx, node in ordered_entries:
        parent_node = nodes_by_idx.get(parent_idx)
        if parent_node is not None and parent_node is not node:
            parent_node.setdefault("children", []).append(node)
        else:
            roots.append(node)

    return roots


def flatten_layer_tree(
    tree_nodes: List[Dict[str, Any]],
    base_parent_idx: int = -1,
) -> List[Tuple[int, Dict[str, Any]]]:
    """Flatten a nested layer tree in pre-order traversal.

    Returns a list of `(relative_parent_idx, layer_dict_without_children)` where:
      - top-level entries use `base_parent_idx` (default `-1`),
      - nested children use the 0-based index of their parent inside the returned list.
    """
    result: List[Tuple[int, Dict[str, Any]]] = []

    def _visit(nodes: List[Dict[str, Any]], parent_pos: int) -> None:
        for node in nodes:
            layer_copy = copy.deepcopy(node)
            children = layer_copy.pop("children", None)
            my_pos = len(result)
            result.append((parent_pos, layer_copy))
            if children:
                _visit(children, my_pos)

    _visit(tree_nodes, base_parent_idx)
    return result


def match_channels(
    exported_channels: List[Dict[str, Any]],
    target_channels: List[Dict[str, Any]],
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Match exported channel descriptors to existing target channels.

    Matching priority:
      1. Exact name match
      2. Case-insensitive name match (preferring same `type`)
      3. Unique `special_type` match for `NORMAL`, `HEIGHT`, `ALPHA`, `VDISP`

    Returns `(mapping, unmatched_exported_channels)` where `mapping` maps
    `exported_channel_name -> target_channel_name`.
    """
    mapping: Dict[str, str] = {}
    used_targets = set()

    target_by_exact: Dict[str, Dict[str, Any]] = {}
    target_by_lower: Dict[str, List[Dict[str, Any]]] = {}
    target_by_special: Dict[str, List[Dict[str, Any]]] = {}

    for tch in target_channels:
        tname = tch["name"]
        target_by_exact[tname] = tch
        target_by_lower.setdefault(tname.lower(), []).append(tch)
        sp = tch.get("special_type", "NONE")
        if sp in SPECIAL_CHANNEL_TYPES:
            target_by_special.setdefault(sp, []).append(tch)

    remaining: List[Dict[str, Any]] = []

    # Pass 1: exact name match.
    for ech in exported_channels:
        ename = ech["name"]
        if ename in target_by_exact and ename not in used_targets:
            mapping[ename] = ename
            used_targets.add(ename)
        else:
            remaining.append(ech)

    # Pass 2: case-insensitive name match (prefer matching type).
    still_remaining: List[Dict[str, Any]] = []
    for ech in remaining:
        ename = ech["name"]
        etype = ech.get("type")
        candidates = [
            c for c in target_by_lower.get(ename.lower(), [])
            if c["name"] not in used_targets
        ]
        chosen = None
        if candidates:
            same_type = [c for c in candidates if c.get("type") == etype]
            chosen = same_type[0] if same_type else candidates[0]
        if chosen is not None:
            mapping[ename] = chosen["name"]
            used_targets.add(chosen["name"])
        else:
            still_remaining.append(ech)

    # Pass 3: unique special_type match.
    exported_special_counts: Dict[str, int] = {}
    for ech in still_remaining:
        sp = ech.get("special_type", "NONE")
        if sp in SPECIAL_CHANNEL_TYPES:
            exported_special_counts[sp] = exported_special_counts.get(sp, 0) + 1

    unmatched: List[Dict[str, Any]] = []
    for ech in still_remaining:
        ename = ech["name"]
        sp = ech.get("special_type", "NONE")
        candidates = [
            c for c in target_by_special.get(sp, [])
            if c["name"] not in used_targets
        ]
        if (
            sp in SPECIAL_CHANNEL_TYPES
            and exported_special_counts.get(sp, 0) == 1
            and len(candidates) == 1
        ):
            mapping[ename] = candidates[0]["name"]
            used_targets.add(candidates[0]["name"])
        else:
            unmatched.append(ech)

    return mapping, unmatched
