@tool
class_name UcupaintImporter
extends RefCounted

const SUPPORTED_MAJOR_VERSION := 1
const MANIFEST_FILENAME := "manifest.json"
const DEFAULT_ENTRY_FILENAME := "data.json"
const ALLOWED_BAKED_PREFIX := "baked/"


static func validate_archive_member_path(member_path: String) -> String:
	if member_path.is_empty():
		return ""
	if member_path.find("\u0000") != -1:
		return ""

	var normalized := member_path.replace("\\", "/")
	if normalized.is_empty() or normalized.begins_with("/"):
		return ""

	var first_slash := normalized.find("/")
	var first_segment := normalized if first_slash == -1 else normalized.substr(0, first_slash)
	if first_segment.find(":") != -1:
		return ""

	var raw_parts := normalized.split("/", false)
	var clean_parts: PackedStringArray = PackedStringArray()
	for part in raw_parts:
		if part == ".":
			continue
		if part == "..":
			return ""
		clean_parts.append(part)

	if clean_parts.is_empty():
		return ""

	var result := "/".join(clean_parts)
	if result.begins_with("/") or result.begins_with(".."):
		return ""
	return result


static func sanitize_name(raw_name: String, fallback: String = "UcupaintMaterial") -> String:
	var rx := RegEx.new()
	rx.compile("[^A-Za-z0-9_]+")
	var cleaned := rx.sub(raw_name.strip_edges(), "_", true)
	while cleaned.begins_with("_"):
		cleaned = cleaned.substr(1)
	while cleaned.ends_with("_"):
		cleaned = cleaned.substr(0, cleaned.length() - 1)
	if cleaned.is_empty():
		cleaned = fallback
	var first_char := cleaned.substr(0, 1)
	if first_char >= "0" and first_char <= "9":
		cleaned = "_" + cleaned
	return cleaned


static func parse_major_version(version_str: String) -> int:
	if version_str.is_empty():
		return -1
	var parts := version_str.strip_edges().split(".")
	if parts.is_empty() or not parts[0].is_valid_int():
		return -1
	return parts[0].to_int()


static func _slot_to_texture_channel(slot_key: String) -> BaseMaterial3D.TextureChannel:
	match slot_key:
		"r":
			return BaseMaterial3D.TEXTURE_CHANNEL_RED
		"g":
			return BaseMaterial3D.TEXTURE_CHANNEL_GREEN
		"b":
			return BaseMaterial3D.TEXTURE_CHANNEL_BLUE
		"a":
			return BaseMaterial3D.TEXTURE_CHANNEL_ALPHA
		_:
			return BaseMaterial3D.TEXTURE_CHANNEL_RED


static func _is_full_rgb(ch_slots: Dictionary) -> Dictionary:
	var r_slot: Dictionary = ch_slots.get("r", {})
	var g_slot: Dictionary = ch_slots.get("g", {})
	var b_slot: Dictionary = ch_slots.get("b", {})
	var r_ch := str(r_slot.get("channel", ""))
	var is_full := (
		not r_ch.is_empty()
		and r_ch == str(g_slot.get("channel", ""))
		and r_ch == str(b_slot.get("channel", ""))
		and int(r_slot.get("subchannel", 0)) == 0
		and int(g_slot.get("subchannel", 1)) == 1
		and int(b_slot.get("subchannel", 2)) == 2
	)
	return {"is_full": is_full, "role": str(r_slot.get("role", "OTHER")) if is_full else ""}


static func _load_image_from_bytes(bytes: PackedByteArray, ext: String) -> Image:
	var img := Image.new()
	var err := ERR_FILE_UNRECOGNIZED
	var lower_ext := ext.to_lower()
	if lower_ext == "png":
		err = img.load_png_from_buffer(bytes)
	elif lower_ext == "exr":
		err = img.load_exr_from_buffer(bytes)
	elif lower_ext == "jpg" or lower_ext == "jpeg":
		err = img.load_jpg_from_buffer(bytes)
	elif lower_ext == "webp":
		err = img.load_webp_from_buffer(bytes)
	elif lower_ext == "tga":
		err = img.load_tga_from_buffer(bytes)
	else:
		err = img.load_png_from_buffer(bytes)

	if err != OK:
		return null
	return img


static func _save_image_to_file(img: Image, abs_path: String, ext: String) -> Error:
	var lower_ext := ext.to_lower()
	if lower_ext == "exr":
		return img.save_exr(abs_path)
	return img.save_png(abs_path)


