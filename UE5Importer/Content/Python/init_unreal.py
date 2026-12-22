"""Startup hook executed automatically by Unreal Engine's PythonScriptPlugin."""

import unreal


def _register_menus():
    menus = unreal.ToolMenus.get()
    if not menus:
        return

    # 1. Level Editor main menu: Tools -> Import Ucupaint Material (.ucup)...
    tools_menu = menus.extend_menu("LevelEditor.MainMenu.Tools")
    if tools_menu is not None:
        tools_entry = unreal.ToolMenuEntry(
            name="UcupaintImporter.ToolsImport",
            type=unreal.MultiBlockType.MENU_ENTRY,
        )
        tools_entry.set_label("Import Ucupaint Material (.ucup)...")
        tools_entry.set_tool_tip(
            "Import a Ucupaint .ucup material package, its baked PBR textures, and build a UE5 Material."
        )
        tools_entry.set_string_command(
            type=unreal.ToolMenuStringCommandType.PYTHON,
            custom_type="",
            string="import ucup_importer; ucup_importer.import_ucup_material_dialog()",
        )
        tools_menu.add_menu_entry("Tools", tools_entry)

    # 2. Content Browser folder context menu: Import Ucupaint Material (.ucup)...
    folder_menu = menus.extend_menu("ContentBrowser.FolderContextMenu")
    if folder_menu is not None:
        folder_entry = unreal.ToolMenuEntry(
            name="UcupaintImporter.FolderImport",
            type=unreal.MultiBlockType.MENU_ENTRY,
        )
        folder_entry.set_label("Import Ucupaint Material (.ucup)...")
        folder_entry.set_tool_tip(
            "Import a Ucupaint .ucup material package into the selected Content Browser folder."
        )
        folder_entry.set_string_command(
            type=unreal.ToolMenuStringCommandType.PYTHON,
            custom_type="",
            string="import ucup_importer; ucup_importer.import_ucup_material_dialog_from_selection()",
        )
        folder_menu.add_menu_entry("PathViewFolderOptions", folder_entry)

    menus.refresh_all_widgets()


_register_menus()
