extends SceneTree
## 精灵帧立绘层 headless 逻辑冒烟：用手写的 slots / say 行驱动 AnimPortraitLayer，断言播放模型。
## 立绘视频（清单条目带 "from_anchor"）：
##   1) 首次出场 say → 进 ACTION、第 0 帧是雪碧图里的帧（锚点），不淡入；_process 逐帧推进
##   2) 播到末尾 → HOLD，停在雪碧图的末帧上（立绘视频不换成静态立绘）；再过几帧仍停着
##   3) 别的槽说话（全槽快照里本槽键没变）→ 本槽不动
##   4) 同一键的下一句 say → 不重播：仍停在末帧、无残影（2026-12-03 用户裁定「同键保持、换键才播」）；
##      换键（先换成静态立绘再换回来）→ 从第 0 帧起播、同帧的 line_ready 不二次起播，并从上一张画面淡入（残影可见 → 走完后隐藏）
##   5) 淡入进行到一半 / 动作播到一半时别的槽说话 → 本槽不重播、贴图被补回当前帧、淡入不中断
##   6) 没有动作帧的变体 → 普通静态贴图；清空槽 → 隐藏
## 旧条目（第 1 帧就是静态图 / hold_last 停末帧）按原来的断言走：同键每句重播、多组动作逐句轮换。
##
## 用法（从项目根跑）：
##   "D:/godot/Godot_v4.7.1-stable_win64_console.exe" --headless -s <本文件绝对路径> --path 99_game -- <动作键hexid> <无动作的静态键hexid> <角色名>
## 退出码：0 全过 / 1 有失败项 / 2 参数错 / 4 超时。

var _fail := 0


func _check(cond: bool, label: String) -> void:
	print("%s %s" % ["OK  " if cond else "FAIL", label])
	if not cond:
		_fail += 1


func _initialize() -> void:
	# 看门狗：断言脚本一旦因运行时错误中断，协程走不到 quit()，headless 进程会一直挂着——到点强制退出（码 4）
	create_timer(30.0).timeout.connect(func():
		print("smoke: TIMEOUT（30s 内没跑完，多半是脚本运行时错误）")
		quit(4))
	_run()   # async：先等一帧让节点 _ready（清单加载）跑完


