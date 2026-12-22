"""Show Hydra's render in Blender on macOS, where the viewport has no OpenGL context.

UsdImagingGLEngine.Render() finishes by presenting Hydra's colour and depth AOVs through
HgiInterop. HgiInterop composites into an OpenGL framebuffer ("if hgi==HgiMetal and
dstApi==OpenGL then TransferToApp will present the metal textures to the gl application").
Blender on macOS draws with Metal and has no current OpenGL context, so the live stage
never reaches the viewport. Render() does not raise, which is why the Hydra view can be
on, the cooked stage can hold the mesh, and the error field stays empty.

Python's UsdImagingGL.Engine wrapper does not expose SetEnablePresentation or
GetAovRenderBuffer. On a Metal backend this module turns presentation off, renders
offscreen, copies the AOV render buffers, and draws them as a full-viewport quad with
Blender's GPU API. On Blender 5.x the quad writes fragment depth so Blender objects
occlude the stage. Blender 4.3 cannot write fragment depth from a Python shader, so
there the stage draws over Blender objects.

The C++ methods are resolved from the USD library already loaded in the process. One
implementation therefore works with the pxr namespace Blender baked into that build
(`pxrBlender_v26_08__pxrReserved__` on 5.3, `pxrInternal_v0_24__pxrReserved__` on 4.3).
Blender exports the TfToken constructor and not the destructor, so the colour and depth
tokens are constructed once and reused. Windows and Linux keep calling Engine.Render,
which presents into Blender's OpenGL context as before.
"""
from __future__ import annotations

import ctypes
import logging
import sys

import numpy as np

logger = logging.getLogger(__name__)

#: Boost.Python instance: PyObject_VAR_HEAD (24) + dict (8) + weakrefs (8).
#: instance_holder: vptr (8) + m_next (8), then the UsdImagingGLEngine held by value.
#: Matches Blender 4.3 (Python 3.11) and Blender 5.3 (Python 3.13) on 64-bit CPython.
_BOOST_PYTHON_OBJECTS_OFFSET = 40
_BOOST_PYTHON_HELD_OFFSET = 16

#: HdRenderBuffer vtable, Itanium ABI, after HdBprim:
#: 0 dtor1, 1 dtor2, 2 Sync, 3 Finalize, 4 GetInitialDirtyBitsMask, 5 Allocate,
#: 6 GetWidth, 7 GetHeight, 8 GetDepth, 9 GetFormat, 10 IsMultiSampled, 11 Map,
#: 12 Unmap, 13 IsMapped, 14 Resolve, 15 IsConverged.
_RB_GET_WIDTH = 6
_RB_GET_HEIGHT = 7
_RB_GET_FORMAT = 9
_RB_MAP = 11
_RB_UNMAP = 12
_RB_RESOLVE = 14

# HdFormat -> (numpy dtype, component count). Values from pxr/imaging/hd/types.h.
_FORMATS = {
    3: (np.uint8, 4),     # HdFormatUNorm8Vec4
    11: (np.float16, 4),  # HdFormatFloat16Vec4
    12: (np.float32, 1),  # HdFormatFloat32
    15: (np.float32, 4),  # HdFormatFloat32Vec4
}

_native = None
_native_failed = False
_shader = None
_configured_engine = None
_failed = False
_last_error = ""


def last_error() -> str:
    """The last Metal presentation failure, or empty when the last draw succeeded."""
    return _last_error


def reset() -> None:
    """Drop per-engine state. Called when the Hydra view is turned off."""
    global _shader, _configured_engine, _failed, _last_error
    _shader = None
    _configured_engine = None
    _failed = False
    _last_error = ""


def blender_backend_is_metal() -> bool:
    """True when Blender's GPU backend is Metal."""
    try:
        import gpu
        return gpu.platform.backend_type_get() == "METAL"
    except Exception:
        return False


def hydra_hgi_is_metal(engine) -> bool:
    """True when this engine's Hydra backend is Metal.

    GetRendererHgiDisplayName is wrapped; on the Mac mini it returned Metal while the
    viewport stayed empty.
    """
    try:
        name = engine.GetRendererHgiDisplayName() or ""
    except Exception:
        return False
    return "metal" in str(name).lower()


def needs_offscreen_present(engine=None) -> bool:
    """True when Hydra cannot present into Blender's framebuffer on this draw.

    Only macOS. A Metal GPU backend, or an engine whose HGI is Metal, is the case
    HgiInterop cannot finish: presentation wants OpenGL.
    """
    if sys.platform != "darwin":
        return False
    if blender_backend_is_metal():
        return True
    return engine is not None and hydra_hgi_is_metal(engine)


