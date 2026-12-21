"""Eyedropper pick-mode rules for a PRIM_SELECTION field.

These run outside Blender: the helpers have no bpy. The live click itself needs Blender;
what this file pins is cancel, pass-through, a miss that keeps waiting, and a click
outside the 3D view.
"""
from __future__ import annotations

from types import SimpleNamespace

from usd_chunks.frontends.blender import eyedropper as ed


def test_escape_and_right_click_cancel_the_eyedropper():
    assert ed.modal_action("ESC", "PRESS", None) == "cancel"
    assert ed.modal_action("RIGHTMOUSE", "PRESS", None) == "cancel"


def test_viewport_navigation_passes_through_while_armed():
    assert ed.modal_action("MIDDLEMOUSE", "PRESS", None) == "pass_through"
    assert ed.modal_action("WHEELUPMOUSE", "PRESS", None) == "pass_through"
    assert ed.modal_action("NUMPAD_1", "PRESS", None) == "pass_through"


def test_a_left_click_outside_the_viewport_cancels():
    assert ed.modal_action("LEFTMOUSE", "PRESS", False) == "cancel"


def test_a_left_click_in_the_viewport_asks_for_a_pick():
    assert ed.modal_action("LEFTMOUSE", "PRESS", True) == "pick"


def test_a_left_release_keeps_waiting():
    assert ed.modal_action("LEFTMOUSE", "RELEASE", True) == "wait"


def test_region_contains_rejects_a_collapsed_region():
    assert ed.region_contains(10, 20, 100, 80, 15, 25) is True
    assert ed.region_contains(10, 20, 100, 80, 10, 20) is True
    assert ed.region_contains(10, 20, 100, 80, 110, 25) is False
    assert ed.region_contains(10, 20, 1, 80, 10, 20) is False


def test_view3d_region_at_finds_the_window_under_the_cursor():
    window = SimpleNamespace(type="WINDOW", x=100, y=50, width=400, height=300)
    header = SimpleNamespace(type="HEADER", x=100, y=350, width=400, height=26)
    view = SimpleNamespace(type="VIEW_3D", regions=[header, window])
    other = SimpleNamespace(type="NODE_EDITOR", regions=[
        SimpleNamespace(type="WINDOW", x=0, y=0, width=90, height=400)])
    assert ed.view3d_region_at([other, view], 120, 60) == (view, window)
    assert ed.view3d_region_at([other, view], 120, 360) is None
    assert ed.view3d_region_at([other, view], 10, 10) is None
