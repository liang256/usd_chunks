"""Which mouse events pick a USD prim in Blender's 3D viewport.

The gesture is Ctrl+click on every platform. AppKit does not deliver that click as a
left-mouse event: Control+left-click becomes ``rightMouseDown`` and keeps the Control
modifier (Apple's NSResponder: control-click invokes ``rightMouseDown:``, not
``mouseDown:``). Blender's Cocoa windowing forwards that as RIGHTMOUSE with ctrl held,
so a LEFTMOUSE+ctrl keymap item never matches a real Mac click. Simulated events inside
Blender still arrive as LEFTMOUSE+ctrl, which is why that binding works in tests and
not under a real click. The extra RIGHTMOUSE+ctrl item is the same gesture.
"""
from __future__ import annotations


def bindings(platform: str) -> tuple[tuple[str, dict], ...]:
    """(event type, keymap modifiers) for prim picking on `platform`."""
    left = ("LEFTMOUSE", {"ctrl": True})
    if platform == "darwin":
        return (left, ("RIGHTMOUSE", {"ctrl": True}))
    return (left,)
