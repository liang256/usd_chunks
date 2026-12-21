"""Viewport prim-pick keymap: Ctrl+click on every OS, plus the event macOS actually sends.

These run outside Blender. The live click still has to be checked on a Mac.
"""
from __future__ import annotations

from usd_chunks.frontends.blender import pick_keymap


def test_windows_and_linux_bind_only_ctrl_left_click():
    for platform in ("win32", "linux"):
        assert pick_keymap.bindings(platform) == (("LEFTMOUSE", {"ctrl": True}),)


def test_macos_also_binds_the_control_click_appkit_delivers():
    """Control+left-click arrives as a right-click with Control still held."""
    assert pick_keymap.bindings("darwin") == (
        ("LEFTMOUSE", {"ctrl": True}),
        ("RIGHTMOUSE", {"ctrl": True}),
    )


def test_plain_right_click_is_not_a_pick():
    for platform in ("win32", "linux", "darwin"):
        for _event, mods in pick_keymap.bindings(platform):
            assert mods.get("ctrl") is True
            assert "oskey" not in mods