static func _write_raw_bytes(abs_path: String, bytes: PackedByteArray) -> Error:
	var file := FileAccess.open(abs_path, FileAccess.WRITE)
	if file == null:
		return FileAccess.get_open_error()
	file.store_buffer(bytes)
	file.close()
	return OK


static func _apply_pixel_transforms(
	img: Image,
	flip_green_normal: bool,
	invert_r: bool,
	invert_g: bool,
	invert_b: bool,
	invert_a: bool
) -> void:
	if img.is_compressed():
		img.decompress()
	img.convert(Image.FORMAT_RGBA8)
	var w := img.get_width()
	var h := img.get_height()
	for y in range(h):
		for x in range(w):
			var c := img.get_pixel(x, y)
			if invert_r:
				c.r = 1.0 - c.r
			if flip_green_normal or invert_g:
				c.g = 1.0 - c.g
			if invert_b:
				c.b = 1.0 - c.b
			if invert_a:
				c.a = 1.0 - c.a
			img.set_pixel(x, y, c)


static func _composite_alpha_into_image(
	color_img: Image,
	alpha_img: Image,
	alpha_slot_key: String,
	alpha_invert: bool
) -> void:
	if color_img.is_compressed():
		color_img.decompress()
	if alpha_img.is_compressed():
		alpha_img.decompress()
	color_img.convert(Image.FORMAT_RGBA8)
	alpha_img.convert(Image.FORMAT_RGBA8)

	var w := color_img.get_width()
	var h := color_img.get_height()
	if alpha_img.get_width() != w or alpha_img.get_height() != h:
		alpha_img.resize(w, h, Image.INTERPOLATE_BILINEAR)

	for y in range(h):
		for x in range(w):
			var col := color_img.get_pixel(x, y)
			var ap := alpha_img.get_pixel(x, y)
			var a_val := ap.a
			match alpha_slot_key:
				"r":
					a_val = ap.r
				"g":
					a_val = ap.g
				"b":
					a_val = ap.b
				_:
					a_val = ap.a
			if alpha_invert:
				a_val = 1.0 - a_val
			col.a = clampf(a_val, 0.0, 1.0)
			color_img.set_pixel(x, y, col)


static func _determine_transparency_mode(mat_settings: Dictionary, has_alpha: bool) -> BaseMaterial3D.Transparency:
	if not has_alpha:
		return BaseMaterial3D.TRANSPARENCY_DISABLED

	var blend_method := str(mat_settings.get("blend_method", "")).to_upper()
	var surface_method := str(mat_settings.get("surface_render_method", "")).to_upper()

	if blend_method == "CLIP":
		return BaseMaterial3D.TRANSPARENCY_ALPHA_SCISSOR
	if blend_method == "BLEND" or surface_method == "BLENDED":
		return BaseMaterial3D.TRANSPARENCY_ALPHA
	if blend_method == "HASHED" or surface_method == "DITHERED":
		return BaseMaterial3D.TRANSPARENCY_ALPHA_HASH
	return BaseMaterial3D.TRANSPARENCY_ALPHA_SCISSOR


