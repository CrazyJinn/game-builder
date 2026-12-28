extends SceneTree
## 对位检查：立绘视频（清单条目带 "from_anchor"）与旧动作条目，在左 / 中 / 右三个槽位上显示时，
## 该立绘的静态图那一块是否落在和原静态立绘完全相同的位置。
##
## 每个键 × 每个槽位 × 每组动作：
##   1) 临时摘掉它的动作条目、走一遍 apply_slots，量出静态立绘的显示矩形；
##   2) 把动作条目放回去、触发一句 say：
##      立绘视频（from_anchor）——
##        a. 首次出场：第 0 帧是雪碧图里的帧（锚点），不淡入；
##        b. 推进一帧到画布帧，按条目里的 pad 把「静态图那一块」换算出来，应当与静态立绘的矩形重合（差不到 0.6 像素）；
##        c. 整段的不透明内容（安装报告里的 content_bbox）都在屏幕内；
##        d. 同键再 say：不重播——仍停在当前帧、无残影、不透明（2026-12-03 用户裁定「同键保持、换键才播」）；
##        e. 换键（槽里先站着另一张立绘）：残影是上一张立绘的静态图；
##        f. 播到末尾：停在雪碧图的末帧上（不换成静态立绘），人物停在静态立绘原来的位置上；再过两帧仍停着。
##      旧条目（九宫格 / 只给首帧的视频）——第 1 帧就是静态立绘（或按 shift_left 换算后重合），沿用原来的断言。
##
## 用法（从项目根跑；角色名从安装报告里取，没有报告时在键后面用 : 接角色名）：
##   PROXYLOVE_ANIM_META=<.cache/char-stand-video/install_report.json 的绝对路径> \
##   "D:/godot/Godot_v4.7.1-stable_win64_console.exe" --headless -s <本文件绝对路径> --path 99_game -- <键> [<键:角色名> …]
## 退出码：0 全过 / 1 有失败项 / 2 参数错 / 4 超时。

const SLOTS := ["left", "center", "right"]

var _fail := 0


func _check(cond: bool, label: String) -> void:
	print("%s %s" % ["OK  " if cond else "FAIL", label])
	if not cond:
		_fail += 1


func _slot_map(slot: String, who: String, key: String) -> Dictionary:
	# 全槽快照：只有被测的槽里是这个立绘，其它槽空
	var v := {"who": who, "portrait": key}
	return {"left": v if slot == "left" else null, "center": v if slot == "center" else null, "right": v if slot == "right" else null}


func _rect(tr: TextureRect) -> Array:
	return [tr.position.x, tr.position.y, tr.size.x, tr.size.y]


func _close(a: Array, b: Array, tol: float) -> bool:
	for i in range(4):
		if absf(float(a[i]) - float(b[i])) >= tol:
			return false
	return true


func _fmt(r: Array) -> String:
	return "x=%.2f y=%.2f %.2fx%.2f" % [r[0], r[1], r[2], r[3]]


func _initialize() -> void:
	create_timer(60.0).timeout.connect(func():
		print("align: TIMEOUT（60s 内没跑完）")
		quit(4))
	_run()