def itanium_nested(namespace: str, *parts: str) -> str:
    """Itanium nested-name encoding of `namespace::part0::part1::...` without the N/E wrap.

    Callers add `_ZN` / `_ZNK`, the nested `E`, and the argument types. Length prefixes
    are byte counts, which for these ASCII names is `len`.
    """
    encoded = f"{len(namespace)}{namespace}"
    for part in parts:
        encoded += f"{len(part)}{part}"
    return encoded


def engine_method_symbol(namespace: str, method: str, *, const: bool, args: str) -> str:
    """Mangled UsdImagingGLEngine method, e.g. SetEnablePresentation(bool)."""
    prefix = "_ZNK" if const else "_ZN"
    nested = itanium_nested(namespace, "UsdImagingGLEngine", method)
    return f"{prefix}{nested}E{args}"


def token_ctor_symbol(namespace: str) -> str:
    # Nested-name is N <namespace> <TfToken> <C1> E, then the argument types.
    # C1 is an Itanium special name, not a length-prefixed source name.
    return f"_ZN{itanium_nested(namespace, 'TfToken')}C1EPKc"


def required_native_symbols(namespace: str) -> tuple[str, ...]:
    """C++ symbols the Metal path binds. Blender's libusd_ms.dylib exports these.

    TfToken destructors (D0/D1/D2) are not exported, so they are not listed and
    must not be looked up. Colour and depth tokens are constructed once and reused.
    """
    return (
        engine_method_symbol(namespace, "GetCurrentRendererId", const=True, args="v"),
        engine_method_symbol(namespace, "SetEnablePresentation", const=False, args="b"),
        engine_method_symbol(namespace, "GetAovRenderBuffer", const=True, args="RKNS_7TfTokenE"),
        token_ctor_symbol(namespace),
    )


def hd_format_layout(fmt: int):
    """(dtype, components, bytes per pixel) for an HdFormat we can upload, or None."""
    spec = _FORMATS.get(int(fmt))
    if spec is None:
        return None
    dtype, comps = spec
    return dtype, comps, int(np.dtype(dtype).itemsize) * comps


def fragment_source(write_depth: bool) -> str:
    """GLSL for the composite quad. Empty Hydra pixels (far depth) are discarded."""
    depth_write = "  gl_FragDepth = d;\n" if write_depth else ""
    return (
        "void main() {\n"
        "  float d = texture(depthTex, uv).r;\n"
        "  if (d >= 0.9999999) { discard; }\n"
        "  vec4 c = texture(colorTex, uv);\n"
        "  fragColor = vec4(c.rgb, 1.0);\n"
        + depth_write +
        "}\n"
    )


def engine_cpp_pointer(py_engine) -> int | None:
    """The UsdImagingGLEngine* inside a Boost.Python Engine wrapper, or None."""
    pyobj = id(py_engine)
    holder = ctypes.c_void_p.from_address(pyobj + _BOOST_PYTHON_OBJECTS_OFFSET).value
    if not holder:
        return None
    return holder + _BOOST_PYTHON_HELD_OFFSET


class _Native:
    """C++ entry points on the USD library already loaded in this process."""

    def __init__(self, handle, namespace: str):
        self.namespace = namespace
        self._handle = handle
        self.set_enable_presentation = _cfunc(
            handle, engine_method_symbol(namespace, "SetEnablePresentation", const=False, args="b"),
            None, [ctypes.c_void_p, ctypes.c_bool])
        self.get_aov_render_buffer = _cfunc(
            handle,
            engine_method_symbol(namespace, "GetAovRenderBuffer", const=True, args="RKNS_7TfTokenE"),
            ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p])
        self.token_ctor = _cfunc(
            handle, token_ctor_symbol(namespace), None, [ctypes.c_void_p, ctypes.c_char_p])
        # TfToken is interned. Blender does not export the destructor, so each AOV
        # name is constructed once and kept for the life of this binding.
        self._tokens: dict[bytes, ctypes.c_void_p] = {}

    def disable_presentation(self, engine_ptr: int) -> None:
        self.set_enable_presentation(engine_ptr, False)

    def aov_token(self, name: bytes) -> ctypes.c_void_p:
        """The interned TfToken for `name`, constructed on first use and reused after."""
        token = self._tokens.get(name)
        if token is None:
            token = ctypes.c_void_p()
            self.token_ctor(ctypes.byref(token), name)
            self._tokens[name] = token
        return token

    def aov_buffer(self, engine_ptr: int, name: bytes):
        token = self.aov_token(name)
        return self.get_aov_render_buffer(engine_ptr, ctypes.byref(token))


def _cfunc(handle, symbol: str, restype, argtypes):
    addr = _dlsym(handle, symbol)
    if not addr:
        raise RuntimeError(f"USD symbol not found: {symbol}")
    func = ctypes.CFUNCTYPE(restype, *argtypes)(addr)
    return func


