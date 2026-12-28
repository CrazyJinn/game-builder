"""test_blend_run.py — blend_run.py 里不碰 bpy、不起子进程的几个判定。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blend_run as R  # noqa: E402


def test_i2i_refuses_approved_layer_unless_forced():
    """图层已批准的机位默认不重出：成图是原地覆盖的，重出等于换掉人批过的图。"""
    assert R.i2i_refused({"layer_status": 11}) == "图层已批准（11）"
    assert R.i2i_refused({"layer_status": 11}, force=True) == ""
    for st in (None, 0, -1, 10):
        assert R.i2i_refused({"layer_status": st}) == ""


def test_scene_cover_skips_outdoor_and_missing():
    assert R.scene_cover({"info": {"cover": 17.9}}) == 17.9
    assert R.scene_cover({"info": {"cover": 58.4, "open": True}}) is None      # 室外机位不判空
    assert R.scene_cover({"info": {}}) is None and R.scene_cover(None) is None


def test_is_empty_reads_the_check_verdict():
    assert R.is_empty({"info": {"cover": 6.7, "empty": True}})
    assert not R.is_empty({"info": {"cover": 11.1}})                            # 人已批准的、小房间：读数不判空
    assert not R.is_empty(None)
