# Ucupaint Importer for Godot 4

A native GDScript Godot 4.2+ Editor plugin that reads a `.bmat` material package exported from Ucupaint, extracts and imports its baked PBR textures, and saves a wired `StandardMaterial3D` (`.tres`) resource in one click.

## Prerequisites
- Godot **4.2+** (uses `ZIPReader`, `EditorInterface` singleton, and `StandardMaterial3D`)

## Installation
1. Copy `addons/ucupaint_importer` from [GodotImporter](.) into your Godot project's `addons/` folder:
   ```text
   YourGodotProject/
   ├── project.godot
   └── addons/
       └── ucupaint_importer/
           ├── plugin.cfg
           ├── plugin.gd
           └── ucup_importer.gd
   ```
2. Open your project in Godot.
3. Go to **Project → Project Settings → Plugins** and enable **Ucupaint Importer**.

## Exporting from Blender (Ucupaint)
1. Bake your Ucupaint node so its bake targets have generated textures.
2. Run **Export Material (.bmat)...** from the Ucupaint or Material menu.
3. Make sure **Include Baked Maps** is checked.

## Importing in Godot
- **Editor Menu**: Go to **Project → Tools → Import Ucupaint Material (.bmat)...** and select your `.bmat` file.
  - Files are imported into `<Current FileSystem Folder>/<MaterialName>/` (or `res://materials/<MaterialName>/` if no `res://` folder is active).
- **GDScript API**:
  ```gdscript
  var result = await UcupaintImporter.import_ucup_material(
      "C:/path/to/Material.bmat",
      "res://materials",
      get_tree()
  )
  ```

## What It Configures Automatically
- **Base Color & Alpha**: Maps `BASE_COLOR` to `albedo_texture` and automatically composites a separate `ALPHA` map into the albedo PNG alpha channel when needed.
- **ORM / Packed Masks**: Maps `METALLIC`, `ROUGHNESS`, and `AO` with exact `TEXTURE_CHANNEL_*` bindings (`RED`, `GREEN`, `BLUE`, `ALPHA`).
- **Normal Maps**: Enables `normal_enabled` and automatically flips the green channel when exported as `DIRECTX` (Godot expects OpenGL `+Y` normals).
- **Emission & Height**: Configures `emission_texture` and `heightmap_texture` (with `heightmap_scale` from `max_height` when available).
- **Transparency & Culling**: Sets `TRANSPARENCY_ALPHA_SCISSOR`, `TRANSPARENCY_ALPHA_HASH`, or `TRANSPARENCY_ALPHA` and `cull_mode` based on Blender material settings.
- **Scalar Defaults**: Applies unwired `Metallic`, `Roughness`, and `Specular` defaults from the exported Principled BSDF.