def _dlsym(handle, symbol: str):
    lib = _libsystem()
    lib.dlsym.restype = ctypes.c_void_p
    lib.dlsym.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    return lib.dlsym(handle, symbol.encode("ascii"))


def _libsystem():
    return ctypes.CDLL("/usr/lib/libSystem.B.dylib")


def _candidate_namespaces():
    """pxr namespace strings USD builds use, stock USD and Blender's."""
    names = []
    for version in range(20, 40):
        names.append(f"pxrInternal_v0_{version}__pxrReserved__")
        names.append(f"pxrBlender_v{version}__pxrReserved__")
        for minor in range(12):
            names.append(f"pxrBlender_v{version}_{minor:02d}__pxrReserved__")
    return names


def _loaded_images():
    lib = _libsystem()
    lib._dyld_image_count.restype = ctypes.c_uint32
    lib._dyld_get_image_name.restype = ctypes.c_char_p
    lib._dyld_get_image_name.argtypes = [ctypes.c_uint32]
    for index in range(lib._dyld_image_count()):
        name = lib._dyld_get_image_name(index)
        if name:
            yield name.decode("utf-8", "replace")


def _dlopen_noload(path: str):
    lib = _libsystem()
    lib.dlopen.restype = ctypes.c_void_p
    lib.dlopen.argtypes = [ctypes.c_char_p, ctypes.c_int]
    # RTLD_LAZY | RTLD_NOLOAD on Darwin.
    return lib.dlopen(path.encode("utf-8"), 0x1 | 0x10)


def _resolve_native() -> _Native | None:
    """Find UsdImagingGLEngine in the process and bind the methods Python does not wrap."""
    get_id = "GetCurrentRendererId"
    for path in _loaded_images():
        handle = _dlopen_noload(path)
        if not handle:
            continue
        for namespace in _candidate_namespaces():
            symbol = engine_method_symbol(namespace, get_id, const=True, args="v")
            if not _dlsym(handle, symbol):
                continue
            if not all(_dlsym(handle, needed) for needed in required_native_symbols(namespace)):
                continue
            native = _Native(handle, namespace)
            logger.info("usd_chunks: Metal presentation using USD namespace %s", namespace)
            return native
    return None


def _get_native() -> _Native | None:
    global _native, _native_failed
    if _native is not None or _native_failed:
        return _native
    try:
        _native = _resolve_native()
    except Exception:
        logger.exception("usd_chunks: could not bind Hydra AOV readback")
        _native = None
    if _native is None:
        _native_failed = True
        logger.error("usd_chunks: UsdImagingGLEngine C++ symbols not found; "
                     "the live stage cannot be shown on Metal")
    return _native


def _vcall(obj, slot: int, restype, *args_types_and_values):
    """Call virtual method `slot` on a C++ object. Extra args are (ctype, value) pairs."""
    vtable = ctypes.c_void_p.from_address(obj).value
    fn_addr = ctypes.c_void_p.from_address(vtable + slot * ctypes.sizeof(ctypes.c_void_p)).value
    argtypes = [ctypes.c_void_p] + [pair[0] for pair in args_types_and_values]
    func = ctypes.CFUNCTYPE(restype, *argtypes)(fn_addr)
    return func(obj, *[pair[1] for pair in args_types_and_values])


def read_aov(native: _Native, engine_ptr: int, name: bytes):
    """Copy one AOV render buffer to a numpy array, or None if it is not ready."""
    render_buffer = native.aov_buffer(engine_ptr, name)
    if not render_buffer:
        return None
    width = int(_vcall(render_buffer, _RB_GET_WIDTH, ctypes.c_uint))
    height = int(_vcall(render_buffer, _RB_GET_HEIGHT, ctypes.c_uint))
    fmt = int(_vcall(render_buffer, _RB_GET_FORMAT, ctypes.c_int))
    layout = hd_format_layout(fmt)
    if width <= 0 or height <= 0 or layout is None:
        return None
    dtype, comps, bpp = layout
    _vcall(render_buffer, _RB_RESOLVE, None)
    mapped = _vcall(render_buffer, _RB_MAP, ctypes.c_void_p)
    if not mapped:
        return None
    try:
        nbytes = width * height * bpp
        raw = ctypes.string_at(mapped, nbytes)
    finally:
        _vcall(render_buffer, _RB_UNMAP, None)
    buf = np.frombuffer(raw, dtype=dtype)
    if comps > 1:
        return buf.reshape(height, width, comps).copy()
    return buf.reshape(height, width).copy()


