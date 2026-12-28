# -*- coding: utf-8 -*-
"""fake_bpy —— 假的 bpy / mathutils：不进 Blender 也能跑 build 脚本的结构部分（命名、自定义属性、集合归属、坐标换算）。

给 test_scene_kit.py 用（登记层的结构单测）。
它不是 Blender：材质节点只建空壳、没有网格求值、没有射线、没有渲染。真实验证在生成机上跑 blend_run.py。
"""
import math
import sys
import types


class _List(list):
    """集合的 objects / children。成员查询照真 Blender 的口径只认名字：`ob in col.objects` 抛 TypeError，
    `ob.name in col.objects`、`col.objects.get(name)` 才对——按物件查的代码在这里就暴露，不用等真 Blender。"""

    def link(self, x):
        self.append(x)

    def unlink(self, x):
        for i, o in enumerate(self):
            if o is x:
                del self[i]
                return

    def __contains__(self, name):
        if not isinstance(name, str):
            raise TypeError("bpy_prop_collection.__contains__: expected a string or a tuple of strings")
        return any(o.name == name for o in self)

    def get(self, name):
        if not isinstance(name, str):
            raise TypeError("collection.get(): expected a string")
        return next((o for o in self if o.name == name), None)


class _Registry:
    def __init__(self, cls):
        self.cls, self.all = cls, []

    def new(self, *a):
        ob = self.cls(*a)
        self.all.append(ob)
        return ob

    def get(self, name):
        return next((x for x in self.all if x.name == name), None)

    def __getitem__(self, name):
        ob = self.get(name)
        if ob is None:
            raise KeyError(name)
        return ob


class _Socket:
    def __init__(self):
        self.default_value = 0.0


class _Node:
    def __init__(self, kind):
        self.type, self.name = kind, kind
        self.inputs = {k: _Socket() for k in ("Color", "Strength", "Metallic", "Roughness", "Surface", "Base Color", "Alpha")}
        self.inputs.update({i: _Socket() for i in range(8)})
        self.outputs = {k: _Socket() for k in ("Color", "Alpha", "Surface", "Strength", "Base Color", "Emission")}
        for i in range(6):
            self.outputs[i] = _Socket()


class _Nodes(list):
    def new(self, kind):
        n = _Node({"ShaderNodeObjectInfo": "OBJECT_INFO", "ShaderNodeEmission": "EMISSION"}.get(kind, kind))
        self.append(n)
        return n


class _Mat:
    def __init__(self, name):
        self.name = "mat_" + name
        self.node_tree = types.SimpleNamespace(nodes=_Nodes([_Node("OUTPUT_MATERIAL"), _Node("BSDF_PRINCIPLED")]),
                                               links=types.SimpleNamespace(new=lambda a, b: None))


class _Mesh:
    def __init__(self, name):
        self.name, self.verts, self.materials, self.polygons = name, [], [], []

    def from_pydata(self, v, e, f):
        self.verts = [tuple(p) for p in v]

    def update(self):
        pass


class _Mods(list):
    def new(self, name, kind):
        m = types.SimpleNamespace(name=name, type=kind, width=0, segments=0, limit_method="")
        self.append(m)
        return m


class _Obj:
    def __init__(self, name, data):
        self.name, self.data = name, data
        self.location, self.rotation_euler, self.color = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1, 1, 1, 1)
        self.modifiers, self._p = _Mods(), {}

    def __setitem__(self, k, v):
        self._p[k] = v

    def __getitem__(self, k):
        return self._p[k]

    def get(self, k, d=None):
        return self._p.get(k, d)

    @property
    def bound_box(self):
        xs, ys, zs = zip(*self.data.verts)
        return [(x, y, z) for z in (min(zs), max(zs)) for y in (min(ys), max(ys)) for x in (min(xs), max(xs))]

    @property
    def users_collection(self):
        return [c for c in sys.modules["bpy"].data.collections.all if any(o is self for o in c.objects)]


class Col(dict):
    """集合：自定义属性就是字典项。"""

    def __init__(self, name):
        super().__init__()
        self.name, self.objects, self.children = name, _List(), _List()


class _Light:
    def __init__(self, name, kind):
        self.name, self.type, self.energy, self.color, self.shadow_soft_size = name, kind, 0.0, (1, 1, 1), 0.0


class _Cam:
    def __init__(self, name):
        self.name, self.angle_y = name, 0.0
        self.dof = types.SimpleNamespace(use_dof=True)


class _Scene:
    def __init__(self):
        self.collection = types.SimpleNamespace(children=_List())
        self._p = {}
        self.render = types.SimpleNamespace()
        self.view_settings = types.SimpleNamespace()
        self.eevee = types.SimpleNamespace()
        self.world = None

    def __setitem__(self, k, v):
        self._p[k] = v

    def __getitem__(self, k):
        return self._p[k]


class Vec(tuple):
    """够用的 Vector：下标、加减、数乘、归一化；to_track_quat().to_euler() 给零旋转。"""

    def __new__(cls, it=(0, 0, 0)):
        return super().__new__(cls, [float(v) for v in it])

    x, y, z = (property(lambda s, i=i: s[i]) for i in range(3))

    def __add__(self, o):
        return Vec(a + b for a, b in zip(self, o))

    def __sub__(self, o):
        return Vec(a - b for a, b in zip(self, o))

    def __mul__(self, k):
        return Vec(a * k for a in self)

    def __truediv__(self, k):
        return Vec(a / k for a in self)

    def normalized(self):
        return self / (math.sqrt(sum(a * a for a in self)) or 1.0)

    def to_track_quat(self, *_):
        return self

    def to_euler(self):
        return (0.0, 0.0, 0.0)


def install():
    """装进 sys.modules（幂等）；返回假的 bpy 模块。"""
    if "bpy" in sys.modules and getattr(sys.modules["bpy"], "__fake__", False):
        return sys.modules["bpy"]
    bpy = types.ModuleType("bpy")
    bpy.__fake__ = True
    bpy.data = types.SimpleNamespace(
        collections=_Registry(Col), meshes=_Registry(_Mesh), objects=_Registry(_Obj), materials=_Registry(_Mat),
        lights=_Registry(_Light), cameras=_Registry(_Cam),
        worlds=_Registry(lambda name: types.SimpleNamespace(name=name)))
    bpy.data.collections.all.append(Col("Scene Collection"))
    bpy.context = types.SimpleNamespace(scene=_Scene())
    mu = types.ModuleType("mathutils")
    mu.Vector = Vec
    sys.modules["bpy"], sys.modules["mathutils"] = bpy, mu
    return bpy


def reset(bpy=None):
    """清空：回到只有场景根集合的状态。"""
    bpy = bpy or install()
    del bpy.data.collections.all[:]
    bpy.data.collections.all.append(Col("Scene Collection"))
    for reg in (bpy.data.meshes, bpy.data.objects, bpy.data.materials, bpy.data.lights, bpy.data.cameras, bpy.data.worlds):
        del reg.all[:]
    sc = bpy.context.scene
    sc._p.clear()
    sc.collection.children.clear()
    sc.world = None
    return bpy