func _run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.is_empty():
		push_error("用法: check_align.gd -- <立绘键> [<键:角色名> …]（角色名默认从 PROXYLOVE_ANIM_META 指的安装报告里取）")
		quit(2)
		return
	var meta: Dictionary = {}
	var meta_path: String = OS.get_environment("PROXYLOVE_ANIM_META")
	if meta_path != "" and FileAccess.file_exists(meta_path):
		var parsed = JSON.parse_string(FileAccess.get_file_as_string(meta_path))
		if parsed is Dictionary:
			meta = parsed
	var layer = load("res://scripts/ui/AnimPortraitLayer.gd").new()
	root.add_child(layer)
	await process_frame
	var lw: float = layer.size.x if layer.size.x > 0.0 else 1536.0   # headless 下层还没布局，尺寸是 0；运行时此时按设计基准 1536x1024 摆
	print("INFO 层尺寸 %s（按层宽 %.0f 查），清单顶层 scale=%s，安装报告 %s" % [layer.size, lw, layer._scale_all, meta_path if meta.size() > 0 else "（没有）"])
	var items: Array = []      # [键, 角色名]
	for a in args:
		var parts: PackedStringArray = str(a).split(":")
		var key: String = parts[0]
		var who: String = parts[1] if parts.size() > 1 else str((meta.get(key, {}) as Dictionary).get("who", ""))
		items.append([key, who])
	for item in items:
		var key: String = item[0]
		var who: String = item[1]
		if not layer._act.has(key):
			_check(false, "%s 清单里没有这个键的动作" % key)
			continue
		var grp: Dictionary = layer._act[key]
		var alts: Array = grp["list"]
		var saved_cursor: int = int(grp["cursor"])
		for slot in SLOTS:
			var tr: TextureRect = layer._nodes[slot]
			# 1) 静态立绘的显示矩形（临时摘掉动作条目）
			layer._act.erase(key)
			for s in SLOTS:
				layer._reset_slot(s)
			layer.apply_slots(_slot_map(slot, who, key))
			var s_rect: Array = _rect(tr)
			var s_tex: Texture2D = tr.texture
			# 2) 每一组动作（把动作条目放回去，触发一句 say）
			layer._act[key] = grp
			for i in range(alts.size()):
				grp["cursor"] = (i - 1 + alts.size()) % alts.size()      # say 会把游标推进 1，所以先退到前一组
				for s in SLOTS:
					layer._reset_slot(s)
				layer.apply_slots(_slot_map(slot, who, key))
				layer.on_line_ready("say", {"pos": slot, "who": who, "portrait": key})
				var tag := "%s @%s 第 %d/%d 组" % [key, slot, i + 1, alts.size()]
				if layer.alt_of(slot) != i or not layer._anim.has(slot):
					_check(false, "%s 没有播到这一组（alt_of=%d）" % [tag, layer.alt_of(slot)])
					continue
				var a: Dictionary = layer._anim[slot]
				var fps: float = float(a["fps"])
				var step: float = 1.0 / fps + 0.001
				var n: int = (a["tex"] as Array).size()
				var is_fl: bool = bool(a.get("from_anchor", false))
				if not is_fl and not a.has("pad"):
					# 九宫格时代的旧条目：本来就不按静态图对位（那个方案已放弃），只确认它还能播、还能停
					layer._process(step)
					var guard9: int = 0
					while layer.state_of(slot) == layer.St.ACTION and guard9 < n + 10:
						guard9 += 1
						layer._process(step)
					_check(layer.state_of(slot) == layer.St.HOLD, "%s 九宫格旧条目：仍能播完并停住（不做对位断言）" % tag)
					continue
				if is_fl and who != "":
					# a. 首次出场：第 0 帧是雪碧图里的帧（锚点），不淡入
					_check(layer.state_of(slot) == layer.St.ACTION and layer.frame_of(slot) == 0 and tr.texture is AtlasTexture
						and layer.fade_of(slot) == 0.0 and not layer.ghost_visible(slot),
						"%s 首次出场：ACTION 第 0 帧（锚点，雪碧图帧），不淡入" % tag)
					# 推进一帧（淡入期间动作照常推进）
					layer._process(step)
				elif a.has("pad"):
					# 旧条目：带 pad 的动作第 1 帧直接就是静态立绘
					_check(layer.frame_of(slot) == 0 and not (tr.texture is AtlasTexture)
						and _close(_rect(tr), s_rect, 0.01),
						"%s 第 1 帧直接是静态立绘（贴图 %dx%d，%s；静态立绘 %s）" % [
							tag, tr.texture.get_width(), tr.texture.get_height(), _fmt(_rect(tr)), _fmt(s_rect)])
					layer._process(step)
					if not (tr.texture is AtlasTexture):
						_check(false, "%s 推进一帧后仍是静态贴图，量不到画布帧" % tag)
						continue
				# b. 画布帧 → 换算出「静态图那一块」的屏幕矩形
				var tw: float = float(tr.texture.get_width())
				var th: float = float(tr.texture.get_height())
				var k: float = tr.size.y / th                      # 画布像素 → 屏幕像素
				var m_pos: Vector2
				var m_size: Vector2
				var how: String
				if a.has("pad"):
					var pad: Array = a["pad"]
					m_pos = tr.position + Vector2(float(pad[0]), float(pad[1])) * k
					m_size = Vector2(tw - float(pad[0]) - float(pad[2]), th - float(pad[1]) - float(pad[3])) * k
					how = "pad=%s" % str(pad)
				else:
					var shift: float = float(a.get("shift_left", 0.0))
					m_pos = Vector2(tr.position.x + shift * k, tr.position.y)
					m_size = Vector2(s_rect[2], tr.size.y)
					how = "shift_left=%s（旧记法）" % shift
				_check(layer.frame_of(slot) == 1, "%s 推进一帧后到第 1 帧" % tag)
				_check(absf(m_pos.x - s_rect[0]) < 0.6 and absf(m_pos.y - s_rect[1]) < 0.6
					and absf(m_size.x - s_rect[2]) < 0.6 and absf(m_size.y - s_rect[3]) < 0.6,
					"%s 画布帧里的静态图那一块与静态立绘重合（%s；换算 %s，静态 %s）" % [tag, how, _fmt([m_pos.x, m_pos.y, m_size.x, m_size.y]), _fmt(s_rect)])
				# c. 整段不透明内容在屏幕内
				var info: Dictionary = meta.get(key, {}) as Dictionary
				if info.has("content_bbox"):
					var cb: Array = info["content_bbox"]
					var left: float = tr.position.x + float(cb[0]) * k
					var right: float = tr.position.x + (float(cb[2]) + 1.0) * k
					var top: float = tr.position.y + float(cb[1]) * k
					_check(left >= -0.01 and top >= -0.01 and right <= lw + 0.01,
						"%s 整段内容在屏幕内（左 %.2f、顶 %.2f、右 %.2f；层宽 %.0f）" % [tag, left, top, right, lw])
				else:
					_check(tr.position.x >= -0.01 and tr.position.y >= -0.01 and tr.position.x + tr.size.x <= lw + 0.01,
						"%s 画布左缘 x=%.2f、顶边 y=%.2f、右缘 x=%.2f 都在屏幕内（层宽 %.0f）" % [tag, tr.position.x, tr.position.y, tr.position.x + tr.size.x, lw])
				if a.has("pad"):
					print("INFO %s 头顶余量 %.1f 屏幕像素，画布比静态立绘每边多出 左 %.1f / 上 %.1f / 右 %.1f / 下 %.1f，共 %d 帧 @ %.0f 帧/秒" % [
						tag, float(a["pad"][1]) * k, float(a["pad"][0]) * k, float(a["pad"][1]) * k, float(a["pad"][2]) * k, float(a["pad"][3]) * k, n, fps])
				if not is_fl:
					continue
				# d. 同键再 say：不重播（立绘视频同键不重演——槽里正在播的就是这张立绘；状态、帧号、贴图都与调用前相同）
				var fade: float = float(a.get("fade", 0.15))     # e 项换键淡入要用
				var f_d: int = layer.frame_of(slot)
				layer.on_line_ready("say", {"pos": slot, "who": who, "portrait": key})
				_check(layer.state_of(slot) == layer.St.ACTION and layer.frame_of(slot) == f_d
					and tr.texture == (a["tex"] as Array)[f_d] and not layer.ghost_visible(slot)
					and absf(tr.modulate.a - 1.0) < 0.001,
					"%s 同键再 say：不重播（仍第 %d 帧，无残影）" % [tag, f_d])
				# e. 换键：槽里先站着另一张静态立绘，残影应是它的静态图
				var other: Array = []
				for it in items:
					if it[0] != key and it[1] == who:      # 同一角色的另一张立绘（有没有动作条目都行：残影取的是起播前槽里的静态图）
						other = it
						break
				if not other.is_empty() and fade > 0.0:
					layer._act.erase(key)
					for s in SLOTS:
						layer._reset_slot(s)
					layer.apply_slots(_slot_map(slot, who, other[0]))
					var o_tex: Texture2D = tr.texture
					var o_rect: Array = _rect(tr)
					layer._act[key] = grp
					grp["cursor"] = (i - 1 + alts.size()) % alts.size()
					layer.apply_slots(_slot_map(slot, who, key))
					var g: TextureRect = layer._ghost[slot]
					_check(g.visible and g.texture == o_tex and _close([g.position.x, g.position.y, g.size.x, g.size.y], o_rect, 0.01)
						and layer.alt_of(slot) == i and absf(tr.modulate.a) < 0.001,
						"%s 换键起播：残影是上一张立绘的静态图（%s）" % [tag, other[0]])
					layer._process(fade + 0.001)
					layer._process(step)
				# f. 播到末尾：停在雪碧图的末帧上（不换成静态立绘），人物停在静态立绘原来的位置上；再过两帧仍停着
				var guard: int = 0
				while layer.state_of(slot) == layer.St.ACTION and guard < n + 10:
					guard += 1
					layer._process(step)
				var last_tex: Texture2D = (a["tex"] as Array)[n - 1]
				_check(layer.state_of(slot) == layer.St.HOLD and (tr.texture is AtlasTexture) and tr.texture == last_tex
					and tr.visible and not layer.ghost_visible(slot),
					"%s 播完停在末帧上（雪碧图第 %d 帧，不换成静态立绘）" % [tag, n - 1])
				if tr.texture is AtlasTexture:
					var pad2: Array = a.get("pad", [0, 0, 0, 0])
					var k2: float = tr.size.y / float(tr.texture.get_height())
					var m2: Array = [tr.position.x + float(pad2[0]) * k2, tr.position.y + float(pad2[1]) * k2,
						(tw - float(pad2[0]) - float(pad2[2])) * k2, (th - float(pad2[1]) - float(pad2[3])) * k2]
					_check(_close(m2, s_rect, 0.6), "%s 停住时的位置与静态立绘重合（换算 %s，静态 %s）" % [tag, _fmt(m2), _fmt(s_rect)])
				layer._process(step)
				layer._process(step)
				_check(layer.state_of(slot) == layer.St.HOLD and tr.texture == last_tex and tr.visible, "%s 再过两帧仍停在末帧" % tag)
		grp["cursor"] = saved_cursor
	print("align: %s（失败 %d 项）" % ["PASS" if _fail == 0 else "FAIL", _fail])
	quit(1 if _fail > 0 else 0)