def select_color_aov(engine) -> None:
    """Ask Hydra for the colour output. Depth stays readable after this.

    UsdImagingGLEngine::SetRendererAov replaces the render-output set with the
    one name given (`SetRenderOutputs({id})`). A later SetRendererAov("depth")
    therefore drops colour, and GetAovRenderBuffer("color") comes back null.
    The Mac mini logs of 5bf75b73 showed exactly that: depth held the ground,
    colour did not. The verified Metal path calls SetRendererAov("color") only.
    """
    engine.SetRendererAov("color")


def _get_shader():
    global _shader
    if _shader is not None:
        return _shader
    import gpu
    info = gpu.types.GPUShaderCreateInfo()
    info.sampler(0, "FLOAT_2D", "colorTex")
    info.sampler(1, "FLOAT_2D", "depthTex")
    info.vertex_in(0, "VEC2", "pos")
    iface = gpu.types.GPUStageInterfaceInfo("usdch_iface")
    iface.smooth("VEC2", "uv")
    info.vertex_out(iface)
    info.fragment_out(0, "VEC4", "fragColor")
    # Blender 5.x exposes depth_write; it declares gl_FragDepth so the stage
    # depth-composites with Blender's own objects. Blender 4.3 lacks it.
    use_frag_depth = hasattr(info, "depth_write")
    if use_frag_depth:
        info.depth_write("ANY")
    info.vertex_source(
        "void main() { uv = pos * 0.5 + 0.5; gl_Position = vec4(pos, 0.0, 1.0); }")
    info.fragment_source(fragment_source(use_frag_depth))
    _shader = gpu.shader.create_from_info(info)
    return _shader


def _draw_quad(color: np.ndarray, depth: np.ndarray) -> None:
    import gpu
    from gpu_extras.batch import batch_for_shader

    height, width = depth.shape
    color_tex = gpu.types.GPUTexture(
        (width, height), format="RGBA32F",
        data=gpu.types.Buffer("FLOAT", color.shape, color))
    depth_tex = gpu.types.GPUTexture(
        (width, height), format="R32F",
        data=gpu.types.Buffer("FLOAT", depth.shape, depth))
    shader = _get_shader()
    batch = batch_for_shader(shader, "TRI_FAN",
                             {"pos": ((-1, -1), (1, -1), (1, 1), (-1, 1))})
    prev_depth = gpu.state.depth_test_get()
    prev_mask = gpu.state.depth_mask_get()
    prev_blend = gpu.state.blend_get()
    gpu.state.depth_test_set("LESS_EQUAL")
    gpu.state.depth_mask_set(True)
    gpu.state.blend_set("NONE")
    # Draw the clip-space quad the way the verified Mac mini path does: bind the
    # shader and draw. The shader writes gl_Position itself, so the bound view
    # matrices are left alone.
    shader.bind()
    shader.uniform_sampler("colorTex", color_tex)
    shader.uniform_sampler("depthTex", depth_tex)
    batch.draw(shader)
    gpu.state.depth_test_set(prev_depth)
    gpu.state.depth_mask_set(prev_mask)
    gpu.state.blend_set(prev_blend)


def draw(engine, stage, params) -> bool:
    """Render `stage` offscreen with Hydra and composite it into the viewport.

    Returns True when this draw took the Metal path, so the caller must not call
    Engine.Render (that would present through OpenGL). Returns False when the caller
    should use the normal OpenGL presentation path.
    """
    global _configured_engine, _failed, _last_error
    if not needs_offscreen_present(engine):
        return False
    # From here the backend is Metal. Falling back to Engine.Render would present
    # through OpenGL and can take the viewport down with it.
    if _failed:
        return True
    native = _get_native()
    if native is None:
        _failed = True
        _last_error = "Hydra AOV readback is unavailable on this USD build"
        return True

    try:
        engine_ptr = engine_cpp_pointer(engine)
        if not engine_ptr:
            raise RuntimeError("UsdImagingGL.Engine has no C++ instance")
        if _configured_engine != id(engine):
            native.disable_presentation(engine_ptr)
            select_color_aov(engine)
            _configured_engine = id(engine)
        engine.Render(stage.GetPseudoRoot(), params)

        color = read_aov(native, engine_ptr, b"color")
        depth = read_aov(native, engine_ptr, b"depth")
        if color is None or depth is None:
            return True
        color = np.ascontiguousarray(color.astype(np.float32))
        depth = np.ascontiguousarray(depth.astype(np.float32))
        if depth.ndim != 2:
            depth = depth.reshape(depth.shape[0], depth.shape[1])
        _draw_quad(color, depth)
        _last_error = ""
    except Exception as exc:
        _last_error = str(exc) or repr(exc)
        logger.exception("usd_chunks: Metal presentation failed; disabling it")
        _failed = True
        return True
    return True
