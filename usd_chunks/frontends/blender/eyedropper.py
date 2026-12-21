"""Eyedropper pick-mode decisions for a PRIM_SELECTION field.

The Blender operator lives in nodegraph.py. These helpers have no bpy, so the suite can
pin the modal rules without a viewport: Esc and right-click cancel, a click outside the
3D view cancels, a click on empty space keeps waiting, and navigation passes through.
"""
from __future__ import annotations

#: Events that cancel an armed eyedropper.
CANCEL_EVENTS = frozenset({"ESC", "RIGHTMOUSE"})

#: Viewport navigation that must still reach Blender while the eyedropper is armed.
PASS_THROUGH_EVENTS = frozenset({
    "MIDDLEMOUSE", "WHEELUPMOUSE", "WHEELDOWNMOUSE", "TRACKPADPAN", "TRACKPADZOOM",
    "MOUSEROTATE", "MOUSESMARTZOOM",
})


def modal_action(event_type: str, event_value: str, hit_viewport: bool | None) -> str:
    """What an armed eyedropper does with one event.

    Returns one of ``cancel``, ``pass_through``, ``pick``, ``miss``, ``wait``.
    ``hit_viewport`` is True when a left press landed in a 3D viewport, False when it
    landed elsewhere, and None for events that are not a left press.
    """
    if event_type in CANCEL_EVENTS:
        return "cancel"
    if event_type in PASS_THROUGH_EVENTS or event_type.startswith("NUMPAD_"):
        return "pass_through"
    if event_type == "LEFTMOUSE" and event_value == "PRESS":
        if hit_viewport is False:
            return "cancel"
        if hit_viewport is True:
            return "pick"
        return "wait"
    return "wait"


def region_contains(region_x: int, region_y: int, width: int, height: int, x: int, y: int) -> bool:
    """True when window coordinates (x, y) fall inside a region rectangle."""
    if width <= 1 or height <= 1:
        return False
    return region_x <= x < region_x + width and region_y <= y < region_y + height


def view3d_region_at(areas, x: int, y: int):
    """The VIEW_3D WINDOW region under window coordinates, or None.

    `areas` is any iterable of objects with `.type` and `.regions`, each region having
    `.type`, `.x`, `.y`, `.width` and `.height`. Blender's Area and Region match that.
    """
    for area in areas:
        if getattr(area, "type", None) != "VIEW_3D":
            continue
        for region in getattr(area, "regions", ()):
            if getattr(region, "type", None) != "WINDOW":
                continue
            if region_contains(region.x, region.y, region.width, region.height, x, y):
                return area, region
    return None
