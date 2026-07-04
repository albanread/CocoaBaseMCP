"""Mirror the live Objective-C runtime into rt_classes / rt_methods via ctypes.

Same approach the Rust generator uses (dlopen libobjc), but in Python with no
dependencies. We dlopen a broad set of frameworks first so their classes are
registered, then walk objc_getClassList and copy every method's raw @encode
signature verbatim. Best-effort: a failed class never sinks the run.
"""

import ctypes

# dlopen these so their classes register before we enumerate. Add more for wider
# coverage; BridgeSupport already mirrors the documented surface, so this mainly
# adds live method encodings (including undocumented ones).
FRAMEWORKS = [
    "/System/Library/Frameworks/Foundation.framework/Foundation",
    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",
    "/System/Library/Frameworks/AppKit.framework/AppKit",
    "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics",
    "/System/Library/Frameworks/QuartzCore.framework/QuartzCore",
    "/System/Library/Frameworks/CoreImage.framework/CoreImage",
    "/System/Library/Frameworks/AVFoundation.framework/AVFoundation",
    "/System/Library/Frameworks/CoreMedia.framework/CoreMedia",
    "/System/Library/Frameworks/WebKit.framework/WebKit",
    "/System/Library/Frameworks/JavaScriptCore.framework/JavaScriptCore",
]


def _objc():
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    P, U, I, C = ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_char_p
    sigs = {
        "objc_getClassList": (I, [P, I]),
        "class_getName": (C, [P]),
        "class_getSuperclass": (P, [P]),
        "object_getClass": (P, [P]),
        "class_copyMethodList": (P, [P, ctypes.POINTER(U)]),
        "method_getName": (P, [P]),
        "method_getTypeEncoding": (C, [P]),
        "sel_getName": (C, [P]),
    }
    for fn, (ret, args) in sigs.items():
        f = getattr(objc, fn)
        f.restype, f.argtypes = ret, args
    return objc


def ingest(conn) -> tuple[int, int, int]:
    objc = _objc()
    libc = ctypes.CDLL(None)
    libc.free.argtypes = [ctypes.c_void_p]

    loaded = 0
    for fw in FRAMEWORKS:
        try:
            ctypes.CDLL(fw)
            loaded += 1
        except OSError as e:
            print(f"  ! load {fw}: {e}")

    n = objc.objc_getClassList(None, 0)
    arr = (ctypes.c_void_p * n)()
    objc.objc_getClassList(arr, n)

    cur = conn.cursor()
    ncls = nmeth = 0
    for cls in arr:
        if not cls:
            continue
        try:
            raw = objc.class_getName(cls)
            if not raw:
                continue
            name = raw.decode()
            sup = objc.class_getSuperclass(cls)
            supname = objc.class_getName(sup).decode() if sup else None
            cur.execute("INSERT OR IGNORE INTO rt_classes VALUES(?,?)", (name, supname))
            ncls += 1
            nmeth += _methods(objc, libc, cur, cls, name, 0)            # instance
            nmeth += _methods(objc, libc, cur, objc.object_getClass(cls), name, 1)  # class
        except Exception:  # noqa: BLE001
            continue
    conn.commit()
    return loaded, ncls, nmeth


def _methods(objc, libc, cur, cls, clsname: str, is_class: int) -> int:
    count = ctypes.c_uint(0)
    ml = objc.class_copyMethodList(cls, ctypes.byref(count))
    if not ml:
        return 0
    methods = ctypes.cast(ml, ctypes.POINTER(ctypes.c_void_p))
    n = 0
    for i in range(count.value):
        m = methods[i]
        sel = objc.sel_getName(objc.method_getName(m))
        enc = objc.method_getTypeEncoding(m)
        cur.execute(
            "INSERT OR IGNORE INTO rt_methods VALUES(?,?,?,?)",
            (clsname, sel.decode() if sel else None, is_class, enc.decode() if enc else None),
        )
        n += 1
    libc.free(ml)
    return n
