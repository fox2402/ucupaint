"""Global `.bmat` Asset Bank storage, scanning, thumbnail cache, and Blender explorer UI.

The filesystem, scanning, filtering, and thumbnail-extraction helpers intentionally
have zero `bpy` dependency so they can be unit-tested outside Blender.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import bpy
    import bpy.utils.previews
    from bpy.props import BoolProperty, EnumProperty, StringProperty
    HAS_BPY = True
except ImportError:
    bpy = None
    HAS_BPY = False

from . import package_format

THUMBNAIL_CACHE_DIRNAME = ".thumbnails"
FOLDER_ALL = "__ALL__"
FOLDER_ROOT = ""
FOLDER_NEW = "__NEW__"
EMPTY_ASSET_SENTINEL = "__EMPTY__"

ASSET_BROWSER_LIBRARY_NAME = "Ucupaint Bank"
ASSET_BROWSER_BLEND_FILENAME = "ucupaint_bank_assets.blend"
ASSET_BROWSER_CATALOG_FILENAME = "blender_assets.cats.txt"
ASSET_BROWSER_INDEX_FILENAME = "asset_browser_index.json"
UCUPAINT_CATALOG_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "ucupaint.package.bank.catalog")

_INVALID_SEGMENT_CHARS_RE = re.compile(r'[<>:"|?*\x00-\x1f]+')

# Module-level caches for fast UI redraws.
_SCAN_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_DIR_CACHE: Dict[str, List[Dict[str, Any]]] = {}

# Keep references to dynamic EnumProperty item lists so Blender's C pointers stay valid.
_ENUM_ITEMS_CACHE: List[Tuple[Any, ...]] = []
_FOLDER_ITEMS_CACHE: List[Tuple[str, str, str]] = []
_DIALOG_FOLDER_ITEMS_CACHE: List[Tuple[str, str, str]] = []

_bank_pcoll: Any = None


# ---------------------------------------------------------------------------
# Pure-Python Bank Core (zero `bpy` dependencies)
# ---------------------------------------------------------------------------

def invalidate_bank_cache() -> None:
    """Clear in-memory scan caches."""
    _SCAN_CACHE.clear()
    _DIR_CACHE.clear()


def sanitize_bank_relpath(rel_folder: str) -> str:
    """Validate and normalize a relative POSIX subfolder path inside the bank.

    Returns `""` for the bank root, or e.g. `"Metals/Painted"`.
    Raises `ValueError` for unsafe paths (`..`, drive letters, null bytes, hidden segments).
    """
    if rel_folder is None:
        return ""
    if not isinstance(rel_folder, str):
        raise ValueError(f"Folder path must be a string, got {type(rel_folder).__name__}")
    if "\x00" in rel_folder:
        raise ValueError("Folder path must not contain null bytes.")

    normalized = rel_folder.strip().replace("\\", "/")
    if not normalized:
        return ""

    if normalized.startswith("/"):
        raise ValueError(f"Bank subfolder must be relative: {rel_folder!r}")

    first_segment = normalized.split("/", 1)[0]
    if ":" in first_segment:
        raise ValueError(f"Bank subfolder must not contain a drive letter: {rel_folder!r}")

    clean_parts: List[str] = []
    for raw_part in normalized.split("/"):
        part = raw_part.strip()
        if not part or part == ".":
            continue
        if part == "..":
            raise ValueError(f"Parent traversal ('..') is not allowed in bank subfolder: {rel_folder!r}")
        if part.startswith("."):
            raise ValueError(f"Hidden folder segments starting with '.' are not allowed: {rel_folder!r}")
        safe_part = _INVALID_SEGMENT_CHARS_RE.sub("_", part).strip(" ._")
        if not safe_part:
            raise ValueError(f"Invalid folder segment: {part!r}")
        clean_parts.append(safe_part)

    return "/".join(clean_parts)


def is_path_inside_bank(filepath: str, bank_dir: str) -> bool:
    """Return True if `filepath` resolves inside `bank_dir`."""
    if not filepath or not bank_dir:
        return False
    try:
        real_bank = os.path.realpath(bank_dir)
        real_file = os.path.realpath(filepath)
        return os.path.commonpath([real_bank, real_file]) == real_bank
    except ValueError:
        # Different drives on Windows.
        return False


def list_bank_folders(bank_dir: str) -> List[str]:
    """Return sorted relative POSIX subfolder paths inside `bank_dir` (excluding root & hidden dirs)."""
    if not bank_dir or not os.path.isdir(bank_dir):
        return []
    folders: List[str] = []
    real_root = os.path.realpath(bank_dir)
    for cur_dir, dirnames, _filenames in os.walk(real_root):
        # Skip hidden directories such as .thumbnails in-place.
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        rel = os.path.relpath(cur_dir, real_root).replace("\\", "/")
        if rel != ".":
            folders.append(rel)
    return sorted(folders)


def create_bank_folder(bank_dir: str, subfolder: str) -> str:
    """Create a validated subfolder inside `bank_dir` and return its normalized relative path."""
    rel = sanitize_bank_relpath(subfolder)
    if not rel:
        raise ValueError("Subfolder name cannot be empty.")
    abs_target = os.path.join(bank_dir, *rel.split("/"))
    os.makedirs(abs_target, exist_ok=True)
    invalidate_bank_cache()
    return rel


def _sanitize_ucup_filename(name: str) -> str:
    stem = name
    if stem.lower().endswith(package_format.PACKAGE_EXTENSION):
        stem = stem[: -len(package_format.PACKAGE_EXTENSION)]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem.strip()).strip("._")
    return (cleaned or "package") + package_format.PACKAGE_EXTENSION


def save_package_to_bank(
    src_filepath: str,
    bank_dir: str,
    subfolder: str = "",
    filename: str = "",
    overwrite: bool = False,
) -> str:
    """Validate and copy a `.bmat` package file into `bank_dir[/subfolder]`."""
    if not src_filepath or not os.path.isfile(src_filepath):
        raise FileNotFoundError(f"Source package not found: {src_filepath}")

    # Validate archive & manifest before saving to the bank.
    manifest = package_format.inspect_package_manifest(src_filepath)

    rel_folder = sanitize_bank_relpath(subfolder)
    target_dir = os.path.join(bank_dir, *rel_folder.split("/")) if rel_folder else bank_dir
    os.makedirs(target_dir, exist_ok=True)

    raw_name = filename or os.path.basename(src_filepath) or manifest.get("name", "package")
    safe_name = _sanitize_ucup_filename(raw_name)
    dst_path = os.path.join(target_dir, safe_name)

    if os.path.realpath(src_filepath) == os.path.realpath(dst_path):
        invalidate_bank_cache()
        return dst_path

    if not overwrite and os.path.exists(dst_path):
        stem = safe_name[: -len(package_format.PACKAGE_EXTENSION)]
        counter = 1
        while True:
            candidate = os.path.join(target_dir, f"{stem}_{counter}{package_format.PACKAGE_EXTENSION}")
            if not os.path.exists(candidate):
                dst_path = candidate
                break
            counter += 1

    shutil.copy2(src_filepath, dst_path)
    invalidate_bank_cache()
    return dst_path


def delete_bank_entry(filepath: str, bank_dir: str) -> None:
    """Delete a `.bmat` package strictly inside `bank_dir`."""
    if not is_path_inside_bank(filepath, bank_dir):
        raise ValueError(f"Refusing to delete file outside bank directory: {filepath!r}")
    if os.path.isfile(filepath):
        os.remove(filepath)
    invalidate_bank_cache()


def _extract_cached_preview(abs_path: str, mtime_ns: int, size: int, cache_dir: str) -> Optional[str]:
    digest = hashlib.sha1(f"{abs_path}|{mtime_ns}|{size}".encode("utf-8")).hexdigest()[:20]
    cached_png = os.path.join(cache_dir, f"{digest}.png")
    if os.path.isfile(cached_png):
        return cached_png

    try:
        preview_bytes = package_format.read_package_preview(abs_path)
    except Exception:
        return None
    if not preview_bytes:
        return None

    os.makedirs(cache_dir, exist_ok=True)
    with open(cached_png, "wb") as fh:
        fh.write(preview_bytes)
    return cached_png


def scan_bank_entries(
    bank_dir: str,
    cache_dir: Optional[str] = None,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Scan `bank_dir` recursively for valid `.bmat` packages and cache manifest + previews."""
    if force_refresh:
        invalidate_bank_cache()

    if not bank_dir or not os.path.isdir(bank_dir):
        return []

    real_root = os.path.realpath(bank_dir)
    entries: List[Dict[str, Any]] = []

    for cur_dir, dirnames, filenames in os.walk(real_root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        rel_dir = os.path.relpath(cur_dir, real_root).replace("\\", "/")
        folder = "" if rel_dir == "." else rel_dir

        for fname in sorted(filenames):
            if not fname.lower().endswith(package_format.PACKAGE_EXTENSION):
                continue
            abs_path = os.path.join(cur_dir, fname)
            try:
                st = os.stat(abs_path)
            except OSError:
                continue

            cache_key = (abs_path, int(st.st_mtime_ns), int(st.st_size))
            cached_entry = _SCAN_CACHE.get(cache_key)
            if cached_entry is not None:
                if cache_dir and cached_entry.get("has_preview") and not cached_entry.get("preview_path"):
                    cached_entry = dict(cached_entry)
                    cached_entry["preview_path"] = _extract_cached_preview(
                        abs_path, cache_key[1], cache_key[2], cache_dir
                    )
                    _SCAN_CACHE[cache_key] = cached_entry
                entries.append(cached_entry)
                continue

            try:
                manifest = package_format.inspect_package_manifest(abs_path)
            except Exception:
                # Skip corrupted or incompatible packages gracefully.
                continue

            if isinstance(manifest.get("has_baked_maps"), bool):
                has_baked_maps = manifest["has_baked_maps"]
            elif manifest.get("kind") == package_format.PACKAGE_KIND_MATERIAL:
                try:
                    has_baked_maps = package_format.package_has_baked_maps(abs_path)
                except Exception:
                    has_baked_maps = False
            else:
                has_baked_maps = False

            has_preview = bool(manifest.get("preview"))
            preview_path: Optional[str] = None
            if has_preview and cache_dir:
                preview_path = _extract_cached_preview(abs_path, cache_key[1], cache_key[2], cache_dir)

            entry: Dict[str, Any] = {
                "id": abs_path,
                "filepath": abs_path,
                "filename": fname,
                "folder": folder,
                "name": manifest.get("name") or os.path.splitext(fname)[0],
                "kind": manifest.get("kind", package_format.PACKAGE_KIND_MATERIAL),
                "author": manifest.get("author", ""),
                "license": manifest.get("license", ""),
                "tags": list(manifest.get("tags") or []),
                "has_baked_maps": has_baked_maps,
                "has_preview": has_preview,
                "preview_path": preview_path,
                "mtime_ns": cache_key[1],
                "size": cache_key[2],
            }
            _SCAN_CACHE[cache_key] = entry
            entries.append(entry)

    entries.sort(key=lambda e: (e["folder"].lower(), e["name"].lower(), e["filename"].lower()))
    _DIR_CACHE[real_root] = entries
    return entries


def filter_bank_entries(
    entries: List[Dict[str, Any]],
    kind_filter: str = "ALL",
    folder_filter: str = FOLDER_ALL,
    recursive: bool = True,
    search_query: str = "",
) -> List[Dict[str, Any]]:
    """Filter scanned bank entries by kind, folder, recursion, and search text."""
    query = (search_query or "").strip().lower()
    result: List[Dict[str, Any]] = []

    for entry in entries:
        if kind_filter and kind_filter != "ALL" and entry.get("kind") != kind_filter:
            continue

        efolder = entry.get("folder", "")
        if folder_filter == FOLDER_ALL:
            pass
        elif folder_filter == FOLDER_ROOT:
            if not recursive and efolder != "":
                continue
        else:
            if recursive:
                if efolder != folder_filter and not efolder.startswith(folder_filter + "/"):
                    continue
            else:
                if efolder != folder_filter:
                    continue

        if query:
            haystack = " ".join(
                [
                    entry.get("name", ""),
                    entry.get("author", ""),
                    entry.get("folder", ""),
                    " ".join(entry.get("tags") or []),
                ]
            ).lower()
            if query not in haystack:
                continue

        result.append(entry)

    return result


# ---------------------------------------------------------------------------
# Pure-Python Asset Browser Catalog & Proxy Index Helpers
# ---------------------------------------------------------------------------

def catalog_path_for_entry(kind: str, folder: str) -> str:
    """Return the Blender Asset Browser catalog path for a bank entry."""
    root_by_kind = {
        package_format.PACKAGE_KIND_MATERIAL: "Materials",
        package_format.PACKAGE_KIND_LAYER_GROUP: "Layers",
        package_format.PACKAGE_KIND_GENERATOR: "Generators",
    }
    base = root_by_kind.get(kind, "Other")
    clean_folder = sanitize_bank_relpath(folder) if folder else ""
    return f"{base}/{clean_folder}" if clean_folder else base


def catalog_uuid_for_path(catalog_path: str) -> str:
    """Return a stable UUID string for a given catalog path."""
    return str(uuid.uuid5(UCUPAINT_CATALOG_NAMESPACE, catalog_path))


def _expand_catalog_ancestors(paths: Set[str]) -> List[str]:
    expanded: Set[str] = set()
    for p in paths:
        parts = [seg for seg in p.split("/") if seg]
        for i in range(1, len(parts) + 1):
            expanded.add("/".join(parts[:i]))
    return sorted(expanded)


def write_blender_asset_catalogs(bank_dir: str, entries: List[Dict[str, Any]]) -> Dict[str, str]:
    """Generate `blender_assets.cats.txt` mapping bank folders to Asset Browser catalogs.

    Preserves any existing custom (non-Ucupaint) catalog lines.
    Returns `{catalog_path: uuid_str}`.
    """
    os.makedirs(bank_dir, exist_ok=True)
    cats_path = os.path.join(bank_dir, ASSET_BROWSER_CATALOG_FILENAME)

    raw_paths: Set[str] = set()
    for entry in entries:
        raw_paths.add(catalog_path_for_entry(entry.get("kind", "material"), entry.get("folder", "")))

    managed_paths = _expand_catalog_ancestors(raw_paths)
    managed_map: Dict[str, str] = {p: catalog_uuid_for_path(p) for p in managed_paths}
    managed_uuids: Set[str] = set(managed_map.values())

    custom_lines: List[str] = []
    if os.path.isfile(cats_path):
        try:
            with open(cats_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#") or stripped.startswith("VERSION "):
                        continue
                    cols = stripped.split(":")
                    if len(cols) < 2:
                        continue
                    cid, cpath = cols[0].strip(), cols[1].strip()
                    if cid in managed_uuids or cpath in managed_map:
                        continue
                    custom_lines.append(stripped)
        except OSError:
            custom_lines = []

    out_lines: List[str] = [
        "# Ucupaint Asset Bank catalog definition file",
        "VERSION 1",
        "",
    ]
    for cpath in managed_paths:
        simple = cpath.rsplit("/", 1)[-1]
        out_lines.append(f"{managed_map[cpath]}:{cpath}:{simple}")
    out_lines.extend(custom_lines)

    with open(cats_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out_lines) + "\n")

    return managed_map


def build_unique_proxy_asset_name(entry: Dict[str, Any], used_names: Set[str]) -> str:
    """Compute a unique Blender datablock name (<= 63 chars) for a proxy asset."""
    raw_base = (entry.get("name") or "Ucupaint Asset").strip()
    folder = (entry.get("folder") or "").strip()
    candidate = raw_base[:63]
    if candidate not in used_names:
        used_names.add(candidate)
        return candidate

    if folder:
        suffix = f" ({folder.rsplit('/', 1)[-1]})"
        candidate = f"{raw_base[: max(1, 63 - len(suffix))]}{suffix}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate

    idx = 1
    while True:
        suffix = f"_{idx}"
        candidate = f"{raw_base[: max(1, 63 - len(suffix))]}{suffix}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        idx += 1


def write_asset_browser_index(bank_dir: str, index_data: Dict[str, Dict[str, Any]]) -> str:
    cache_dir = os.path.join(bank_dir, THUMBNAIL_CACHE_DIRNAME)
    os.makedirs(cache_dir, exist_ok=True)
    index_path = os.path.join(cache_dir, ASSET_BROWSER_INDEX_FILENAME)
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index_data, fh, indent=2, ensure_ascii=False)
    return index_path


