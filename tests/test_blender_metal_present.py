"""macOS Metal presentation helpers for the Blender Hydra view.

These run outside Blender: the module does not import bpy. The live Metal draw itself
needs Blender on a Mac; what this file pins is the decision to take that path, the
UsdImagingGLEngine symbols Python does not wrap, and the AOV formats the composite reads.
"""
from __future__ import annotations

import sys

import numpy as np

from usd_chunks.frontends.blender import metal_present as mp


def test_windows_and_linux_keep_opengl_presentation():
    """The Metal path must not run off Darwin: those hosts still have a GL context."""
    if sys.platform == "darwin":
        return
    assert mp.needs_offscreen_present() is False
    assert mp.draw(engine=None, stage=None, params=None) is False


def test_itanium_mangling_matches_usdimagingglengine_symbols():
    """Python does not wrap SetEnablePresentation or GetAovRenderBuffer; the add-on
    resolves the same C++ symbols Blender's USD library exports."""
    ns = "pxrBlender_v26_03__pxrReserved__"
    assert mp.engine_method_symbol(ns, "GetCurrentRendererId", const=True, args="v") == (
        "_ZNK32pxrBlender_v26_03__pxrReserved__18UsdImagingGLEngine20GetCurrentRendererIdEv")
    assert mp.engine_method_symbol(ns, "SetEnablePresentation", const=False, args="b") == (
        "_ZN32pxrBlender_v26_03__pxrReserved__18UsdImagingGLEngine21SetEnablePresentationEb")
    assert mp.engine_method_symbol(
        ns, "GetAovRenderBuffer", const=True, args="RKNS_7TfTokenE") == (
        "_ZNK32pxrBlender_v26_03__pxrReserved__18UsdImagingGLEngine18GetAovRenderBuffer"
        "ERKNS_7TfTokenE")
    assert mp.token_ctor_symbol(ns) == "_ZN32pxrBlender_v26_03__pxrReserved__7TfTokenC1EPKc"
    needed = mp.required_native_symbols(ns)
    assert mp.token_ctor_symbol(ns) in needed
    assert all("TfTokenD" not in symbol for symbol in needed)
    assert not hasattr(mp, "token_dtor_symbol")


def test_stock_usd_namespace_mangling():
    ns = "pxrInternal_v0_26__pxrReserved__"
    assert mp.engine_method_symbol(ns, "SetEnablePresentation", const=False, args="b") == (
        "_ZN32pxrInternal_v0_26__pxrReserved__18UsdImagingGLEngine21SetEnablePresentationEb")


def test_mac_mini_blender_namespaces_are_searched():
    """The failed PR runs named these namespaces: 5.3.0 used pxrBlender_v26_08,
    4.3.1 used pxrInternal_v0_24. Both must be in the candidate list."""
    names = mp._candidate_namespaces()
    assert "pxrBlender_v26_08__pxrReserved__" in names
    assert "pxrInternal_v0_24__pxrReserved__" in names
    for ns in ("pxrBlender_v26_08__pxrReserved__", "pxrInternal_v0_24__pxrReserved__"):
        assert all("TfTokenD" not in symbol for symbol in mp.required_native_symbols(ns))


def test_aov_tokens_are_constructed_once_and_reused():
    """Without a destructor, constructing a TfToken every redraw would leak a
    reference on every frame. Colour and depth are each built once."""
    native = object.__new__(mp._Native)
    native._tokens = {}
    constructed = []

    def ctor(storage, name):
        constructed.append(name)
        storage._obj.value = 0x1000 + len(constructed)

    native.token_ctor = ctor
    color_a = native.aov_token(b"color")
    color_b = native.aov_token(b"color")
    depth = native.aov_token(b"depth")
    assert constructed == [b"color", b"depth"]
    assert color_a is color_b
    assert color_a.value != depth.value


def test_hd_format_layout_covers_storm_metal_aovs():
    """Storm on Metal writes colour as unorm8 or float16/float32 RGBA, depth as float32."""
    assert mp.hd_format_layout(3) == (np.uint8, 4, 4)       # UNorm8Vec4
    assert mp.hd_format_layout(11) == (np.float16, 4, 8)    # Float16Vec4
    assert mp.hd_format_layout(12) == (np.float32, 1, 4)    # Float32
    assert mp.hd_format_layout(15) == (np.float32, 4, 16)   # Float32Vec4
    assert mp.hd_format_layout(-1) is None
    assert mp.hd_format_layout(0) is None


def test_fragment_shader_writes_depth_only_when_blender_can():
    """Blender 5.x can write gl_FragDepth from a Python shader; 4.3 cannot, so the
    stage then draws over Blender objects."""
    with_depth = mp.fragment_source(True)
    without = mp.fragment_source(False)
    assert "gl_FragDepth = d;" in with_depth
    assert "discard" in with_depth
    assert "gl_FragDepth" not in without
    assert "discard" in without


def test_hd_render_buffer_vtable_slots_follow_hdbprim():
    """HdRenderBuffer inherits HdBprim, whose virtuals occupy slots 0-4. A wrong slot
    would Map the wrong method and the Mac viewport would stay empty or crash."""
    assert mp._RB_GET_WIDTH == 6
    assert mp._RB_GET_HEIGHT == 7
    assert mp._RB_GET_FORMAT == 9
    assert mp._RB_MAP == 11
    assert mp._RB_UNMAP == 12
    assert mp._RB_RESOLVE == 14


def test_boost_python_engine_pointer_layout():
    """The C++ engine sits at a fixed offset inside the Python wrapper Blender ships."""
    assert mp._BOOST_PYTHON_OBJECTS_OFFSET == 40
    assert mp._BOOST_PYTHON_HELD_OFFSET == 16


def test_set_renderer_aov_selects_color_only():
    """SetRendererAov replaces the output set with one name. Asking for depth
    after colour dropped the colour buffer on the Mac mini, and the draw then
    returned without painting anything."""
    calls = []

    class _Engine:
        def SetRendererAov(self, name):
            calls.append(name)

    mp.select_color_aov(_Engine())
    assert calls == ["color"]
    import inspect
    source = inspect.getsource(mp.draw)
    assert "select_color_aov(engine)" in source
    assert 'SetRendererAov("depth")' not in source


def test_quad_draw_matches_the_verified_mac_path():
    """On Blender 4.3.1 the PR quad ran without error and did not change the
    viewport. The verified draw binds the shader and draws, with no matrix push."""
    import inspect
    source = inspect.getsource(mp._draw_quad)
    assert "shader.bind()" in source
    assert "batch.draw(shader)" in source
    assert "push_pop" not in source
    assert "load_projection_matrix" not in source
    assert "gpu.matrix" not in source
    assert 'format="RGBA32F"' in source
    assert 'format="R32F"' in source