func _run() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() < 3:
		push_error("用法: smoke_anim_portrait.gd -- <动作键> <无动作的静态键> <角色名>")
		quit(2)
		return
	var act_key: String = args[0]
	var static_key: String = args[1]
	var who: String = args[2]

	var layer = load("res://scripts/ui/AnimPortraitLayer.gd").new()
	root.add_child(layer)
	await process_frame

	var st: Dictionary = layer.St
	var tr_l: TextureRect = layer._nodes["left"]
	var tr_r: TextureRect = layer._nodes["right"]
	if not layer._act.has(act_key):
		_check(false, "清单里没有 actions[%s]" % act_key)
		quit(1)
		return
	if layer._act.has(static_key):
		_check(false, "第二个参数要给一个没有动作条目的静态立绘键（%s 有条目）" % static_key)
		quit(1)
		return
	var grp: Dictionary = layer._act[act_key]          # 一个键 = {list: [多组动作], cursor: 下一句 say 用哪一组}
	var all_alts: Array = (grp["list"] as Array).duplicate()
	var is_fl: bool = bool((all_alts[0] as Dictionary).get("from_anchor", false))
	var act_tex: Array = layer._load_tex(all_alts[0])  # 冒烟直接读帧，先把这一组的雪碧图加载进来
	var step: float = 1.0 / float(all_alts[0]["fps"]) + 0.01     # 每次手动 _process 推进「一帧多一点」= 正好走一帧
	var static_tex: Texture2D = layer._resolve(who, act_key)
	var n_act: int = act_tex.size()
	var last: int = n_act - 1
	var hold_last: bool = bool(all_alts[0].get("hold_last", false))
	print("INFO %s：动作 fps=%s，%d 帧 × %d 组；hold_last=%s" % ["立绘视频（锚点→立绘）" if is_fl else "旧条目", all_alts[0]["fps"], n_act, all_alts.size(), hold_last])
	_check(n_act >= 2, "清单：动作 %d 帧 × %d 组（雪碧图按需加载成功）" % [n_act, all_alts.size()])
	# 第 1~5 段只验「单组动作怎么播」：先把该键临时收成 1 组，最后再恢复多组验轮换
	grp["list"] = [all_alts[0]]
	grp["cursor"] = 0

	var left := {"who": who, "portrait": act_key}
	var left_static := {"who": who, "portrait": static_key}
	var right_static := {"who": "别的角色", "portrait": static_key}
	var first_is_static: bool = (all_alts[0] as Dictionary).has("pad") and not is_fl   # 旧的视频条目（带 pad、不是 from_anchor）：第 1 帧直接贴静态图
	var first_tex: Texture2D = static_tex if first_is_static else act_tex[0]
	if not hold_last and not is_fl:
		print("INFO 这一组动作 hold_last=false：播完会回待机循环，这里的停末帧断言不适用，跳过")
		quit(0)
		return

	# ── 1) 首次出场 ──
	layer.apply_slots({"left": left, "center": null, "right": null})
	layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})
	_check(layer.state_of("left") == st.ACTION, "1) 进 ACTION")
	_check(tr_l.visible and tr_l.texture == first_tex, "1) 显示动作第 0 帧%s" % ("（锚点，雪碧图帧）" if is_fl else ("（直接贴静态立绘）" if first_is_static else "")))
	_check(layer.fade_of("left") == 0.0 and not layer.ghost_visible("left"), "1) 首次出场不淡入")
	layer._process(step)
	_check(layer.frame_of("left") == 1 and tr_l.texture == act_tex[1], "1) _process 后到第 1 帧")

	# ── 2) 播到末尾之后 ──
	# 一步一步推进直到播完（不按固定步数算：每步多给的 0.01 秒会累积，中途某一步会走两帧）
	var guard: int = 0
	while layer.state_of("left") == st.ACTION and guard < n_act + 5:
		guard += 1
		layer._process(step)
	_check(guard < n_act + 5, "2) 动作在 %d 步内播完（共 %d 帧）" % [guard, n_act])
	var after_tex: Texture2D = act_tex[last]
	_check(layer.state_of("left") == st.HOLD and tr_l.texture == act_tex[last] and (tr_l.texture is AtlasTexture),
		"2) 播完 → 停在末帧上（%s）" % ("立绘视频：不换成静态立绘" if is_fl else "hold_last"))
	layer._process(step)
	layer._process(step)
	_check(layer.state_of("left") == st.HOLD and tr_l.texture == after_tex, "2) 再过两帧仍停着")

	# ── 3) 别的槽说话（全槽快照里本槽键没变）不打断本槽 ──
	layer.apply_slots({"left": left, "center": null, "right": right_static})
	layer.on_line_ready("say", {"pos": "right", "who": "别的角色", "portrait": static_key})
	_check(layer.state_of("left") == st.HOLD and tr_l.texture == after_tex, "3) 别的槽说话：本槽保持不动")

	# ── 4) 同一键的下一句 say ──
	layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})
	if is_fl:
		_check(layer.state_of("left") == st.HOLD and layer.frame_of("left") == last and tr_l.texture == after_tex
			and not layer.ghost_visible("left") and absf(tr_l.modulate.a - 1.0) < 0.001,
			"4) [立绘视频] 同键下一句：不重播，仍停在末帧，无残影")
		# 换键才播（2026-12-03 用户裁定「同键保持、换键才播」）：先换成静态立绘、再换回动作键。
		# 同键已不再淡入，原第 4 段的淡入断言挪到换键上；走的也是真实路径——apply_slots 起播，同帧紧跟一句 line_ready
		layer.apply_slots({"left": left_static, "center": null, "right": right_static})
		layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": static_key})
		var prev_tex: Texture2D = tr_l.texture
		layer.apply_slots({"left": left, "center": null, "right": right_static})      # 键变 → apply_slots 起播 + 淡入
		layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})  # 同帧 line_ready → 空操作
		_check(layer.state_of("left") == st.ACTION and layer.frame_of("left") == 0 and tr_l.texture == first_tex,
			"4) [立绘视频] 换键：从第 0 帧起播，同帧 line_ready 不二次起播")
		var fade: float = float(all_alts[0].get("fade", 0.15))
		if fade > 0.0:
			var g: TextureRect = layer._ghost["left"]
			_check(g.visible and g.texture == prev_tex and layer.fade_of("left") > 0.0 and absf(tr_l.modulate.a) < 0.001,
				"4) [立绘视频] 换键起播：残影是上一张立绘、主节点透明度 0")
			layer._process(fade + 0.001)
			_check(not layer.ghost_visible("left") and layer.fade_of("left") == 0.0 and absf(tr_l.modulate.a - 1.0) < 0.001,
				"4) [立绘视频] 淡入走完：残影隐藏、主节点不透明")
		else:
			print("INFO 这一段的 fade=0（硬切），跳过淡入断言")
	else:
		_check(layer.state_of("left") == st.ACTION and layer.frame_of("left") == 0 and tr_l.texture == first_tex,
			"4) [旧条目] 同键下一句：ACTION 从第 0 帧重播")

	# ── 5) 本槽动作进行中（含淡入期间）别的槽说话 ──
	# 立绘视频同键不重播 → 要本槽重新起播得先让它换键：统一「清槽 → 再出场」
	for sl_a in layer._nodes.keys():
		layer._reset_slot(sl_a)
	if is_fl and float(all_alts[0].get("fade", 0.15)) > 0.0:
		# 5a) 淡入进行到一半时别的槽说话：淡入不中断、残影还在、本槽不重播（帧号不变）
		layer.apply_slots({"left": left_static, "center": null, "right": right_static})
		layer.apply_slots({"left": left, "center": null, "right": right_static})   # 键变 → 起播 + 从静态图淡入
		layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})
		var half: float = float(all_alts[0].get("fade", 0.15)) * 0.5
		layer._process(half)
		var a_before: float = tr_l.modulate.a
		var f_before: int = layer.frame_of("left")
		layer.apply_slots({"left": left, "center": null, "right": right_static})
		layer.on_line_ready("say", {"pos": "right", "who": "别的角色", "portrait": static_key})
		_check(layer.ghost_visible("left") and layer.fade_of("left") > 0.0
			and absf(tr_l.modulate.a - a_before) < 0.001 and layer.frame_of("left") == f_before,
			"5) 淡入进行到一半时别的槽说话：淡入不中断、残影还在、本槽不重播")
		layer._process(half + 0.001)
		for sl_b in layer._nodes.keys():
			layer._reset_slot(sl_b)
	# 5b) 动作播到第 2 帧时别的槽说话
	layer.apply_slots({"left": left, "center": null, "right": right_static})
	layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})   # 立绘视频：空操作；旧条目：重播（仍第 0 帧）
	layer._process(step)
	layer._process(step)
	_check(layer.frame_of("left") == 2, "5) 本槽动作播到第 2 帧")
	layer.apply_slots({"left": left, "center": null, "right": right_static})
	layer.on_line_ready("say", {"pos": "right", "who": "别的角色", "portrait": static_key})
	_check(layer.state_of("left") == st.ACTION and layer.frame_of("left") == 2 and tr_l.texture == act_tex[2],
		"5) 别的槽说话：本槽动作不从头重播、texture 被补回当前帧")

	# ── 6) 同一个键挂了多组动作：逐句轮换 ──
	grp["list"] = all_alts                                    # 恢复成清单里的全部组
	for s in layer._nodes.keys():
		layer._reset_slot(s)
	if all_alts.size() > 1 and not is_fl:   # 立绘视频条目恒为单组、同键不重播，没有轮换
		var start: int = (int(grp["cursor"]) + 1) % all_alts.size()      # 下一句 say 会用哪一组
		var seen: Array = []
		for i in range(all_alts.size() + 1):
			layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": act_key})
			seen.append(layer.alt_of("left"))
		var expect: Array = []
		for i in range(all_alts.size() + 1):
			expect.append((start + i) % all_alts.size())
		_check(seen == expect, "6) 同键连续 say 逐句轮换 %d 组并回到第一组：%s" % [all_alts.size(), seen])
		var cur: int = layer.alt_of("left")
		layer.apply_slots({"left": left, "center": null, "right": right_static})
		layer.on_line_ready("say", {"pos": "right", "who": "别的角色", "portrait": static_key})
		_check(layer.alt_of("left") == cur, "6) 别的槽说话不推进轮换")
	else:
		print("INFO 该键只有 1 组动作（或立绘视频条目恒为单组），跳过轮换断言")

	# ── 7) 无动作帧的变体 → 静态；清空 → 隐藏 ──
	layer.apply_slots({"left": left_static, "center": null, "right": right_static})
	layer.on_line_ready("say", {"pos": "left", "who": who, "portrait": static_key})
	_check(layer.state_of("left") == st.STATIC and not (tr_l.texture is AtlasTexture), "7) 无动作帧的变体 → 普通静态贴图")
	_check(tr_r.visible and not (tr_r.texture is AtlasTexture), "7) 别的角色（无待机无动作）→ 静态贴图")
	_check(not layer.ghost_visible("left") and absf(tr_l.modulate.a - 1.0) < 0.001, "7) 换成静态立绘后残影收掉、不透明度复原")
	layer.apply_slots({"left": null, "center": null, "right": null})
	_check(layer.state_of("left") == st.NONE and not tr_l.visible and not tr_r.visible, "7) 清空槽 → 隐藏")

	print("smoke: %s（失败 %d 项）" % ["PASS" if _fail == 0 else "FAIL", _fail])
	quit(1 if _fail > 0 else 0)
