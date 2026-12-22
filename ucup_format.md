# `.ucup` Package Format Specification (v1.0.0)

The `.ucup` format is Ucupaint's portable ZIP-based archive format for exporting, sharing, and importing **layer groups**, **full editable materials**, and **baked PBR material maps** across Blender scenes and external game engines (Unreal Engine 5, Godot 4).

This document reflects the implementation in [package_format.py](package_format.py), [package_io.py](package_io.py), [UE5Importer/](UE5Importer/), and [GodotImporter/](GodotImporter/).

---

## 1. Overview & Container Format

- **File extension**: `.ucup`
- **Container**: Standard ZIP archive compressed with `ZIP_DEFLATED`.
- **Text encoding**: All JSON files are UTF-8 encoded (`ensure_ascii=False`).
- **Pure-Python reader/writer**: [package_format.py](package_format.py) has zero `bpy` dependencies, so external tools and engine plugins can inspect, validate, and extract `.ucup` archives without Blender.

### Canonical Archive Layout

```text
example.ucup (ZIP)
├── manifest.json                 # Required: package metadata, kind, version, entry path
├── data.json                     # Required (or path set by manifest.entry): main payload
├── preview.png                   # Optional: thumbnail rendered from the material
├── assets/                       # Optional: layer/mask/override image textures & UDIM tiles
│   ├── tex_001_albedo.png
│   └── tex_002_mask.1001.exr
├── baked/                        # Optional: flattened bake-target PBR textures (UE5/Godot/Blender)
│   ├── baked_001_Steel_Color.png
│   ├── baked_002_Steel_ORM.png
│   └── baked_003_Steel_Normal.png
└── generators/                   # Reserved for future custom generator assets
```

### Path Safety (Zip Slip Protection)

Every archive member path (`manifest.entry`, `manifest.preview`, `assets[*].files[*]`, `baked_maps[*].files[*]`, and ZIP entries during extraction) is validated by `validate_archive_member_path(...)`:

