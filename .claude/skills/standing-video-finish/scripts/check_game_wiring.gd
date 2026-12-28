extends SceneTree
## 正式场景的立绘动画接线检查（headless，几秒）。装进游戏的雪碧图和清单只是数据——正式场景得真的用动画层、
## 并且把 line_ready 接到它上面（旧格式条目的同键重播靠它整行里的 pos；立绘视频换键才播，起播由 portrait_changed 完成，
## 2026-12-03 起同键保持不重播——这根线对它是空操作，但接线照旧检查，旧条目还要用）。
## 2026-11-29 之前动画只在 demo 场景里生效，而那个场景自己替换立绘层、自己接信号，所以 Game.gd 漏接它也测不出来——
## 这个脚本直接实例化 res://scenes/Game.tscn 来查，不经过任何外壳场景。
##
## 查什么：
##   0) autoload ScriptInterpreter 在树里（-s 模式下脚本里不能直接写 autoload 的名字，运行时按名字从树根取）；
##   1) Game.tscn 实例化后，立绘层是 AnimPortraitLayer；
##   2) ScriptInterpreter.line_ready 接到了这个立绘层的 on_line_ready，portrait_changed 接到了它的 apply_slots（各恰好一次）；
##   3) 立绘层读进了清单 res://data/portrait_anims.json：解析成功、顶层 scale 是 1.0（正式游戏的立绘尺寸）；
##   4) 清单里每条立绘视频条目（带 "from_anchor"）引用的雪碧图都导过、资源存在（缺图的条目运行时会悄悄回退静态），
##      运行时读进的条数与清单一致；
##   5) 点名的立绘键（可选，命令行参数）在运行时的动作表里。
##
## 用法（从项目根跑；先让 Godot 导入过雪碧图）：
##   "D:/godot/Godot_v4.7.1-stable_win64_console.exe" --headless -s <本文件绝对路径> --path 99_game -- [<立绘键> …]
## 退出码：0 全过 / 1 有失败项 / 2 参数错 / 4 超时。
## 注意：实例化 Game 场景会真的启动游戏（走到起始段），和正常进游戏一样会在段头写一次 quick 存档槽。

const LAYER_SCRIPT := "res://scripts/ui/AnimPortraitLayer.gd"
const TIMEOUT := 60.0

var _fail := 0


func _check(cond: bool, label: String) -> void:
	print("%s %s" % ["OK  " if cond else "FAIL", label])
	if not cond:
		_fail += 1


func _initialize() -> void:
	create_timer(TIMEOUT).timeout.connect(func():
		print("wiring: TIMEOUT（%.0fs 内没跑完）" % TIMEOUT)
		quit(4))
	_run()


func _connected(sig: Signal, object: Object, method: String) -> int:
	# 这个信号接到 object.method 的次数
	var n := 0
	for conn in sig.get_connections():
		var cb: Callable = conn["callable"]
		if cb.get_object() == object and cb.get_method() == method:
			n += 1
	return n


func _run() -> void:
	var args := OS.get_cmdline_user_args()
	var si: Node = root.get_node_or_null("ScriptInterpreter")
	_check(si != null, "0) autoload ScriptInterpreter 在树里（%s）" % ("有" if si != null else "没有：-s 模式没有加载 autoload"))
	if si == null:
		quit(1)
		return
	var packed: PackedScene = load("res://scenes/Game.tscn")
	if packed == null:
		_check(false, "读不到 res://scenes/Game.tscn")
		quit(2)
		return
	var game: Node = packed.instantiate()
	root.add_child(game)          # _ready 同步执行完：建层、接信号、启动游戏
	await process_frame

	var layer: Variant = game.get("_portraits")
	var is_layer: bool = layer is Object and (layer as Object).get_script() == load(LAYER_SCRIPT)
	_check(is_layer, "1) Game 场景的立绘层是 AnimPortraitLayer（实际：%s）"
		% [(layer as Object).get_script().resource_path if layer is Object else str(layer)])
	if not is_layer:
		game.queue_free()
		quit(1)
		return
	var l: Object = layer
	_check(_connected(si.line_ready, l, "on_line_ready") == 1,
		"2) line_ready → 立绘层.on_line_ready 接了 1 次（实际 %d）" % _connected(si.line_ready, l, "on_line_ready"))
	_check(_connected(si.portrait_changed, l, "apply_slots") == 1,
		"2) portrait_changed → 立绘层.apply_slots 接了 1 次（实际 %d）" % _connected(si.portrait_changed, l, "apply_slots"))
	_check(game.is_ancestor_of(l as Node) and (l as CanvasItem).is_visible_in_tree(), "2) 立绘层在场景树里、可见")

	# 3) 清单
	var parsed: Variant = null
	if FileAccess.file_exists("res://data/portrait_anims.json"):
		parsed = JSON.parse_string(FileAccess.get_file_as_string("res://data/portrait_anims.json"))
	_check(parsed is Dictionary, "3) 清单 data/portrait_anims.json 解析成功")
	if parsed is Dictionary:
		var man: Dictionary = parsed
		_check(is_equal_approx(float(man.get("scale", 1.0)), 1.0),
			"3) 清单顶层 scale = 1.0（正式游戏的立绘尺寸；实际 %s）" % str(man.get("scale", 1.0)))
		# 4) 每条立绘视频条目的雪碧图都导过（只查资源在不在，不解码——全部解码要两三个 GB）
		var acts: Dictionary = man.get("actions", {})
		var n_video := 0
		var missing: Array = []
		for key in acts.keys():
			if not (acts[key] is Dictionary):
				continue
			var e: Dictionary = acts[key]
			if not bool(e.get("from_anchor", false)):
				continue
			n_video += 1
			for p in (e.get("sheets", [e]) as Array):
				var path: String = str((p as Dictionary).get("sheet", ""))
				if path == "" or not ResourceLoader.exists(path):
					missing.append("%s → %s" % [key, path])
		_check(n_video > 0, "4) 清单里有立绘视频条目（%d 条）" % n_video)
		_check(missing.is_empty(), "4) 立绘视频条目引用的雪碧图都在、都导过（缺 %d 张）" % missing.size())
		for m in missing:
			print("     缺: %s" % m)
		# 运行时那边读进了多少条立绘视频（条目字段不全时会被丢掉、回退静态）
		var act: Dictionary = l.get("_act")
		var n_runtime := 0
		for key in act.keys():
			for a in ((act[key] as Dictionary)["list"] as Array):
				if bool((a as Dictionary).get("from_anchor", false)):
					n_runtime += 1
					break
		_check(n_runtime == n_video, "4) 运行时读进了 %d 条立绘视频（清单 %d 条）" % [n_runtime, n_video])
		# 5) 点名的键
		for a in args:
			_check(act.has(str(a)), "5) %s 在运行时的动作表里（能播）" % a)

	game.queue_free()
	await process_frame
	print("wiring: %s（失败 %d 项）" % ["通过" if _fail == 0 else "没过", _fail])
	quit(1 if _fail > 0 else 0)
