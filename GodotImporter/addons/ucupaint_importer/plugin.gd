@tool
extends EditorPlugin

const MENU_ITEM_NAME := "Import Ucupaint Material (.bmat)..."

var _file_dialog: FileDialog
var _message_dialog: AcceptDialog


func _enter_tree() -> void:
	add_tool_menu_item(MENU_ITEM_NAME, _on_import_menu_pressed)


func _exit_tree() -> void:
	remove_tool_menu_item(MENU_ITEM_NAME)
	if _file_dialog != null:
		_file_dialog.queue_free()
		_file_dialog = null
	if _message_dialog != null:
		_message_dialog.queue_free()
		_message_dialog = null


func _on_import_menu_pressed() -> void:
	if _file_dialog == null:
		_file_dialog = FileDialog.new()
		_file_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
		_file_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_file_dialog.title = "Import Ucupaint Material (.bmat)"
		_file_dialog.filters = PackedStringArray(["*.bmat ; Ucupaint Material Package"])
		_file_dialog.file_selected.connect(_on_ucup_file_selected)
		EditorInterface.get_base_control().add_child(_file_dialog)
	_file_dialog.popup_centered_ratio(0.6)


func _get_destination_dir() -> String:
	var current_dir := EditorInterface.get_current_directory()
	if not current_dir.is_empty() and current_dir.begins_with("res://"):
		return current_dir
	return "res://materials"


func _show_message(title: String, body: String) -> void:
	if _message_dialog == null:
		_message_dialog = AcceptDialog.new()
		EditorInterface.get_base_control().add_child(_message_dialog)
	_message_dialog.title = title
	_message_dialog.dialog_text = body
	_message_dialog.popup_centered()


func _on_ucup_file_selected(ucup_path: String) -> void:
	var dest_dir := _get_destination_dir()
	var result := await UcupaintImporter.import_ucup_material(ucup_path, dest_dir, get_tree())

	if not bool(result.get("ok", false)):
		var err_msg := str(result.get("error", "Unknown error"))
		push_error("UcupaintImporter: " + err_msg)
		_show_message("Ucupaint Import Failed", err_msg)
		return

	var mat_path := str(result.get("material_path", ""))
	var tex_list: Array = result.get("textures", [])
	var warnings: Array = result.get("warnings", [])

	var summary := "Imported material:\n%s\n\nTextures (%d):\n" % [mat_path, tex_list.size()]
	for tp in tex_list:
		summary += " - %s\n" % str(tp)
	if not warnings.is_empty():
		summary += "\nWarnings:\n"
		for w in warnings:
			push_warning("UcupaintImporter: " + str(w))
			summary += " - %s\n" % str(w)

	print("UcupaintImporter: Successfully imported %s (%d texture(s))" % [mat_path, tex_list.size()])
	_show_message("Ucupaint Import Complete", summary)