static func import_ucup_material(
	ucup_path: String,
	dest_parent_res: String,
	scene_tree: SceneTree
) -> Dictionary:
	var warnings: Array[String] = []
	var zip := ZIPReader.new()
	var open_err := zip.open(ucup_path)
	if open_err != OK:
		return {"ok": false, "error": "Failed to open .bmat archive (error %d): %s" % [open_err, ucup_path]}

	# Index and validate all archive member paths (Zip Slip protection).
	var member_map: Dictionary = {}
	for raw_member in zip.get_files():
		if raw_member.ends_with("/"):
			continue
		var safe_member := validate_archive_member_path(raw_member)
		if safe_member.is_empty():
			zip.close()
			return {"ok": false, "error": "Unsafe archive member path rejected: %s" % raw_member}
		member_map[safe_member] = raw_member

	if not member_map.has(MANIFEST_FILENAME):
		zip.close()
		return {"ok": false, "error": "Package is missing manifest.json."}

	var manifest_parsed: Variant = JSON.parse_string(zip.read_file(member_map[MANIFEST_FILENAME]).get_string_from_utf8())
	if not (manifest_parsed is Dictionary):
		zip.close()
		return {"ok": false, "error": "manifest.json is not a valid JSON object."}
	var manifest: Dictionary = manifest_parsed

	var major := parse_major_version(str(manifest.get("format_version", "")))
	if major != SUPPORTED_MAJOR_VERSION:
		zip.close()
		return {
			"ok": false,
			"error": "Unsupported format_version '%s' (supported major: %d)." % [
				str(manifest.get("format_version", "")),
				SUPPORTED_MAJOR_VERSION
			]
		}

	var kind := str(manifest.get("kind", ""))
	if kind != "material":
		zip.close()
		return {"ok": false, "error": "Expected a 'material' .bmat package, got kind '%s'." % kind}

	var entry_path := validate_archive_member_path(str(manifest.get("entry", DEFAULT_ENTRY_FILENAME)))
	if entry_path.is_empty() or not member_map.has(entry_path):
		zip.close()
		return {"ok": false, "error": "Package is missing entry JSON: %s" % entry_path}

	var data_parsed: Variant = JSON.parse_string(zip.read_file(member_map[entry_path]).get_string_from_utf8())
	if not (data_parsed is Dictionary):
		zip.close()
		return {"ok": false, "error": "Entry JSON is not a valid JSON object."}
	var data: Dictionary = data_parsed

	var baked_maps_raw: Variant = data.get("baked_maps", [])
	if not (baked_maps_raw is Array) or baked_maps_raw.is_empty():
		zip.close()
		return {
			"ok": false,
			"error": "This .bmat material does not contain baked maps. Bake the Ucupaint node in Blender and export with 'Include Baked Maps' enabled."
		}
	var baked_maps: Array = baked_maps_raw

	var mat_payload: Dictionary = data.get("material", {}) if data.get("material") is Dictionary else {}
	var mat_raw_name := str(mat_payload.get("name", manifest.get("name", "UcupaintMaterial")))
	var mat_name := sanitize_name(mat_raw_name, "UcupaintMaterial")
	var mat_settings: Dictionary = mat_payload.get("settings", {}) if mat_payload.get("settings") is Dictionary else {}
	var shader_data: Dictionary = mat_payload.get("shader", {}) if mat_payload.get("shader") is Dictionary else {}
	var shader_inputs: Dictionary = shader_data.get("inputs", {}) if shader_data.get("inputs") is Dictionary else {}

	var base_res := dest_parent_res.trim_suffix("/")
	if not base_res.begins_with("res://"):
		base_res = "res://materials"
	var mat_dir_res := "%s/%s" % [base_res, mat_name]
	var tex_dir_res := "%s/textures" % mat_dir_res
	var mkdir_err := DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(tex_dir_res))
	if mkdir_err != OK and mkdir_err != ERR_ALREADY_EXISTS:
		zip.close()
		return {"ok": false, "error": "Failed to create output directory: %s (error %d)" % [tex_dir_res, mkdir_err]}

	# Locate BASE_COLOR and ALPHA entries first so separate alpha maps can be composited.
	var base_color_id := ""
	var alpha_info: Dictionary = {}
	for bmap_var in baked_maps:
		if not (bmap_var is Dictionary):
			continue
		var bmap: Dictionary = bmap_var
		var bid := str(bmap.get("id", ""))
		var slots: Dictionary = bmap.get("channels", {}) if bmap.get("channels") is Dictionary else {}
		var full_info := _is_full_rgb(slots)
		if full_info["is_full"] and full_info["role"] == "BASE_COLOR" and base_color_id.is_empty():
			base_color_id = bid
		for slot_key in ["r", "g", "b", "a"]:
			var slot: Dictionary = slots.get(slot_key, {}) if slots.get(slot_key) is Dictionary else {}
			if str(slot.get("role", "")) == "ALPHA" and alpha_info.is_empty():
				alpha_info = {
					"id": bid,
					"slot": slot_key,
					"invert": bool(slot.get("invert", false)),
					"bmap": bmap,
				}

	var has_alpha := not alpha_info.is_empty()
	var separate_alpha := has_alpha and not base_color_id.is_empty() and str(alpha_info.get("id", "")) != base_color_id

	# Extract and optionally transform baked textures.
	var tex_res_by_id: Dictionary = {}
	var tex_meta_by_id: Dictionary = {}
	var written_res_paths: Array[String] = []

	for bmap_var in baked_maps:
		if not (bmap_var is Dictionary):
			continue
		var bmap: Dictionary = bmap_var
		var files: Array = bmap.get("files", []) if bmap.get("files") is Array else []
		if files.is_empty():
			continue

		var safe_file := validate_archive_member_path(str(files[0]))
		if safe_file.is_empty() or not safe_file.begins_with(ALLOWED_BAKED_PREFIX) or not member_map.has(safe_file):
			warnings.append("Skipped missing or invalid baked texture: %s" % str(files[0]))
			continue

		var bid := str(bmap.get("id", safe_file.get_file().get_basename()))
		var raw_map_name := str(bmap.get("name", bid))
		var safe_map_name := sanitize_name(raw_map_name, "Map")
		var ext := safe_file.get_extension().to_lower()
		if ext.is_empty():
			ext = "png"

		var out_filename := "%s.%s" % [safe_map_name, ext]
		var out_res_path := "%s/%s" % [tex_dir_res, out_filename]
		var out_abs_path := ProjectSettings.globalize_path(out_res_path)

		var raw_bytes := zip.read_file(member_map[safe_file])
		var slots: Dictionary = bmap.get("channels", {}) if bmap.get("channels") is Dictionary else {}
		var full_info := _is_full_rgb(slots)
		var is_normal := full_info["is_full"] and full_info["role"] == "NORMAL"
		var normal_conv := str(bmap.get("normal_convention", "OPENGL")).to_upper()
		var flip_green_normal := is_normal and normal_conv == "DIRECTX"

		var inv_r := (not is_normal) and bool((slots.get("r", {}) as Dictionary).get("invert", false))
		var inv_g := (not is_normal) and bool((slots.get("g", {}) as Dictionary).get("invert", false))
		var inv_b := (not is_normal) and bool((slots.get("b", {}) as Dictionary).get("invert", false))
		var inv_a := bool((slots.get("a", {}) as Dictionary).get("invert", false))
		var needs_composite := separate_alpha and bid == base_color_id
		var needs_transform := flip_green_normal or inv_r or inv_g or inv_b or inv_a or needs_composite

		var write_err := OK
		if not needs_transform:
			write_err = _write_raw_bytes(out_abs_path, raw_bytes)
		else:
			var img := _load_image_from_bytes(raw_bytes, ext)
			if img == null:
				warnings.append("Failed to decode %s for transform; saving raw bytes instead." % out_filename)
				write_err = _write_raw_bytes(out_abs_path, raw_bytes)
			else:
				if flip_green_normal or inv_r or inv_g or inv_b or inv_a:
					_apply_pixel_transforms(img, flip_green_normal, inv_r, inv_g, inv_b, inv_a)
				if needs_composite:
					var alpha_bmap: Dictionary = alpha_info["bmap"]
					var alpha_files: Array = alpha_bmap.get("files", [])
					if not alpha_files.is_empty():
						var safe_alpha := validate_archive_member_path(str(alpha_files[0]))
						if not safe_alpha.is_empty() and member_map.has(safe_alpha):
							var alpha_img := _load_image_from_bytes(zip.read_file(member_map[safe_alpha]), safe_alpha.get_extension())
							if alpha_img != null:
								_composite_alpha_into_image(
									img,
									alpha_img,
									str(alpha_info["slot"]),
									bool(alpha_info["invert"])
								)
				write_err = _save_image_to_file(img, out_abs_path, ext)

		if write_err != OK:
			warnings.append("Failed to write texture %s (error %d)." % [out_res_path, write_err])
			continue

		tex_res_by_id[bid] = out_res_path
		tex_meta_by_id[bid] = bmap
		written_res_paths.append(out_res_path)

	zip.close()

	# Refresh Godot's EditorFileSystem so newly extracted images are imported as Texture2D resources.
	var fs := EditorInterface.get_resource_filesystem()
	if fs != null:
		fs.scan()
		if scene_tree != null:
			while fs.is_scanning():
				await scene_tree.process_frame

	var loaded_textures: Dictionary = {}
	var need_reimport := PackedStringArray()
	for bid in tex_res_by_id.keys():
		var rpath: String = tex_res_by_id[bid]
		var res := ResourceLoader.load(rpath, "Texture2D")
		if res == null:
			need_reimport.append(rpath)

	if not need_reimport.is_empty() and fs != null:
		fs.reimport_files(need_reimport)
		if scene_tree != null:
			await scene_tree.process_frame

	for bid in tex_res_by_id.keys():
		var rpath: String = tex_res_by_id[bid]
		var tex := ResourceLoader.load(rpath, "Texture2D") as Texture2D
		if tex == null:
			var fallback_img := Image.load_from_file(ProjectSettings.globalize_path(rpath))
			if fallback_img != null:
				tex = ImageTexture.create_from_image(fallback_img)
				warnings.append("Loaded %s via fallback ImageTexture." % rpath)
		if tex != null:
			loaded_textures[bid] = tex

	# Build and wire StandardMaterial3D.
	var mat := StandardMaterial3D.new()
	mat.resource_name = mat_name
	var wired_roles: Dictionary = {}

	for bid in loaded_textures.keys():
		var tex: Texture2D = loaded_textures[bid]
		var bmap: Dictionary = tex_meta_by_id[bid]
		var slots: Dictionary = bmap.get("channels", {}) if bmap.get("channels") is Dictionary else {}
		var full_info := _is_full_rgb(slots)

		if full_info["is_full"]:
			var frole: String = full_info["role"]
			if not wired_roles.has(frole):
				match frole:
					"BASE_COLOR":
						mat.albedo_color = Color.WHITE
						mat.albedo_texture = tex
						wired_roles[frole] = true
					"NORMAL":
						mat.normal_enabled = true
						mat.normal_texture = tex
						wired_roles[frole] = true
					"EMISSIVE":
						mat.emission_enabled = true
						mat.emission_texture = tex
						mat.emission_energy_multiplier = 1.0
						wired_roles[frole] = true
					"AO":
						mat.ao_enabled = true
						mat.ao_texture = tex
						mat.ao_texture_channel = BaseMaterial3D.TEXTURE_CHANNEL_RED
						wired_roles[frole] = true
					"HEIGHT":
						mat.heightmap_enabled = true
						mat.heightmap_texture = tex
						if bmap.get("max_height") != null:
							mat.heightmap_scale = float(bmap["max_height"])
						wired_roles[frole] = true
		else:
			for slot_key in ["r", "g", "b", "a"]:
				var slot: Dictionary = slots.get(slot_key, {}) if slots.get(slot_key) is Dictionary else {}
				var role := str(slot.get("role", "NONE"))
				if role == "NONE" or role == "OTHER" or wired_roles.has(role):
					continue
				var ch_enum := _slot_to_texture_channel(slot_key)
				match role:
					"METALLIC":
						mat.metallic = 1.0
						mat.metallic_texture = tex
						mat.metallic_texture_channel = ch_enum
						wired_roles[role] = true
					"ROUGHNESS":
						mat.roughness = 1.0
						mat.roughness_texture = tex
						mat.roughness_texture_channel = ch_enum
						wired_roles[role] = true
					"AO":
						mat.ao_enabled = true
						mat.ao_texture = tex
						mat.ao_texture_channel = ch_enum
						wired_roles[role] = true
					"HEIGHT":
						mat.heightmap_enabled = true
						mat.heightmap_texture = tex
						if bmap.get("max_height") != null:
							mat.heightmap_scale = float(bmap["max_height"])
						wired_roles[role] = true

	# Scalar defaults for unwired PBR properties.
	if not wired_roles.has("METALLIC") and shader_inputs.has("Metallic"):
		mat.metallic = float(shader_inputs["Metallic"])
	if not wired_roles.has("ROUGHNESS") and shader_inputs.has("Roughness"):
		mat.roughness = float(shader_inputs["Roughness"])
	if shader_inputs.has("Specular IOR Level"):
		mat.metallic_specular = float(shader_inputs["Specular IOR Level"])
	elif shader_inputs.has("Specular"):
		mat.metallic_specular = float(shader_inputs["Specular"])

	# Transparency & culling.
	mat.transparency = _determine_transparency_mode(mat_settings, has_alpha)
	if mat.transparency == BaseMaterial3D.TRANSPARENCY_ALPHA_SCISSOR and mat_settings.has("alpha_threshold"):
		mat.alpha_scissor_threshold = float(mat_settings["alpha_threshold"])

	var backface_cull := bool(mat_settings.get("use_backface_culling", false))
	mat.cull_mode = BaseMaterial3D.CULL_BACK if backface_cull else BaseMaterial3D.CULL_DISABLED

	# Save StandardMaterial3D resource.
	var mat_res_path := "%s/%s.tres" % [mat_dir_res, mat_name]
	var save_err := ResourceSaver.save(mat, mat_res_path)
	if save_err != OK:
		return {"ok": false, "error": "Failed to save material %s (error %d)." % [mat_res_path, save_err]}

	if fs != null:
		fs.scan()

	var saved_mat := ResourceLoader.load(mat_res_path, "StandardMaterial3D")
	if saved_mat != null:
		EditorInterface.edit_resource(saved_mat)

	return {
		"ok": true,
		"material_path": mat_res_path,
		"textures": written_res_paths,
		"warnings": warnings,
	}
