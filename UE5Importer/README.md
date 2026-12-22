# Ucupaint Importer for Unreal Engine 5

A lightweight, pure-Python Unreal Engine 5 Editor plugin that reads a `.ucup` material package exported from Ucupaint, imports its bundled baked PBR textures with proper compression / sRGB / normal-map settings, and builds a wired UE5 Material in one click.

No C++ compiler or Visual Studio build is required.

## Prerequisites
- Unreal Engine 5.x
- Built-in plugins enabled (auto-enabled via `UcupaintImporter.uplugin`):
  - **Python Editor Script Plugin** (`PythonScriptPlugin`)
  - **Editor Scripting Utilities** (`EditorScriptingUtilities`)

## Installation
1. Copy the `UE5Importer` folder into your UE5 project's `Plugins/` directory (you can rename it to `UcupaintImporter` if you prefer):
   ```text
   YourUE5Project/Plugins/UE5Importer/UcupaintImporter.uplugin
   ```
2. Restart the Unreal Editor (or enable **Ucupaint Importer** under **Edit → Plugins**).

## Exporting from Blender (Ucupaint)
1. Bake your Ucupaint node so its bake targets have generated textures (`baked_node`).
2. Run **Export Material (.ucup)...** from the Ucupaint or Material menu.
3. Make sure **Include Baked Maps** is checked.

## Importing in Unreal Engine 5
- **Main Menu**: `Tools → Import Ucupaint Material (.ucup)...`
- **Content Browser**: Right-click any folder → `Import Ucupaint Material (.ucup)...`
- **Python Console / Scripting**:
  ```python
  import ucup_importer

  # Standalone Material (M_<Name>) + Textures (T_<Name>_<Map>)
  ucup_importer.import_ucup_material(
      r"C:\path\to\Material.ucup",
      dest_folder="/Game/Materials",
  )

  # Optional: create a Material Instance Constant from a master material
  ucup_importer.import_ucup_material(
      r"C:\path\to\Material.ucup",
      dest_folder="/Game/Materials",
      master_material_path="/Game/Materials/M_Ucupaint_Master",
  )
  ```

## What It Configures Automatically
- **Base Color / Emissive**: `sRGB = True`, `TC_DEFAULT`
- **ORM / Packed Masks (AO, Roughness, Metallic, etc.)**: `sRGB = False`, `TC_MASKS`
- **Normal Maps**: `sRGB = False`, `TC_NORMALMAP`, automatically sets `flip_green_channel = True` when exported as `OPENGL` (and `False` for `DIRECTX`)
- **Blend Mode**: `BLEND_OPAQUE`, `BLEND_MASKED`, or `BLEND_TRANSLUCENT` based on Blender material settings and alpha presence
- **Two-Sided**: derived from `use_backface_culling`
- **Scalar Defaults**: creates constant nodes for unwired Metallic, Roughness, and Specular values