def read_asset_browser_index(bank_dir: str) -> Dict[str, Dict[str, Any]]:
    index_path = os.path.join(bank_dir, THUMBNAIL_CACHE_DIRNAME, ASSET_BROWSER_INDEX_FILENAME)
    if not os.path.isfile(index_path):
        return {}
    try:
        with open(index_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Blender Integration (previews, UI properties, operators, explorer drawer)
# ---------------------------------------------------------------------------

if HAS_BPY:
    from .common import (
        get_active_material,
        get_active_ypaint_node,
        get_addon_title,
        get_operator_description,
        get_user_preferences,
    )
    from . import ListItem

    def get_default_bank_directory(create: bool = False) -> str:
        """Return the default user-writable `.bmat` bank folder."""
        if hasattr(bpy.utils, "extension_path_user"):
            try:
                return bpy.utils.extension_path_user(__package__, path="bank", create=create)
            except Exception:
                pass
        datafiles = bpy.utils.user_resource("DATAFILES")
        default_dir = os.path.join(datafiles, "ucupaint_bank")
        if create:
            os.makedirs(default_dir, exist_ok=True)
        return default_dir

    def get_bank_directory(create: bool = False) -> str:
        """Return the configured global `.bmat` bank folder (falling back to default)."""
        raw = ""
        try:
            prefs = get_user_preferences()
            raw = getattr(prefs, "package_bank_dir", "") or ""
        except Exception:
            raw = ""

        if raw.strip():
            resolved = os.path.expanduser(bpy.path.abspath(raw.strip()))
        else:
            resolved = get_default_bank_directory(create=create)

        if create and resolved:
            os.makedirs(resolved, exist_ok=True)
        return resolved

    def get_thumbnail_cache_dir(bank_dir: str) -> str:
        return os.path.join(bank_dir, THUMBNAIL_CACHE_DIRNAME)

    def _get_preview_collection():
        global _bank_pcoll
        if _bank_pcoll is None:
            _bank_pcoll = bpy.utils.previews.new()
        return _bank_pcoll

    def clear_bank_previews() -> None:
        global _bank_pcoll
        if _bank_pcoll is not None:
            try:
                bpy.utils.previews.remove(_bank_pcoll)
            except Exception:
                pass
            _bank_pcoll = None

    def _fallback_icon_for_kind(kind: str) -> str:
        if kind == package_format.PACKAGE_KIND_MATERIAL:
            return "MATERIAL"
        if kind == package_format.PACKAGE_KIND_LAYER_GROUP:
            return "RENDERLAYERS"
        return "NODETREE"

    def load_bank_preview_icon(preview_path: Optional[str], kind: str) -> Any:
        """Load a cached preview PNG into `bpy.utils.previews` and return its icon_id or fallback name."""
        if preview_path and os.path.isfile(preview_path):
            pcoll = _get_preview_collection()
            if preview_path in pcoll:
                return pcoll[preview_path].icon_id
            try:
                thumb = pcoll.load(preview_path, preview_path, "IMAGE")
                return thumb.icon_id
            except Exception:
                pass
        return _fallback_icon_for_kind(kind)

    def _get_cached_or_scan_entries() -> List[Dict[str, Any]]:
        bank_dir = get_bank_directory(create=False)
        if not bank_dir or not os.path.isdir(bank_dir):
            return []
        real_root = os.path.realpath(bank_dir)
        if real_root in _DIR_CACHE:
            return _DIR_CACHE[real_root]
        return scan_bank_entries(bank_dir, cache_dir=get_thumbnail_cache_dir(bank_dir))

    def _get_filtered_entries(bank_ui: Any) -> List[Dict[str, Any]]:
        entries = _get_cached_or_scan_entries()
        return filter_bank_entries(
            entries,
            kind_filter=bank_ui.kind_filter,
            folder_filter=bank_ui.folder_filter,
            recursive=bank_ui.recursive,
            search_query=bank_ui.search_query,
        )

    def get_selected_bank_entry(context: Any) -> Optional[Dict[str, Any]]:
        bank_ui = getattr(context.window_manager, "yp_bank", None)
        if bank_ui is None:
            return None
        active_id = bank_ui.active_asset
        if not active_id or active_id == EMPTY_ASSET_SENTINEL:
            return None
        for entry in _get_filtered_entries(bank_ui):
            if entry["id"] == active_id:
                return entry
        return None

    def _enum_bank_folder_filter_items(self, context):
        global _FOLDER_ITEMS_CACHE
        bank_dir = get_bank_directory(create=False)
        items: List[Tuple[str, str, str]] = [
            (FOLDER_ALL, "All Folders", "Show packages from every folder in the bank"),
            (FOLDER_ROOT, "Root", "Show packages at the top level of the bank"),
        ]
        for folder in list_bank_folders(bank_dir):
            items.append((folder, folder, f"Show packages inside '{folder}'"))
        _FOLDER_ITEMS_CACHE = items
        return _FOLDER_ITEMS_CACHE

    def get_bank_folder_choice_items(self, context):
        """Dynamic folder picker items shared by save-to-bank and import confirmation dialogs."""
        global _DIALOG_FOLDER_ITEMS_CACHE
        bank_dir = get_bank_directory(create=False)
        items: List[Tuple[str, str, str]] = [
            (FOLDER_ROOT, "Root (Bank Top Level)", "Save directly inside the global bank folder"),
        ]
        for folder in list_bank_folders(bank_dir):
            items.append((folder, folder, f"Save inside '{folder}'"))
        items.append((FOLDER_NEW, "+ New Subfolder...", "Create a new subfolder inside the bank"))
        _DIALOG_FOLDER_ITEMS_CACHE = items
        return _DIALOG_FOLDER_ITEMS_CACHE

    def _enum_bank_asset_items(self, context):
        global _ENUM_ITEMS_CACHE
        filtered = _get_filtered_entries(self)
        if not filtered:
            _ENUM_ITEMS_CACHE = [
                (EMPTY_ASSET_SENTINEL, "No Packages", "No .bmat files match the current filter", "INFO", 0)
            ]
            return _ENUM_ITEMS_CACHE

        items: List[Tuple[Any, ...]] = []
        for idx, entry in enumerate(filtered):
            icon = load_bank_preview_icon(entry.get("preview_path"), entry.get("kind", "material"))
            desc_parts = [entry.get("kind", "package").replace("_", " ").title()]
            if entry.get("folder"):
                desc_parts.append(f"Folder: {entry['folder']}")
            if entry.get("has_baked_maps"):
                desc_parts.append("Includes baked maps")
            if entry.get("author"):
                desc_parts.append(f"by {entry['author']}")
            desc = " | ".join(desc_parts)
            items.append((entry["id"], entry["name"], desc, icon, idx))

        _ENUM_ITEMS_CACHE = items
        return _ENUM_ITEMS_CACHE

    def _resolve_dialog_folder(bank_folder: str, new_bank_folder: str) -> str:
        if bank_folder == FOLDER_NEW:
            return sanitize_bank_relpath(new_bank_folder)
        return sanitize_bank_relpath(bank_folder)

    def _tag_redraw(context: Any) -> None:
        try:
            for window in context.window_manager.windows:
                for area in window.screen.areas:
                    area.tag_redraw()
        except Exception:
            pass

    def _get_asset_browser_blend_path(bank_dir: str) -> str:
        return os.path.join(bank_dir, ASSET_BROWSER_BLEND_FILENAME)

    def ensure_blender_asset_library(
        bank_dir: str,
        library_name: str = ASSET_BROWSER_LIBRARY_NAME,
    ) -> Optional[Any]:
        """Ensure Blender's Preferences register the bank directory as an Asset Library."""
        try:
            libs = bpy.context.preferences.filepaths.asset_libraries
        except Exception:
            return None

        real_bank = os.path.realpath(bank_dir)
        matched = libs.get(library_name)
        if matched is None:
            for lib_item in libs:
                try:
                    if lib_item.path and os.path.realpath(lib_item.path) == real_bank:
                        matched = lib_item
                        break
                except Exception:
                    continue

        if matched is None:
            try:
                matched = libs.new(name=library_name, directory=bank_dir)
            except Exception:
                try:
                    bpy.ops.preferences.asset_library_add(directory=bank_dir)
                    matched = libs[-1] if len(libs) > 0 else None
                except Exception:
                    return None

        if matched is not None:
            matched.name = library_name
            matched.path = bank_dir
            if hasattr(matched, "import_method"):
                try:
                    matched.import_method = "APPEND"
                except Exception:
                    pass
        return matched

    def refresh_open_asset_browsers(context: Any) -> None:
        if context is None or not getattr(context, "window_manager", None):
            return
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type != "FILE_BROWSER":
                    continue
                space = area.spaces.active if area.spaces else None
                if space is not None and getattr(space, "browse_mode", "") == "ASSETS":
                    try:
                        with context.temp_override(window=window, area=area):
                            bpy.ops.asset.library_refresh()
                    except Exception:
                        pass

    def _safe_sync_bank(context: Any = None) -> None:
        try:
            sync_bank_to_asset_browser(context=context)
        except Exception:
            pass

    def sync_bank_to_asset_browser(
        context: Any = None,
        bank_dir: Optional[str] = None,
        ensure_library: bool = True,
    ) -> Dict[str, Any]:
        """Generate Asset Browser catalog + lightweight proxy `.blend` for the `.bmat` bank."""
        resolved_dir = bank_dir or get_bank_directory(create=True)
        os.makedirs(resolved_dir, exist_ok=True)
        if ensure_library:
            ensure_blender_asset_library(resolved_dir)

        entries = scan_bank_entries(
            resolved_dir,
            cache_dir=get_thumbnail_cache_dir(resolved_dir),
            force_refresh=True,
        )
        catalog_map = write_blender_asset_catalogs(resolved_dir, entries)
        blend_path = _get_asset_browser_blend_path(resolved_dir)
        real_root = os.path.realpath(resolved_dir)

        temp_datablocks: List[Any] = []
        index_data: Dict[str, Dict[str, Any]] = {}
        used_names: Set[str] = set()

        try:
            for entry in entries:
                kind = entry.get("kind", package_format.PACKAGE_KIND_MATERIAL)
                proxy_name = build_unique_proxy_asset_name(entry, used_names)
                relpath = os.path.relpath(entry["filepath"], real_root).replace("\\", "/")

                if kind == package_format.PACKAGE_KIND_MATERIAL:
                    db = bpy.data.materials.new(name=f"__ucup_proxy__{proxy_name}")
                else:
                    db = bpy.data.node_groups.new(name=f"__ucup_proxy__{proxy_name}", type="ShaderNodeTree")
                db.name = proxy_name
                temp_datablocks.append(db)

                db["ucup_relpath"] = relpath
                db["ucup_kind"] = kind
                db["ucup_name"] = entry["name"]

                db.asset_mark()
                ad = db.asset_data
                cat_path = catalog_path_for_entry(kind, entry.get("folder", ""))
                if cat_path in catalog_map:
                    ad.catalog_id = catalog_map[cat_path]
                if entry.get("author"):
                    ad.author = entry["author"]
                if hasattr(ad, "license") and entry.get("license"):
                    try:
                        ad.license = entry["license"]
                    except Exception:
                        pass

                desc_parts = [kind.replace("_", " ").title()]
                if entry.get("folder"):
                    desc_parts.append(f"Folder: {entry['folder']}")
                if entry.get("has_baked_maps"):
                    desc_parts.append("Includes baked maps")
                desc_parts.append(f"File: {relpath}")
                ad.description = " | ".join(desc_parts)

                tag_values = ["bmat", kind]
                if entry.get("has_baked_maps"):
                    tag_values.append("baked")
                tag_values.extend(entry.get("tags") or [])
                seen_tags: Set[str] = set()
                for t in tag_values:
                    t_clean = str(t).strip()
                    if t_clean and t_clean.lower() not in seen_tags:
                        seen_tags.add(t_clean.lower())
                        ad.tags.new(t_clean, skip_if_exists=True)

                preview_path = entry.get("preview_path")
                if preview_path and os.path.isfile(preview_path):
                    try:
                        with bpy.context.temp_override(id=db):
                            bpy.ops.ed.lib_id_load_custom_preview(filepath=preview_path)
                    except Exception:
                        pass

                index_data[db.name] = {
                    "relpath": relpath,
                    "kind": kind,
                    "name": entry["name"],
                    "has_baked_maps": bool(entry.get("has_baked_maps", False)),
                }

            if temp_datablocks:
                bpy.data.libraries.write(blend_path, set(temp_datablocks), fake_user=True)
            elif os.path.isfile(blend_path):
                try:
                    os.remove(blend_path)
                except OSError:
                    pass
        finally:
            for db in temp_datablocks:
                try:
                    if isinstance(db, bpy.types.Material) and db.name in bpy.data.materials:
                        bpy.data.materials.remove(db, do_unlink=True)
                    elif isinstance(db, bpy.types.NodeTree) and db.name in bpy.data.node_groups:
                        bpy.data.node_groups.remove(db, do_unlink=True)
                except Exception:
                    pass

        write_asset_browser_index(resolved_dir, index_data)
        if context is not None:
            refresh_open_asset_browsers(context)

        return {
            "blend_path": blend_path,
            "catalog_path": os.path.join(resolved_dir, ASSET_BROWSER_CATALOG_FILENAME),
            "count": len(entries),
            "index": index_data,
        }

    def resolve_asset_browser_ucup_entry(asset: Any) -> Optional[Dict[str, Any]]:
        """Resolve a selected Asset Browser asset back to its `.bmat` bank entry, if any."""
        if asset is None:
            return None
        lib_path = getattr(asset, "full_library_path", "") or ""
        if not lib_path:
            return None
        bank_dir = get_bank_directory(create=False)
        if not bank_dir:
            return None
        expected_blend = _get_asset_browser_blend_path(bank_dir)
        try:
            if os.path.realpath(lib_path) != os.path.realpath(expected_blend):
                return None
        except Exception:
            return None

        index_data = read_asset_browser_index(bank_dir)
        meta = index_data.get(asset.name)
        if not meta:
            return None
        relpath = meta.get("relpath", "")
        if not relpath:
            return None
        abs_ucup = os.path.realpath(os.path.join(bank_dir, *relpath.split("/")))
        if not is_path_inside_bank(abs_ucup, bank_dir) or not os.path.isfile(abs_ucup):
            return None
        return {
            "filepath": abs_ucup,
            "relpath": relpath,
            "kind": meta.get("kind", package_format.PACKAGE_KIND_MATERIAL),
            "name": meta.get("name", asset.name),
            "has_baked_maps": bool(meta.get("has_baked_maps", False)),
        }

    def resolve_proxy_material_ucup_path(mat: Any) -> Optional[str]:
        """If `mat` is a dragged-in Ucupaint bank proxy, return its backing `.bmat` path."""
        if mat is None or "ucup_relpath" not in mat:
            return None
        relpath = str(mat.get("ucup_relpath", "")).replace("\\", "/")
        if not relpath:
            return None
        bank_dir = get_bank_directory(create=False)
        if not bank_dir:
            return None
        abs_ucup = os.path.realpath(os.path.join(bank_dir, *relpath.split("/")))
        if is_path_inside_bank(abs_ucup, bank_dir) and os.path.isfile(abs_ucup):
            return abs_ucup
        return None

    class YPaintBankUI(bpy.types.PropertyGroup):
        kind_filter: EnumProperty(
            name="Type",
            items=(
                ("ALL", "All", "Show all package types"),
                (package_format.PACKAGE_KIND_MATERIAL, "Materials", "Show material packages"),
                (package_format.PACKAGE_KIND_LAYER_GROUP, "Layers", "Show layer and layer group packages"),
                (package_format.PACKAGE_KIND_GENERATOR, "Generators", "Show generator packages"),
            ),
            default="ALL",
        )

        folder_filter: EnumProperty(
            name="Folder",
            description="Filter bank packages by subfolder",
            items=_enum_bank_folder_filter_items,
        )

        recursive: BoolProperty(
            name="Include Subfolders",
            description="Show packages inside nested subfolders of the selected folder",
            default=True,
        )

        search_query: StringProperty(
            name="Search",
            description="Filter bank packages by name, author, folder, or tags",
            default="",
            options={"TEXTEDIT_UPDATE"},
        )

        active_asset: EnumProperty(
            name="Asset",
            description="Select a .bmat package from the global asset bank",
            items=_enum_bank_asset_items,
        )

        assign_to_active_object: BoolProperty(
            name="Assign to Active Object",
            description="Assign imported material directly to the active object's slot",
            default=False,
        )

    class YPackageBankRefresh(bpy.types.Operator):
        bl_idname = "wm.y_refresh_package_bank"
        bl_label = "Refresh Asset Bank"
        bl_description = "Rescan the global .bmat asset bank and reload preview thumbnails"
        bl_options = {"REGISTER"}

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def execute(self, context):
            clear_bank_previews()
            bank_dir = get_bank_directory(create=False)
            if bank_dir and os.path.isdir(bank_dir):
                scan_bank_entries(
                    bank_dir,
                    cache_dir=get_thumbnail_cache_dir(bank_dir),
                    force_refresh=True,
                )
            else:
                invalidate_bank_cache()
            _safe_sync_bank(context)
            _tag_redraw(context)
            return {"FINISHED"}

    class YPackageBankOpenFolder(bpy.types.Operator):
        bl_idname = "wm.y_open_package_bank_folder"
        bl_label = "Open Bank Folder"
        bl_description = "Open the global .bmat asset bank folder in your OS file explorer"
        bl_options = {"REGISTER"}

        use_active_subfolder: BoolProperty(
            name="Open Active Subfolder",
            default=False,
            options={"HIDDEN"},
        )

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def execute(self, context):
            bank_dir = get_bank_directory(create=True)
            target = bank_dir
            if self.use_active_subfolder:
                bank_ui = getattr(context.window_manager, "yp_bank", None)
                if bank_ui and bank_ui.folder_filter not in (FOLDER_ALL, FOLDER_ROOT):
                    candidate = os.path.join(bank_dir, *bank_ui.folder_filter.split("/"))
                    if os.path.isdir(candidate):
                        target = candidate
            bpy.ops.wm.path_open(filepath=target)
            return {"FINISHED"}

    class YPackageBankCreateFolder(bpy.types.Operator):
        bl_idname = "wm.y_create_package_bank_folder"
        bl_label = "New Bank Folder"
        bl_description = "Create a new subfolder inside the global .bmat asset bank"
        bl_options = {"REGISTER"}

        folder_name: StringProperty(
            name="Folder Path",
            description="Subfolder name relative to the bank root (e.g. Metals or Metals/Painted)",
            default="",
        )

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def invoke(self, context, event):
            bank_ui = getattr(context.window_manager, "yp_bank", None)
            if bank_ui and bank_ui.folder_filter not in (FOLDER_ALL, FOLDER_ROOT) and not self.folder_name:
                self.folder_name = bank_ui.folder_filter + "/"
            return context.window_manager.invoke_props_dialog(self, width=320)

        def draw(self, context):
            self.layout.prop(self, "folder_name")

        def execute(self, context):
            bank_dir = get_bank_directory(create=True)
            try:
                rel = create_bank_folder(bank_dir, self.folder_name)
            except Exception as exc:
                self.report({"ERROR"}, f"Could not create folder: {exc}")
                return {"CANCELLED"}
            bank_ui = getattr(context.window_manager, "yp_bank", None)
            if bank_ui:
                try:
                    bank_ui.folder_filter = rel
                except Exception:
                    pass
            _safe_sync_bank(context)
            _tag_redraw(context)
            self.report({"INFO"}, f"Created bank folder '{rel}'")
            return {"FINISHED"}

    class YPackageBankDeleteAsset(bpy.types.Operator):
        bl_idname = "wm.y_delete_package_bank_asset"
        bl_label = "Delete Bank Package"
        bl_description = "Delete the selected .bmat file from the global asset bank"
        bl_options = {"REGISTER"}

        @classmethod
        def poll(cls, context):
            return get_selected_bank_entry(context) is not None

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def invoke(self, context, event):
            return context.window_manager.invoke_confirm(self, event)

        def execute(self, context):
            entry = get_selected_bank_entry(context)
            if not entry:
                self.report({"ERROR"}, "No bank package selected.")
                return {"CANCELLED"}
            bank_dir = get_bank_directory(create=False)
            try:
                delete_bank_entry(entry["filepath"], bank_dir)
            except Exception as exc:
                self.report({"ERROR"}, f"Failed to delete package: {exc}")
                return {"CANCELLED"}
            clear_bank_previews()
            _safe_sync_bank(context)
            _tag_redraw(context)
            self.report({"INFO"}, f"Deleted '{entry['name']}' from asset bank")
            return {"FINISHED"}

    class YPackageBankImportSelected(bpy.types.Operator):
        bl_idname = "wm.y_import_package_bank_asset"
        bl_label = "Import Selected"
        bl_description = "Import the selected .bmat package from the global asset bank"
        bl_options = {"REGISTER", "UNDO"}

        @classmethod
        def poll(cls, context):
            entry = get_selected_bank_entry(context)
            if not entry:
                return False
            if entry["kind"] == package_format.PACKAGE_KIND_LAYER_GROUP:
                return context.object is not None and get_active_ypaint_node() is not None
            if entry["kind"] == package_format.PACKAGE_KIND_MATERIAL:
                return True
            return False

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def execute(self, context):
            entry = get_selected_bank_entry(context)
            if not entry:
                self.report({"ERROR"}, "No bank package selected.")
                return {"CANCELLED"}

            bank_ui = getattr(context.window_manager, "yp_bank", None)
            if entry["kind"] == package_format.PACKAGE_KIND_MATERIAL:
                assign = bool(bank_ui.assign_to_active_object) if bank_ui else False
                return bpy.ops.wm.y_import_material_package(
                    filepath=entry["filepath"],
                    assign_to_active_object=assign,
                    import_mode="ASK",
                    skip_bank_prompt=True,
                )
            if entry["kind"] == package_format.PACKAGE_KIND_LAYER_GROUP:
                return bpy.ops.wm.y_import_layer_package(
                    filepath=entry["filepath"],
                    skip_bank_prompt=True,
                )

            self.report({"WARNING"}, f"Package kind '{entry['kind']}' is not yet importable.")
            return {"CANCELLED"}

    class YPackageBankSaveMaterial(bpy.types.Operator):
        bl_idname = "wm.y_save_material_to_bank"
        bl_label = "Save Material to Bank"
        bl_description = "Export the active Ucupaint material directly into the global .bmat asset bank"
        bl_options = {"REGISTER"}

        package_name: StringProperty(
            name="Package Name",
            description="Display name stored in manifest.json",
            default="",
        )
        bank_folder: EnumProperty(
            name="Folder",
            description="Target subfolder in the global bank",
            items=get_bank_folder_choice_items,
        )
        new_bank_folder: StringProperty(
            name="New Subfolder",
            description="New subfolder path to create (e.g. Metals or Metals/Painted)",
            default="",
        )
        author: StringProperty(name="Author", default="")
        tags: StringProperty(name="Tags", description="Comma-separated tags", default="")
        include_baked_maps: BoolProperty(name="Include Baked Maps", default=True)
        include_preview: BoolProperty(name="Include Preview Thumbnail", default=True)

        @classmethod
        def poll(cls, context):
            return get_active_material() is not None and get_active_ypaint_node() is not None

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def invoke(self, context, event):
            mat = get_active_material()
            if mat and not self.package_name:
                self.package_name = mat.name
            bank_ui = getattr(context.window_manager, "yp_bank", None)
            if bank_ui and bank_ui.folder_filter not in (FOLDER_ALL, FOLDER_ROOT):
                try:
                    self.bank_folder = bank_ui.folder_filter
                except Exception:
                    pass
            return context.window_manager.invoke_props_dialog(self, width=360)

        def draw(self, context):
            col = self.layout.column()
            col.prop(self, "package_name")
            col.prop(self, "bank_folder")
            if self.bank_folder == FOLDER_NEW:
                col.prop(self, "new_bank_folder")
            col.prop(self, "author")
            col.prop(self, "tags")
            col.prop(self, "include_baked_maps")
            col.prop(self, "include_preview")

        def execute(self, context):
            from . import package_io

            mat = get_active_material()
            node = get_active_ypaint_node()
            if not mat or not node:
                self.report({"ERROR"}, "No active material with " + get_addon_title() + " node!")
                return {"CANCELLED"}

            try:
                rel_folder = _resolve_dialog_folder(self.bank_folder, self.new_bank_folder)
                if self.bank_folder == FOLDER_NEW and not rel_folder:
                    raise ValueError("Enter a subfolder name or pick an existing folder.")
                bank_dir = get_bank_directory(create=True)
                target_dir = os.path.join(bank_dir, *rel_folder.split("/")) if rel_folder else bank_dir
                os.makedirs(target_dir, exist_ok=True)
                pkg_name = self.package_name.strip() or mat.name
                out_path = os.path.join(target_dir, _sanitize_ucup_filename(pkg_name))
                tag_list = [t.strip() for t in self.tags.split(",") if t.strip()]

                saved_path, _manifest, warnings = package_io.export_material_to_package(
                    mat=mat,
                    yp_node=node,
                    filepath=out_path,
                    package_name=pkg_name,
                    author=self.author,
                    tags=tag_list,
                    include_baked_maps=self.include_baked_maps,
                    include_preview=self.include_preview,
                )
            except Exception as exc:
                self.report({"ERROR"}, f"Failed to save material to bank: {exc}")
                return {"CANCELLED"}

            for msg in warnings:
                self.report({"WARNING"}, msg)
            invalidate_bank_cache()
            _safe_sync_bank(context)
            _tag_redraw(context)
            self.report({"INFO"}, f"Saved material to bank: {saved_path}")
            return {"FINISHED"}

    class YPackageBankSaveLayer(bpy.types.Operator):
        bl_idname = "wm.y_save_layer_to_bank"
        bl_label = "Save Layer / Group to Bank"
        bl_description = "Export the active layer, group, or all layers directly into the global .bmat asset bank"
        bl_options = {"REGISTER"}

        export_scope: EnumProperty(
            name="Scope",
            items=(
                ("ACTIVE", "Active Layer / Group", "Export the active layer (and children if a group)"),
                ("ALL", "All Layers", "Export all layers in this Ucupaint node"),
            ),
            default="ACTIVE",
        )
        package_name: StringProperty(name="Package Name", default="")
        bank_folder: EnumProperty(
            name="Folder",
            description="Target subfolder in the global bank",
            items=get_bank_folder_choice_items,
        )
        new_bank_folder: StringProperty(
            name="New Subfolder",
            description="New subfolder path to create (e.g. Masks or Dirt/EdgeWear)",
            default="",
        )
        author: StringProperty(name="Author", default="")
        tags: StringProperty(name="Tags", description="Comma-separated tags", default="")
        include_preview: BoolProperty(
            name="Include Material Preview",
            description="Bundle a preview thumbnail of the active material",
            default=True,
        )

        @classmethod
        def poll(cls, context):
            node = get_active_ypaint_node()
            return node is not None and len(node.node_tree.yp.layers) > 0

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def invoke(self, context, event):
            node = get_active_ypaint_node()
            if node and not self.package_name:
                yp = node.node_tree.yp
                layer = ListItem.get_active_layer(yp)
                self.package_name = layer.name if (self.export_scope == "ACTIVE" and layer) else node.node_tree.name
            bank_ui = getattr(context.window_manager, "yp_bank", None)
            if bank_ui and bank_ui.folder_filter not in (FOLDER_ALL, FOLDER_ROOT):
                try:
                    self.bank_folder = bank_ui.folder_filter
                except Exception:
                    pass
            return context.window_manager.invoke_props_dialog(self, width=360)

        def draw(self, context):
            col = self.layout.column()
            col.prop(self, "export_scope")
            col.prop(self, "package_name")
            col.prop(self, "bank_folder")
            if self.bank_folder == FOLDER_NEW:
                col.prop(self, "new_bank_folder")
            col.prop(self, "author")
            col.prop(self, "tags")
            col.prop(self, "include_preview")

        def execute(self, context):
            from . import package_io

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

            try:
                rel_folder = _resolve_dialog_folder(self.bank_folder, self.new_bank_folder)
                if self.bank_folder == FOLDER_NEW and not rel_folder:
                    raise ValueError("Enter a subfolder name or pick an existing folder.")
                bank_dir = get_bank_directory(create=True)
                target_dir = os.path.join(bank_dir, *rel_folder.split("/")) if rel_folder else bank_dir
                os.makedirs(target_dir, exist_ok=True)
                default_name = layer_name or node.node_tree.name
                pkg_name = self.package_name.strip() or default_name
                out_path = os.path.join(target_dir, _sanitize_ucup_filename(pkg_name))
                tag_list = [t.strip() for t in self.tags.split(",") if t.strip()]

                preview_bytes = None
                if self.include_preview:
                    mat = get_active_material()
                    if mat:
                        preview_bytes, warn = package_io.render_material_preview_png(mat)
                        if warn:
                            self.report({"WARNING"}, warn)

                saved_path, _manifest = package_io.export_layers_to_package(
                    yp=yp,
                    filepath=out_path,
                    layer_name=layer_name,
                    package_name=pkg_name,
                    author=self.author,
                    tags=tag_list,
                    preview_bytes=preview_bytes,
                )
            except Exception as exc:
                self.report({"ERROR"}, f"Failed to save layer to bank: {exc}")
                return {"CANCELLED"}

            invalidate_bank_cache()
            _safe_sync_bank(context)
            _tag_redraw(context)
            self.report({"INFO"}, f"Saved layer package to bank: {saved_path}")
            return {"FINISHED"}

    class YPackageBankSyncAssetBrowser(bpy.types.Operator):
        bl_idname = "wm.y_sync_package_bank_asset_browser"
        bl_label = "Sync Asset Browser"
        bl_description = "Sync the global .bmat bank into Blender's native Asset Browser library"
        bl_options = {"REGISTER"}

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def execute(self, context):
            try:
                result = sync_bank_to_asset_browser(context=context, ensure_library=True)
            except Exception as exc:
                self.report({"ERROR"}, f"Asset Browser sync failed: {exc}")
                return {"CANCELLED"}
            _tag_redraw(context)
            self.report(
                {"INFO"},
                f"Synced {result['count']} package(s) to Asset Browser library '{ASSET_BROWSER_LIBRARY_NAME}'",
            )
            return {"FINISHED"}

    class YPackageBankOpenAssetBrowser(bpy.types.Operator):
        bl_idname = "wm.y_open_bank_asset_browser"
        bl_label = "Open Asset Browser"
        bl_description = "Sync the global .bmat bank and open Blender's docked Asset Browser pointed at it"
        bl_options = {"REGISTER"}

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def _point_area_to_bank(self, space: Any) -> None:
            if hasattr(space, "browse_mode"):
                space.browse_mode = "ASSETS"
            params = getattr(space, "params", None)
            if params is None:
                return
            for attr in ("asset_library_reference", "asset_library_ref"):
                if hasattr(params, attr):
                    try:
                        setattr(params, attr, ASSET_BROWSER_LIBRARY_NAME)
                        break
                    except Exception:
                        pass

        def execute(self, context):
            try:
                sync_bank_to_asset_browser(context=context, ensure_library=True)
            except Exception as exc:
                self.report({"ERROR"}, f"Asset Browser sync failed: {exc}")
                return {"CANCELLED"}

            screen = context.screen
            if screen is not None:
                for area in screen.areas:
                    if area.type == "FILE_BROWSER":
                        space = area.spaces.active if area.spaces else None
                        if space is not None and getattr(space, "browse_mode", "") == "ASSETS":
                            self._point_area_to_bank(space)
                            refresh_open_asset_browsers(context)
                            return {"FINISHED"}

                target_area = context.area
                if target_area is not None:
                    before_areas = set(screen.areas)
                    try:
                        bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.32)
                        new_areas = [a for a in screen.areas if a not in before_areas]
                        if new_areas:
                            browser_area = min(new_areas, key=lambda a: a.y)
                            browser_area.type = "FILE_BROWSER"
                            browser_area.ui_type = "ASSETS"
                            space = browser_area.spaces.active if browser_area.spaces else None
                            if space is not None:
                                self._point_area_to_bank(space)
                            refresh_open_asset_browsers(context)
                            return {"FINISHED"}
                    except Exception as exc:
                        self.report({"WARNING"}, f"Could not split area automatically: {exc}")

            self.report({"INFO"}, f"Asset Browser library '{ASSET_BROWSER_LIBRARY_NAME}' is ready to open.")
            return {"FINISHED"}

    class YHydrateUcupProxyMaterial(bpy.types.Operator):
        bl_idname = "wm.y_hydrate_ucup_proxy_material"
        bl_label = "Load Full Material (.bmat)"
        bl_description = "Replace this dropped Asset Bank proxy material with the full .bmat material"
        bl_options = {"REGISTER", "UNDO"}

        @classmethod
        def poll(cls, context):
            return resolve_proxy_material_ucup_path(get_active_material()) is not None

        @classmethod
        def description(cls, context, properties):
            return get_operator_description(cls)

        def execute(self, context):
            ucup_path = resolve_proxy_material_ucup_path(get_active_material())
            if not ucup_path:
                self.report({"ERROR"}, "Backing .bmat file for this proxy material could not be found.")
                return {"CANCELLED"}
            return bpy.ops.wm.y_import_material_package(
                filepath=ucup_path,
                assign_to_active_object=True,
                import_mode="ASK",
                skip_bank_prompt=True,
            )

    def draw_package_bank_ui(context: Any, layout: Any) -> None:
        """Draw the brush-selector-style `.bmat` Asset Bank explorer panel."""
        bank_ui = getattr(context.window_manager, "yp_bank", None)
        if bank_ui is None:
            return

        # Kind filter row + bank actions.
        top_row = layout.row(align=True)
        filter_row = top_row.row(align=True)
        filter_row.prop(bank_ui, "kind_filter", expand=True)
        top_row.separator()
        top_row.operator("wm.y_refresh_package_bank", text="", icon="FILE_REFRESH")
        top_row.operator("wm.y_create_package_bank_folder", text="", icon="NEWFOLDER")
        top_row.operator("wm.y_open_package_bank_folder", text="", icon="FILE_FOLDER").use_active_subfolder = True

        # Folder selector + search bar.
        folder_row = layout.row(align=True)
        folder_row.prop(bank_ui, "folder_filter", text="")
        folder_row.prop(bank_ui, "recursive", text="", icon="OUTLINER")

        layout.prop(bank_ui, "search_query", text="", icon="VIEWZOOM")

        # Brush-selector-style preview picker.
        layout.template_icon_view(
            bank_ui,
            "active_asset",
            show_labels=True,
            scale=5.5,
            scale_popup=5.0,
        )

        # Selected asset details & import/delete actions.
        entry = get_selected_bank_entry(context)
        if entry:
            box = layout.box()
            col = box.column(align=True)
            header = col.row(align=True)
            header.label(text=entry["name"], icon=_fallback_icon_for_kind(entry["kind"]))
            header.operator("wm.y_delete_package_bank_asset", text="", icon="TRASH")

            meta_parts = [entry["kind"].replace("_", " ").title()]
            meta_parts.append(entry["folder"] if entry["folder"] else "Root")
            if entry.get("has_baked_maps"):
                meta_parts.append("Baked Maps")
            col.label(text=" | ".join(meta_parts))

            if entry.get("author"):
                col.label(text=f"Author: {entry['author']}")
            if entry.get("tags"):
                col.label(text=f"Tags: {', '.join(entry['tags'])}")

            if entry["kind"] == package_format.PACKAGE_KIND_MATERIAL:
                box.prop(bank_ui, "assign_to_active_object")
            box.operator("wm.y_import_package_bank_asset", text="Import Selected", icon="IMPORT")
        else:
            bank_dir = get_bank_directory(create=False)
            if not os.path.isdir(bank_dir):
                layout.label(text="Bank folder is empty or not created yet.", icon="INFO")
            else:
                layout.label(text="No matching .bmat packages.", icon="INFO")

        # Quick save buttons.
        layout.separator()
        save_row = layout.row(align=True)
        save_row.operator("wm.y_save_material_to_bank", text="Save Material", icon="EXPORT")
        save_row.operator("wm.y_save_layer_to_bank", text="Save Layer", icon="EXPORT")

        # Native Blender Asset Browser bridge.
        ab_row = layout.row(align=True)
        ab_row.operator("wm.y_open_bank_asset_browser", text="Open Asset Browser", icon="ASSET_MANAGER")
        ab_row.operator("wm.y_sync_package_bank_asset_browser", text="Sync", icon="FILE_REFRESH")

    classes = (
        YPaintBankUI,
        YPackageBankRefresh,
        YPackageBankOpenFolder,
        YPackageBankCreateFolder,
        YPackageBankDeleteAsset,
        YPackageBankImportSelected,
        YPackageBankSaveMaterial,
        YPackageBankSaveLayer,
        YPackageBankSyncAssetBrowser,
        YPackageBankOpenAssetBrowser,
        YHydrateUcupProxyMaterial,
    )

    def register():
        for cls in classes:
            bpy.utils.register_class(cls)
        bpy.types.WindowManager.yp_bank = bpy.props.PointerProperty(type=YPaintBankUI)

    def unregister():
        clear_bank_previews()
        if hasattr(bpy.types.WindowManager, "yp_bank"):
            del bpy.types.WindowManager.yp_bank
        for cls in reversed(classes):
            bpy.utils.unregister_class(cls)
