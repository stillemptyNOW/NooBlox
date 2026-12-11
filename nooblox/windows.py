import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath

from PIL import Image, ImageGrab, ImageStat


user = ctypes.WinDLL("user32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
user.GetForegroundWindow.restype = wintypes.HWND
user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user.GetAncestor.restype = wintypes.HWND
user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT]
user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel.OpenProcess.restype = wintypes.HANDLE
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]

OCR_SCRIPTS = {
    "Латиница": ("en", "PP-OCRv6"),
    "Кириллица": ("cyrillic", "PP-OCRv5"),
    "Китайский / японский": ("ch", "PP-OCRv6"),
    "Корейский": ("korean", "PP-OCRv5"),
    "Арабский": ("arabic", "PP-OCRv5"),
}


def use_physical_pixels():
    if not user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        user.SetProcessDPIAware()


def roblox_window():
    hwnd = user.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel.OpenProcess(0x1000, False, pid.value)  # QueryLimitedInformation
    if not process:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return None
        if PureWindowsPath(buffer.value).name.lower() != "robloxplayerbeta.exe":
            return None
    finally:
        kernel.CloseHandle(process)
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if not user.GetClientRect(hwnd, ctypes.byref(rect)) or not user.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    if rect.right < 64 or rect.bottom < 64:
        return None
    return hwnd, (origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom)


def crop_bounds(bounds, region):
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    x1, y1, x2, y2 = region
    return left + round(width * x1), top + round(height * y1), left + round(width * x2), top + round(height * y2)


def capture(window, region):
    if not window or roblox_window() != window:
        return None
    box = crop_bounds(window[1], region)
    # GDI omits layered windows, including our transparent translation overlay.
    screenshot = ImageGrab.grab(bbox=box, all_screens=True, include_layered_windows=False)
    if roblox_window() != window:
        return None
    return screenshot, box


def position_window(widget, bounds, overlay=False):
    widget.update_idletasks()
    hwnd = user.GetAncestor(widget.winfo_id(), 2) or widget.winfo_id()
    x, y, right, bottom = bounds
    if overlay:
        ex_style = user.GetWindowLongW(hwnd, -20)
        # WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE
        user.SetWindowLongW(hwnd, -20, ex_style | 0x20 | 0x80000 | 0x80 | 0x08000000)
    user.SetWindowPos(hwnd, -1, x, y, right - x, bottom - y, 0x0010)


class ScreenReader:
    def __init__(self):
        self.engines = {}

    def read(self, image, script, *, stats=False):
        import numpy as np
        from rapidocr import ModelType, OCRVersion, RapidOCR

        if script not in self.engines:
            language, version = OCR_SCRIPTS[script]
            self.engines[script] = RapidOCR(params={
                "Global.log_level": "error",
                "Global.use_cls": False,
                "Global.min_height": 16,
                "Global.text_score": 0.55,
                "Global.max_side_len": 2200,
                "Rec.lang_type": language,
                "Rec.ocr_version": OCRVersion(version),
                "Rec.model_type": ModelType("small" if version == "PP-OCRv6" else "mobile"),
                "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            })
        scale = 2 if stats or image.width < 950 else min(1.0, 2200 / max(image.size))
        working = image.resize((round(image.width * scale), round(image.height * scale)),
                               Image.Resampling.BICUBIC) if scale != 1 else image
        result = self.engines[script](np.asarray(working.convert("RGB"))[:, :, ::-1].copy(), use_cls=False)
        if result.txts is None or result.boxes is None:
            return []
        lines = []
        for text, points in zip(result.txts, result.boxes):
            xs, ys = points[:, 0], points[:, 1]
            x1, y1 = max(0, round(min(xs) / scale)), max(0, round(min(ys) / scale))
            x2, y2 = min(image.width, round(max(xs) / scale)), min(image.height, round(max(ys) / scale))
            if x2 <= x1 or y2 <= y1 or not text.strip():
                continue
            edge = image.crop((x1, max(0, y1 - 4), x2, max(1, y1)))
            rgb = tuple(round(value) for value in ImageStat.Stat(edge).median[:3])
            lines.append((text.strip(), (x1, y1, x2, y2), rgb))
        return lines