- Must be a non-empty relative path string with no null bytes (`\x00`).
- Backslashes (`\`) are normalized to POSIX forward slashes (`/`).
- Absolute paths (leading `/`), Windows drive prefixes (e.g. `C:foo`, `C:/foo`), and parent traversal segments (`..`) are rejected.
- Extraction (`read_package_zip(..., extract_assets_dir=...)`) only extracts files under `ALLOWED_ASSET_PREFIXES`:
  - `assets/`
  - `generators/`
  - `baked/`
- Resolved extraction paths are double-checked with `os.path.commonpath` to guarantee they remain inside the target directory.

### Versioning & Compatibility

- `format_version` uses semantic versioning: `MAJOR.MINOR.PATCH` (currently `"1.0.0"`).
- Readers accept any package where `MAJOR == 1` (`SUPPORTED_MAJOR_VERSION = 1`).
- Incompatible major versions (e.g. `"0.9.0"`, `"2.0.0"`) are rejected with `ValueError`.
- `migrate_package_data(manifest, data)` is provided as a JSON-to-JSON migration hook for future minor/patch schema evolution.

---

## 2. Package Kinds & Support Matrix

| `manifest.kind` | Blender Export | Blender Import | UE5 Importer | Godot 4 Importer | Status |
|---|---|---|---|---|---|
| `"layer_group"` | Yes (`wm.y_export_layer_package`) | Yes (`wm.y_import_layer_package`) | No | No | Fully supported |
| `"material"` | Yes (`wm.y_export_material_package`) | Yes (`wm.y_import_material_package`) — `LAYERS`, `BAKED`, `BOTH`, or `ASK` | Yes (requires `baked_maps`) | Yes (requires `baked_maps`) | Fully supported |
| `"generator"` | No | No | No | No | Reserved in schema |

### Cross-Kind Interoperability
- `import_layers_from_package` accepts both `"layer_group"` and `"material"` packages (extracting and importing the layer tree into an existing Ucupaint node).
- `import_material_from_package` strictly requires `kind == "material"`.
- Both `UE5Importer` and `GodotImporter` strictly require `kind == "material"` **and** a non-empty `baked_maps` array.

---

## 3. `manifest.json` Schema

Required at the root of every `.ucup` archive.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `format_version` | `string` | **Yes** | — | Semantic version (`"1.0.0"`). Must have major version `1`. |
| `kind` | `string` | **Yes** | — | Package kind: `"layer_group"`, `"material"`, or `"generator"`. |
| `name` | `string` | **Yes** | — | Non-empty display name (`build_manifest` falls back to `"Untitled"` if blank). |
| `author` | `string` | No | `""` | Optional author name. |
| `license` | `string` | No | `""` | Optional license identifier (e.g. `"CC0-1.0"`, `"CC-BY-4.0"`). |
| `tags` | `string[]` | No | `[]` | Optional list of descriptive tags. |
| `ucupaint_version` | `string` | No | `""` | Version of Ucupaint that created the package. |
| `blender_version` | `string` | No | `""` | Version of Blender that created the package. |
| `entry` | `string` | No | `"data.json"` | Validated relative archive path to the main payload JSON. |
| `dependencies` | `object` | No | `{"generators": []}` | Reserved dependency descriptor object. |
| `preview` | `string` | No | omitted | Validated relative archive path to the thumbnail (typically `"preview.png"`). |
| `has_baked_maps` | `boolean` | No | omitted | Fast hint indicating whether `data.json` includes non-empty `baked_maps`. Readers fall back to checking `data.baked_maps` if omitted. |

---

## 4. `data.json` Top-Level Schema

Validated by `validate_layer_group_data` (for `layer_group`) and `validate_material_data` (for `material`).

| Key | Type | Required | Used By | Description |
|---|---|---|---|---|
| `channels` | `object[]` | **Yes** | `layer_group`, `material` | Ordered list of root channel descriptors. |
| `assets` | `object` | **Yes** | `layer_group`, `material` | Dictionary mapping `asset_id` → image asset metadata for layers, masks, and channel overrides. |
| `layers` | `object[]` | **Yes** | `layer_group`, `material` | Nested layer tree (root entries may contain `children`). Empty list `[]` is allowed for `material` templates, but rejected when importing as layers (`layer_group`). |
| `material` | `object` | No | `material` | Material settings, Ucupaint node settings, shader graph & wiring, and bake target definitions. |
| `baked_maps` | `object[]` | No | `material` | Flattened bake-target PBR textures under `baked/` with standardized channel roles. |

---

## 5. `channels` Array

Each item in `data.channels` describes a root Ucupaint channel.

### Core Fields (Always Exported)

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `string` | **Yes** | Channel name (e.g. `"Color"`, `"Roughness"`, `"Normal"`). |
| `type` | `string` | **Yes** | Socket/data type: `"RGB"`, `"VALUE"`, or `"VECTOR"`. |
| `special_type` | `string` | No | `"NONE"`, `"ALPHA"`, `"NORMAL"`, `"HEIGHT"`, or `"VDISP"`. |
| `colorspace` | `string` | No | Ucupaint channel colorspace enum (e.g. `"SRGB"`, `"LINEAR"`). |
| `use_clamp` | `boolean` | No | Clamp channel output to `0..1`. |
| `enable_smooth_bump` | `boolean` | No | Legacy smooth bump toggle. |

### Extended Fields (Exported for `material` Packages)

| Field | Type | Description |
|---|---|---|
| `bake_target_name` | `string` | Name of the `bake_targets` entry assigned to this channel. |
| `modifiers` | `object[]` | Root channel modifier stack (`YPaintModifier` format; see [Section 7.6](#76-modifiers--node-state)). |
| `input_default_value` | `float \| float[]` | Default value of the channel's input socket on the Ucupaint group node. |
| `midlevel_default_value` | `float` | Default value of the `<channel> Midlevel` input socket (when present, `HEIGHT` channels). |
| `scale_default_value` | `float` | Default value of the `<channel> Scale` input socket (when present, `HEIGHT` channels). |
| `alpha_pair_name` | `string` | Paired color channel name for `ALPHA` channels. |
| `alpha_combine_to_baked_color` | `boolean` | Combine baked alpha into the color channel's alpha output. |
| `alpha_blend_mode` | `string` | Legacy Eevee alpha blend mode (`"CLIP"`, `"HASHED"`, `"BLEND"`). |
| `alpha_shadow_mode` | `string` | Legacy Eevee shadow mode (`"NONE"`, `"OPAQUE"`, `"HASHED"`, `"CLIP"`). |
| `backface_mode` | `string` | `"BOTH"`, `"FRONT_ONLY"`, or `"BACK_ONLY"`. |
| `use_height_as_bump` | `boolean` | Output height as bump normal rather than displacement. |
| `use_height_normalize` | `boolean` | Normalize height output to `0..1`. |
| `enable_parallax` | `boolean` | Parallax occlusion mapping toggle. |
| `parallax_num_of_layers` | `string` | Enum string (`"4"`, `"8"`, `"16"`, `"24"`, `"32"`, `"64"`, `"96"`, `"128"`). |
| `baked_parallax_num_of_layers` | `string` | Enum string (up to `"256"`). |
| `parallax_rim_hack` | `boolean` | Parallax rim hack toggle. |
| `parallax_rim_hack_hardness` | `float` | Parallax rim hack hardness. |
| `parallax_height_tweak` | `float` | Parallax height multiplier (`0.0..1.0`). |
| `parallax_ref_plane` | `float` | Parallax reference plane (`0.0..1.0`). |
| `enable_height_tweak` | `boolean` | Enable height multiplier tweak. |
| `height_tweak` | `float` | Height tweak factor. |
| `enable_smooth_normal_tweak` | `boolean` | Enable smooth normal tweak. |
| `smooth_normal_tweak` | `float` | Smooth normal tweak factor. |
| `disable_unconnected_warning` | `boolean` | Suppress UI warning when channel is unconnected. |
| `disable_global_baked` | `boolean` | Ignore global `use_baked` toggle for this channel. |
| `enable_bake_to_vcol` | `boolean` | Enable baking this channel to vertex color / color attribute. |
| `use_baked_vcol` | `boolean` | Use baked vertex color / color attribute. |
| `bake_to_vcol_alpha` | `boolean` | Bake only to the attribute alpha channel. |
| `bake_to_vcol_name` | `string` | Target vertex color / color attribute name. |

### Channel Matching Rules (`layer_group` / cross-channel import)

When importing layers into an existing Ucupaint node, `match_channels(...)` matches exported channels to target channels in strict priority order:

1. **Exact name match** (case-sensitive).
2. **Case-insensitive name match** (preferring matching `type` if multiple candidates exist).
3. **Unique `special_type` match** for `NORMAL`, `HEIGHT`, `ALPHA`, or `VDISP` (only when exactly 1 unmatched exported channel and 1 unused target channel share that `special_type`).

Unmatched channels are either skipped with a warning or created automatically when `create_missing_channels=True`.

---

## 6. `assets` Object

A dictionary mapping a generated `asset_id` (format: `tex_NNN_<sanitized_stem>`) to an image asset descriptor. Identical `(image.name, segment_name)` pairs are deduplicated during export.

| Field | Type | Required | Description |
|---|---|---|---|
| `kind` | `string` | No | Currently `"image"`. |
| `name` | `string` | No | Original image or atlas segment name. |
| `role` | `string` | No | `"texture"` (regular painted/loaded image) or `"baked"` (has a `bake_recipe`). |
| `files` | `string[]` | No | Validated archive paths under `assets/` (1 file for standard images, multiple `<id>.<UDIM>.<ext>` files for UDIMs). May be empty `[]` if `role == "baked"` and `include_baked_textures=False`. |
| `is_udim` | `boolean` | No | `true` for tiled UDIM images/atlases. |
| `colorspace` | `string` | No | Portable colorspace: `"sRGB"` or `"Non-Color"`. |
| `alpha_mode` | `string` | No | Blender image alpha mode (e.g. `"STRAIGHT"`, `"PREMUL"`). |
| `is_float` | `boolean` | No | `true` if floating-point buffer (stored as `.exr`; otherwise `.png`). |
| `size` | `[int, int]` | No | `[width, height]` in pixels. |
| `entity_type` | `string` | No | Origin entity: `"LAYER"`, `"MASK"`, or `"OVERRIDE"`. |
| `bake_recipe` | `object` | No | Present when `image.y_bake_info.is_baked` is true (and not a root channel bake). Stores bake metadata scalars for smart re-baking. |

> **Atlas extraction**: Ucupaint image atlases (`image.yia`) and UDIM atlases (`image.yua`) are automatically extracted into standalone image/tile files on export so packages stay clean and portable.

### Supported `bake_recipe` Fields

`bake_type`, `baked_entity_type`, `samples`, `margin`, `margin_type`, `hdr`, `interpolation`, `ssaa`, `aa_level`, `fxaa`, `denoise`, `use_udim`, `use_dithering`, `dither_intensity`, `force_bake_all_polygons`, `bake_disabled_layers`, `flip_normals`, `only_local`, `subsurf_influence`, `blur`, `blur_type`, `blur_factor`, `blur_size`, `use_baked_disp`, `bake_device`, `use_cage`, `cage_object_name`, `cage_extrusion`, `max_ray_distance`, `use_transparent_for_missing_rays`, `use_float_for_normal`, `use_float_for_displacement`, `normalize`, `hide_source_objects`, `multires_base`, `ao_distance`, `bevel_samples`, `bevel_radius`, `wireframe_size`, `wireframe_triangulated`, `curvature_distance`, `curvature_method`, `edge_detect_method`, `use_image_atlas`, `selected_face_mode`, `image_resolution`, `use_custom_resolution`.

---

## 7. `layers` Tree

Layers are stored as a **nested tree** (top-to-bottom stack order, mirroring Ucupaint's flat `yp.layers` order). When exporting a subgroup, orphaned parents become roots. On import, the tree is flattened in pre-order traversal (`flatten_layer_tree`) and parent indices are reconstructed.

### 7.1 Layer Object

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | `string` | **Yes** | Layer display name. |
| `type` | `string` | **Yes** | Layer type (see [Section 7.3](#73-polymorphic-source-block)). |
| `enable` | `boolean` | No | Layer visibility/enabled state (default `true`). |
| `intensity_value` | `float` | No | Layer master opacity/intensity. |
| `color_shortcut` | `boolean` | No | Ucupaint UI color shortcut flag. |
| `divide_rgb_by_alpha` | `boolean` | No | Straight-alpha edge bleed workaround toggle. |
| `mapping` | `object` | No | Coordinate mapping block (see [Section 7.2](#72-mapping-block)). |
| `source` | `object` | No | Polymorphic layer source descriptor (see [Section 7.3](#73-polymorphic-source-block)). |
| `modifiers` | `object[]` | No | Layer-level `YPaintModifier` stack (in UI stack order, index 0 first). |
| `channels` | `object` | No | Dictionary keyed by **root channel name** → layer channel object (see [Section 7.4](#74-layer-channel-object)). |
| `masks` | `object[]` | No | Ordered list of layer masks (see [Section 7.5](#75-masks-array)). |
| `children` | `object[]` | No | Child layer objects (present on `GROUP` layers). |

### 7.2 Mapping Block

Shared by layers and masks.

| Field | Type | Description |
|---|---|---|
| `texcoord_type` | `string` | e.g. `"UV"`, `"Object"`, `"Generated"`, `"Decal"`. |
| `uv_name` | `string` | UV map name (when importing onto a mesh with `modify_active_object=True`, falls back to active UV if missing). |
| `projection_blend` | `float` | Box projection blend factor (`0.0..1.0`). |
| `translation` | `[float, float, float]` | Mapping translation offset. |
| `rotation` | `[float, float, float]` | Mapping rotation (radians). |
| `scale` | `[float, float, float]` | Mapping scale. |
| `enable_uniform_scale` | `boolean` | Uniform scale toggle. |
| `uniform_scale_value` | `float` | Uniform scale value. |
| `enable_blur_vector` | `boolean` | Vector blur toggle. |
| `blur_vector_factor` | `float` | Vector blur factor. |
| `decal` | `object` | Optional (present when `texcoord_type == "Decal"`): `{ "decal_projection_type": string, "decal_scale": [float, float, float] }`. |

### 7.3 Polymorphic `source` Block

Used by layers, masks, and channel overrides.

| `source.type` | Supported On | Fields |
|---|---|---|
| `"IMAGE"` | Layer, Mask, Override | `asset_id` (key into `data.assets`), `interpolation`, `extension`, `projection` |
| `"COLOR"` | Layer | `color` (`[r, g, b, a]`) |
| `"VCOL"` | Layer, Mask, Override | `attribute_name`, optional `data_type` (e.g. `"BYTE_COLOR"`), optional `domain` (e.g. `"CORNER"`) |
| `"HEMI"` | Layer, Mask, Override | `hemi_space`, `hemi_vector` (`[x, y, z]`), `hemi_camera_ray_mask`, `hemi_use_prev_normal` |
| `"EDGE_DETECT"` | Layer, Mask, Override | `edge_detect_radius`, `edge_detect_method`, `hemi_use_prev_normal` |
| `"AO"` | Layer, Mask, Override | `ao_distance`, `hemi_use_prev_normal` |
| `"OBJECT_INDEX"` | Mask | `object_index` (`int`) |
| `"COLOR_ID"` | Mask | `color_id` (`[r, g, b]`) |
| `"BACKFACE"` | Mask | *(none)* |
| `"MODIFIER"` | Mask | `modifier_type` (`"INVERT"`, `"RAMP"`, `"CURVE"`), optional `color_ramp` or `curve_mapping` |
| Procedural (`"BRICK"`, `"CHECKER"`, `"GRADIENT"`, `"MAGIC"`, `"MUSGRAVE"`, `"NOISE"`, `"VORONOI"`, `"WAVE"`, `"GABOR"`) | Layer, Mask, Override | `node` (generic shader node state; see [Section 7.6](#76-modifiers--node-state)); `VORONOI` also includes `voronoi_feature` |
| `"GROUP"`, `"BACKGROUND"`, `"PREV_LAYERS"` | Layer | *(no extra source fields)* |
| `"GENERATOR"` *(reserved)* | Layer, Mask, Override | `generator_id`, `generator_version`, `inputs`. **Not yet executable**: imports gracefully fall back to a disabled Solid Color layer (magenta) or disabled Noise mask with a warning. |

### 7.4 Layer Channel Object

Stored under `layer.channels["<RootChannelName>"]`.

| Field | Type | Description |
|---|---|---|
| `enable` | `boolean` | Whether this layer writes to this channel. |
| `socket_input_name` | `string` | Primary source output socket name (e.g. `"Color"`). |
| `socket_input_1_name` | `string` | Secondary source output socket name. |
| `swizzle_input_mode` | `string` | Input channel swizzle mode. |
| `gamma_space` | `boolean` | Gamma space blending toggle. |
| `use_clamp` | `boolean` | Clamp toggle. |
| `blend_type` | `string` | Standard blend mode (e.g. `"MIX"`, `"MULTIPLY"`). |
| `height_blend_type` | `string` | Height channel blend mode. |
| `normal_blend_type` | `string` | Normal channel blend mode. |
| `normal_space` | `string` | Normal map space (e.g. `"TANGENT"`). |
| `normal_convention` | `string` | Normal map convention (`"OPENGL"` / `"DIRECTX"`). |
| `normal_map_base` | `string` | Normal map base mode. |
| `intensity_value` | `float` | Per-channel opacity/intensity. |
| `unpair_alpha` | `boolean` | Unpair alpha from color channel. |
| `write_height` | `boolean` | Write height flag. |
| `use_height_as_normal` | `boolean` | Use height input as normal. |
| `normal_write_height` | `boolean` | Normal channel writes height. |
| `bump_distance`, `bump_midlevel`, `bump_smooth_multiplier` | `float` | Bump/height settings. |
| `normal_bump_distance`, `normal_strength` | `float` | Normal settings. |
| `vdisp_strength` | `float` | Vector displacement strength. |
| `vdisp_enable_flip_yz`, `invert_backface_normal` | `boolean` | Vector displacement / backface normal flags. |
| `override` | `boolean` | Whether channel uses an override value/source. |
| `override_type` | `string` | `"DEFAULT"` or any override source type. |
| `override_color` | `[float, float, float, float]` | Override color (for RGB/Vector channels). |
| `override_value` | `float` | Override value (for Value channels). |
| `override_source` | `object` | Present when `override == true` and `override_type != "DEFAULT"`. Uses polymorphic `source` schema. |
| `voronoi_feature` | `string` | Voronoi feature when override is `VORONOI`. |
| `modifiers` | `object[]` | Channel `YPaintModifier` stack. |
| `modifiers_1` | `object[]` | Normal map modifier stack (`NormalMapModifier`). |
| `transitions` | `object` | Optional; contains any enabled/visible transition blocks: `bump`, `ramp`, `ao`. |

#### `transitions` Sub-Objects
- **`bump`**: `enable`, `show`, `value`, `second_edge_value`, `distance`, `chain`, `flip`, `curved_offset`, `crease`, `crease_factor`, `crease_power`, `fac`, `second_fac`, `falloff`, `falloff_type`, `falloff_emulated_curve_fac`, optional `falloff_curve` (`CurveMapping`).
- **`ramp`**: `enable`, `show`, `intensity_value`, `blend_type`, `intensity_unlink`, optional `color_ramp` (`ColorRamp`).
- **`ao`**: `enable`, `show`, `power`, `intensity`, `color` (`[r,g,b,a]`), `inside_intensity`, `blend_type`, `intensity_unlink`.

### 7.5 `masks` Array

| Field | Type | Description |
|---|---|---|
| `name` | `string` | Mask name. |
| `enable` | `boolean` | Enabled state. |
| `blend_type` | `string` | Mask blend mode (e.g. `"MULTIPLY"`). |
| `intensity_value` | `float` | Mask intensity/opacity. |
| `socket_input_name` | `string` | Source output socket name. |
| `swizzle_input_mode` | `string` | Input swizzle mode. |
| `mapping` | `object` | Same schema as [Section 7.2](#72-mapping-block). |
| `source` | `object` | Same schema as [Section 7.3](#73-polymorphic-source-block). |
| `modifiers` | `object[]` | Mask modifier stack (`INVERT`, `RAMP` with `color_ramp`, `CURVE` with `curve_mapping`). |
| `channels` | `object` | Map of root channel name → `{"enable": bool}`. |

### 7.6 Modifiers & Node State

#### `YPaintModifier` Types (Layers, Layer Channels, Root Channels)
Order matches Ucupaint's UI stack (top = index 0). On import, modifiers are inserted in reverse because `modifier_common.add_new_modifier` prepends at index 0.

All modifiers include: `name`, `type`, `enable`, `shortcut`.

| `type` | Additional Fields |
|---|---|
| `"INVERT"` | `invert_r_enable`, `invert_g_enable`, `invert_b_enable`, `invert_a_enable` |
| `"RGB_TO_INTENSITY"` | `rgb2i_col` (`[r, g, b, a]`) |
| `"OVERRIDE_COLOR"` | `oc_col` (`[r, g, b, a]`), `oc_val` (`float`) |
| `"COLOR_RAMP"` | `affect_color`, `affect_alpha`, `color_ramp` (`ColorRamp`) |
| `"RGB_CURVE"` | `curve_mapping` (`CurveMapping`) |
| `"HUE_SATURATION"` | `huesat_hue_val`, `huesat_saturation_val`, `huesat_value_val` |
| `"BRIGHT_CONTRAST"` | `brightness_value`, `contrast_value` |
| `"MULTIPLIER"` | `use_clamp`, `multiplier_r_val`, `multiplier_g_val`, `multiplier_b_val`, `multiplier_a_val` |
| `"MATH"` | `math_meth`, `use_clamp`, `affect_alpha`, `math_r_val`, `math_g_val`, `math_b_val`, `math_a_val` |

#### `NormalMapModifier` Types (`modifiers_1`)
All include: `name`, `type`, `enable`.
- `"INVERT"`: `invert_r_enable`, `invert_g_enable`, `invert_b_enable`, `invert_a_enable`
- `"MATH"`: `math_meth`, `use_clamp`, `affect_alpha`, `math_r_val`, `math_g_val`, `math_b_val`, `math_a_val`

#### `ColorRamp` Object
`color_mode`, `interpolation`, `hue_interpolation`, `elements` (sorted array of `{"position": float, "color": [r, g, b, a]}`).

#### `CurveMapping` Object
`use_clip`, `clip_min_x`, `clip_min_y`, `clip_max_x`, `clip_max_y`, `extend`, optional `tone`, `curves` (array of `{"points": [{"location": [x, y], "handle_type": string}]}`).

#### Generic Procedural Node Object
`bl_idname` (`string`), `properties` (`object` of non-excluded scalar/enum/string RNA props), `inputs` (`object` mapping unlinked socket name → default value).

---

## 8. `material` Object (`kind: "material"`)

Optional in raw validation, always written by `export_material_to_package`.

| Key | Type | Description |
|---|---|---|
| `name` | `string` | Original Blender material name. |
| `tree_name` | `string` | Original Ucupaint node group name. |
| `settings` | `object` | Material-level settings (below). |
| `yp` | `object` | Ucupaint node-level settings (below). |
| `shader` | `object` | Standard Ucupaint shader node and wiring (below). |
| `bake_targets` | `object[]` | Array of bake target definitions (below). |
| `bake_target_global_settings` | `object` | Global bake target settings (below). |

### 8.1 `material.settings`
Copied safely if present on the running Blender version:
`blend_method` (Blender < 4.2), `shadow_method` (Blender < 4.2), `surface_render_method` (Blender 4.2+), `use_transparent_shadow`, `use_backface_culling`, `displacement_method`, `alpha_threshold`, `pass_index`, `diffuse_color`, `metallic`, `roughness`.

### 8.2 `material.yp`
`use_linear_blending`, `enable_backface_always_up`, `enable_tangent_sign_hacks`, `enable_baked_outside`, `enable_expandable_subitems`, `enable_inline_subitems`.

### 8.3 `material.shader`

| Field | Type | Description |
|---|---|---|
| `type` | `string` | Node type (`"BSDF_PRINCIPLED"`, `"BSDF_DIFFUSE"`, `"EMISSION"`, or other shader `node.type`). |
| `bl_idname` | `string` | Blender node `bl_idname` (e.g. `"ShaderNodeBsdfPrincipled"`). |
| `properties` | `object` | Non-excluded shader node RNA properties. |
| `inputs` | `object` | Unlinked shader input socket default values keyed by socket name. |
| `connections` | `object[]` | List of channel-to-shader wiring descriptors (each requires string `channel` and `target`). |

#### `connections[*]` Targets

| `target` | Additional Fields | Behavior on Import |
|---|---|---|
| `"SHADER_INPUT"` | `socket` (`string`), optional `via: "AO_MULTIPLY"`, `ao_channel` (`string`), `ao_factor` (`float`) | Links channel output directly to `main_bsdf.inputs[socket]` (or through an `AO Multiply` node when `via == "AO_MULTIPLY"`). |
| `"ALPHA"` | *(none)* | Runs `channel_common.do_alpha_setup(...)` (links `Alpha` on Principled BSDF or inserts `MixShader` + `Transparent BSDF` on Diffuse/Emission). |
| `"DISPLACEMENT"` | optional `space`, `midlevel`, `scale` | Runs `channel_common.do_displacement_node_setup(..., is_vector_disp=False)`. |
| `"VECTOR_DISPLACEMENT"` | optional `space`, `midlevel`, `scale` | Runs `channel_common.do_displacement_node_setup(..., is_vector_disp=True)`. |
| `"MATERIAL_OUTPUT"` | `socket` (`string`) | Links directly to `OUTPUT_MATERIAL.inputs[socket]`. |

#### Cross-Version Principled BSDF Socket Aliases
When applying `shader.inputs` or wiring `SHADER_INPUT`, `resolve_shader_socket_name(...)` automatically translates between Blender 3.x and 4.x/5.x names:

- `Emission Color` ↔ `Emission`
- `Specular IOR Level` ↔ `Specular`
- `Subsurface Weight` ↔ `Subsurface`
- `Coat Weight` ↔ `Clearcoat`
- `Coat Roughness` ↔ `Clearcoat Roughness`
- `Coat IOR` ↔ `Clearcoat IOR`
- `Coat Normal` ↔ `Clearcoat Normal`
- `Sheen Weight` ↔ `Sheen`
- `Sheen Tint` ↔ `Sheen Tint`
- `Transmission Weight` ↔ `Transmission`

### 8.4 `material.bake_targets` & `bake_target_global_settings`

Each entry in `bake_targets` requires a non-empty string `name` and stores:
- `name`, `data_type` (`"IMAGE"` | `"VCOL"`), `height_normalize`, `normal_includes_height`, `bake_settings` (`"GLOBAL"` | `"CUSTOM"`), `uv_map`
- Shared settings: `width`, `height`, `image_resolution`, `use_custom_resolution`, `samples`, `margin`, `margin_type`, `vcol_data_type`, `vcol_domain`, `hdr`, `interpolation`, `ssaa`, `aa_level`, `fxaa`, `denoise`, `use_udim`, `use_dithering`, `dither_intensity`, `force_bake_all_polygons`, `bake_disabled_layers`
- `slots`: `{ "r": ..., "g": ..., "b": ..., "a": ... }`, each containing:
  `channel_name`, `subchannel_index` (`"0"`=R, `"1"`=G, `"2"`=B, `"3"`=RGB-to-BW), `default_value`, `normal_type` (`"COMBINED"`, `"DISPLACEMENT"`, `"OVERLAY_ONLY"`, `"VECTOR_DISPLACEMENT"`), `invert_value`.

`bake_target_global_settings` stores the same shared settings plus `uv_map`, `bake_device`, `necessary_only`, `use_float_for_normal`, `use_float_for_displacement`, and `use_float_for_vector_displacement`.

---

## 9. `baked_maps` Array (`kind: "material"`)

Optional array containing flattened bake-target image files stored under `baked/`. Used by:
- **Blender** (`import_mode`: `"BAKED"` for a lightweight standalone material, `"BOTH"` to load layers + restore baked targets with `yp.use_baked = True`, `"LAYERS"` to ignore baked maps, or `"ASK"` to prompt interactively).
- **UE5Importer** (creates `Texture2D` + `M_<Name>` / `MI_<Name>`).
- **GodotImporter** (creates `Texture2D` + `StandardMaterial3D` `.tres`).

### Entry Schema

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | `string` | **Yes** | Unique ID (`baked_NNN_<sanitized_stem>`). |
| `name` | `string` | **Yes** | Bake target display name. |
| `files` | `string[]` | **Yes** | Validated archive paths under `baked/` (1 file or UDIM tile list). |
| `channels` | `object` | **Yes** | Map with keys subset of `{"r", "g", "b", "a"}`, each an object describing what is packed into that channel. |
| `bake_target_name` | `string` | No | Matching `material.bake_targets[*].name` (used by Blender `BOTH` mode to restore `bt.baked_node`). |
| `is_udim` | `boolean` | No | `true` for tiled UDIM textures. |
| `colorspace` | `string` | No | `"sRGB"` or `"Non-Color"`. |
| `alpha_mode` | `string` | No | `"STRAIGHT"` / `"PREMUL"`. |
| `is_float` | `boolean` | No | `true` if stored as `.exr`. |
| `size` | `[int, int]` | No | `[width, height]`. |
| `interpolation` | `string` | No | Shader image node interpolation (e.g. `"Linear"`, `"Cubic"`). |
| `uv_map` | `string` | No | UV map used during baking. |
| `height_normalize` | `boolean` | No | Whether height output is normalized to `0..1` (midlevel `0.5` vs `0.0`). |
| `normal_includes_height` | `boolean` | No | Whether baked normal includes bump from height. |
| `normal_convention` | `string \| null` | No | `"OPENGL"` (`+Y`), `"DIRECTX"` (`-Y`, inferred when normal `g.invert == true`), or `null` for non-normal maps. |
| `max_height` | `float \| null` | No | Value from `bt.max_value_node` for height displacement scaling. |

### `baked_maps[*].channels[r|g|b|a]` Slot Schema

| Field | Type | Description |
|---|---|---|
| `channel` | `string` | Source root channel name (empty string if unused). |
| `role` | `string` | Standardized PBR role (see table below). |
| `subchannel` | `int` | Source subchannel index (`0`=R, `1`=G, `2`=B, `3`=RGB-to-BW). |
| `invert` | `boolean` | Whether this packed channel is inverted (`1 - x`). |
| `default` | `float` | Default fill value when unused. |

### Standardized `PBR_CHANNEL_ROLES`

`"BASE_COLOR"`, `"METALLIC"`, `"ROUGHNESS"`, `"AO"`, `"NORMAL"`, `"EMISSIVE"`, `"ALPHA"`, `"HEIGHT"`, `"VDISP"`, `"SPECULAR"`, `"COAT"`, `"OTHER"`, `"NONE"`.

`infer_pbr_channel_role(ch_name, special_type, shader_socket)` resolves in order:
1. `special_type` (`NORMAL`, `ALPHA`, `HEIGHT`, `VDISP`).
2. Lowercased `shader_socket` name (e.g. `"base color"` → `BASE_COLOR`, `"emission color"` → `EMISSIVE`).
3. Lowercased `ch_name` (e.g. `"albedo"` → `BASE_COLOR`, `"ambient occlusion"` / `"ao"` → `AO`).
4. `"NONE"` if empty, otherwise `"OTHER"`.

### Engine Handling Summary

| Feature | Blender (`BAKED` mode) | UE5 Importer | Godot 4 Importer |
|---|---|---|---|
| **Normal convention** | Flips G if `DIRECTX` (Blender expects OpenGL `+Y`) | Sets `flip_green_channel = true` if `OPENGL` (UE5 expects DirectX `-Y`) | Flips G in pixels if `DIRECTX` (Godot expects OpenGL `+Y`) |
| **Color / Emissive** | Loaded with `sRGB` | `srgb = true`, `TC_DEFAULT` | Loaded directly to `albedo_texture` / `emission_texture` |
| **ORM / Packed Masks** | `SeparateColor` → R/G/B sockets | `srgb = false`, `TC_MASKS`, R/G/B pins | `TEXTURE_CHANNEL_RED` / `GREEN` / `BLUE` / `ALPHA` |
| **Alpha** | `Alpha` socket or `MixShader`+`Transparent` | `MP_OPACITY_MASK` (`BLEND_MASKED`) or `MP_OPACITY` (`BLEND_TRANSLUCENT`) | Composites separate Alpha into `albedo_texture` alpha + sets `TRANSPARENCY_*` |
| **Two-Sided** | Material `use_backface_culling` | `two_sided = not use_backface_culling` | `CULL_BACK` vs `CULL_DISABLED` |

---

## 10. Minimal Annotated Example

### `manifest.json`
```json
{
  "format_version": "1.0.0",
  "kind": "material",
  "name": "Brushed Steel",
  "author": "Artist",
  "license": "CC0-1.0",
  "tags": ["metal", "steel"],
  "ucupaint_version": "3.0.2",
  "blender_version": "5.3.1",
  "entry": "data.json",
  "dependencies": { "generators": [] },
  "preview": "preview.png",
  "has_baked_maps": true
}
```

### `data.json`
```json
{
  "channels": [
    { "name": "Color", "type": "RGB", "special_type": "NONE", "colorspace": "SRGB", "use_clamp": true, "enable_smooth_bump": false, "bake_target_name": "Brushed Steel Color", "modifiers": [], "input_default_value": [1.0, 1.0, 1.0, 1.0] },
    { "name": "Metallic", "type": "VALUE", "special_type": "NONE", "colorspace": "LINEAR", "use_clamp": true, "enable_smooth_bump": false, "bake_target_name": "Brushed Steel ORM", "modifiers": [], "input_default_value": 0.0 },
    { "name": "Roughness", "type": "VALUE", "special_type": "NONE", "colorspace": "LINEAR", "use_clamp": true, "enable_smooth_bump": false, "bake_target_name": "Brushed Steel ORM", "modifiers": [], "input_default_value": 0.5 },
    { "name": "Normal", "type": "VECTOR", "special_type": "NORMAL", "colorspace": "LINEAR", "use_clamp": true, "enable_smooth_bump": false, "bake_target_name": "Brushed Steel Normal", "modifiers": [], "input_default_value": [999.0, 999.0, 999.0] }
  ],
  "assets": {},
  "layers": [
    {
      "name": "Base Steel",
      "type": "COLOR",
      "enable": true,
      "intensity_value": 1.0,
      "mapping": { "texcoord_type": "UV", "uv_name": "UVMap", "translation": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0] },
      "source": { "type": "COLOR", "color": [0.65, 0.67, 0.7, 1.0] },
      "modifiers": [],
      "channels": {
        "Color": { "enable": true, "blend_type": "MIX", "intensity_value": 1.0 },
        "Metallic": { "enable": true, "blend_type": "MIX", "intensity_value": 1.0, "override": true, "override_type": "DEFAULT", "override_value": 1.0 }
      },
      "masks": []
    }
  ],
  "material": {
    "name": "Brushed Steel",
    "tree_name": "Ucupaint Brushed Steel",
    "settings": { "surface_render_method": "DITHERED", "use_backface_culling": false },
    "yp": { "use_linear_blending": true, "enable_backface_always_up": true },
    "shader": {
      "type": "BSDF_PRINCIPLED",
      "bl_idname": "ShaderNodeBsdfPrincipled",
      "properties": {},
      "inputs": { "IOR": 1.5, "Specular IOR Level": 0.5 },
      "connections": [
        { "channel": "Color", "target": "SHADER_INPUT", "socket": "Base Color" },
        { "channel": "Metallic", "target": "SHADER_INPUT", "socket": "Metallic" },
        { "channel": "Roughness", "target": "SHADER_INPUT", "socket": "Roughness" },
        { "channel": "Normal", "target": "SHADER_INPUT", "socket": "Normal" }
      ]
    },
    "bake_targets": [
      {
        "name": "Brushed Steel ORM",
        "data_type": "IMAGE",
        "slots": {
          "r": { "channel_name": "", "subchannel_index": "0", "default_value": 1.0, "normal_type": "COMBINED", "invert_value": false },
          "g": { "channel_name": "Roughness", "subchannel_index": "0", "default_value": 0.5, "normal_type": "COMBINED", "invert_value": false },
          "b": { "channel_name": "Metallic", "subchannel_index": "0", "default_value": 0.0, "normal_type": "COMBINED", "invert_value": false },
          "a": { "channel_name": "", "subchannel_index": "0", "default_value": 1.0, "normal_type": "COMBINED", "invert_value": false }
        }
      }
    ],
    "bake_target_global_settings": { "uv_map": "UVMap", "bake_device": "CPU" }
  },
  "baked_maps": [
    {
      "id": "baked_001_Brushed_Steel_Color",
      "name": "Brushed Steel Color",
      "bake_target_name": "Brushed Steel Color",
      "files": ["baked/baked_001_Brushed_Steel_Color.png"],
      "is_udim": false,
      "colorspace": "sRGB",
      "alpha_mode": "STRAIGHT",
      "is_float": false,
      "size": [1024, 1024],
      "interpolation": "Linear",
      "uv_map": "UVMap",
      "height_normalize": true,
      "normal_includes_height": true,
      "normal_convention": null,
      "max_height": null,
      "channels": {
        "r": { "channel": "Color", "role": "BASE_COLOR", "subchannel": 0, "invert": false, "default": 0.0 },
        "g": { "channel": "Color", "role": "BASE_COLOR", "subchannel": 1, "invert": false, "default": 0.0 },
        "b": { "channel": "Color", "role": "BASE_COLOR", "subchannel": 2, "invert": false, "default": 0.0 },
        "a": { "channel": "", "role": "NONE", "subchannel": 0, "invert": false, "default": 1.0 }
      }
    }
  ]
}
```
