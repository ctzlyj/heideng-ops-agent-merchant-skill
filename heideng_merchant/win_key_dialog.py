"""Native masked input for Windows runtimes shipped without Tk. No shell or IPC."""
import ctypes
from ctypes import wintypes as w
from struct import pack
import time

_OK, _CANCEL, _FIELD, _NOTICE = 1, 2, 101, 102
_WM_INIT, _WM_COMMAND, _WM_CLOSE, _WM_TIMER = 0x110, 0x111, 0x10, 0x113
_LIMIT = 8192


def _template():
    # DLGTEMPLATE with a modal frame, caption, system menu and DS_SETFONT.
    def wide(text):
        return (text + '\0').encode('utf-16-le')

    data = bytearray(pack('<IIHhhhhHH', 0x80c808c0, 0x00000008, 5, 0, 0, 284, 110, 0, 0))
    data += wide('黑灯生图 · 安全输入') + pack('<H', 9) + wide('Microsoft YaHei UI')

    def control(kind, ident, style, x, y, width, height, text, ex=0):
        data.extend(b'\0' * (-len(data) % 4))
        data.extend(pack('<IIhhhhHHH', 0x50000000 | style, ex, x, y, width, height,
                         ident, 0xffff, kind))
        data.extend(wide(text) + b'\0\0')

    control(0x82, 100, 0, 10, 9, 265, 24,
            '输入商家自己的 LTS4AI API Key。提交后会尝试保存到本机系统安全存储。')
    # ES_PASSWORD | ES_AUTOHSCROLL | WS_TABSTOP, WS_EX_CLIENTEDGE
    control(0x81, _FIELD, 0x100a0, 10, 36, 264, 17, '', 0x200)
    control(0x82, _NOTICE, 0, 10, 57, 264, 20, '请勿在聊天里发送密钥。')
    control(0x80, _CANCEL, 0x10001, 146, 82, 56, 18, '取消')
    control(0x80, _OK, 0x10000, 207, 82, 67, 18, '确认使用')
    return bytes(data)


def prompt_windows(timeout=300, on_visible=None):
    user = ctypes.WinDLL('user32', use_last_error=True)
    intptr, uintptr = ctypes.c_ssize_t, ctypes.c_size_t
    proc = ctypes.WINFUNCTYPE(intptr, w.HWND, w.UINT, uintptr, intptr)

    def api(name, restype, *args):
        fn = getattr(user, name)
        fn.argtypes, fn.restype = args, restype
        return fn

    modal = api('DialogBoxIndirectParamW', intptr, w.HINSTANCE, ctypes.c_void_p, w.HWND, proc, intptr)
    end = api('EndDialog', w.BOOL, w.HWND, intptr)
    timer = api('SetTimer', uintptr, w.HWND, uintptr, w.UINT, ctypes.c_void_p)
    item = api('GetDlgItem', w.HWND, w.HWND, ctypes.c_int)
    focus = api('SetFocus', w.HWND, w.HWND)
    show = api('ShowWindow', w.BOOL, w.HWND, ctypes.c_int)
    visible = api('IsWindowVisible', w.BOOL, w.HWND)
    send = api('SendDlgItemMessageW', intptr, w.HWND, ctypes.c_int, w.UINT, uintptr, intptr)
    get_text = api('GetDlgItemTextW', w.UINT, w.HWND, ctypes.c_int, w.LPWSTR, ctypes.c_int)
    set_text = api('SetDlgItemTextW', w.BOOL, w.HWND, ctypes.c_int, w.LPCWSTR)
    result = None
    deadline = time.monotonic() + timeout
    if timeout <= 0:
        return None, False

    def close(hwnd, code):
        set_text(hwnd, _FIELD, '')
        end(hwnd, code)
        return 1

    @proc
    def handle(hwnd, msg, wp, lp):
        nonlocal result
        try:
            if msg == _WM_INIT:
                # An extra character lets us reject rather than accept a truncated key.
                send(hwnd, _FIELD, 0x00c5, _LIMIT + 1, 0)
                if not timer(hwnd, 1, max(1, int(timeout * 1000)), None):
                    return close(hwnd, -1)
                show(hwnd, 5)
                focus(item(hwnd, _FIELD))
                if not visible(hwnd):
                    return close(hwnd, -1)
                if on_visible:
                    on_visible()
                return 0
            if msg == _WM_CLOSE or (msg == _WM_TIMER and wp == 1):
                return close(hwnd, _CANCEL)
            if msg == _WM_COMMAND and wp == _CANCEL:
                return close(hwnd, _CANCEL)
            if msg == _WM_COMMAND and wp == _OK:
                if time.monotonic() >= deadline:
                    return close(hwnd, _CANCEL)
                buf = ctypes.create_unicode_buffer(_LIMIT + 2)
                try:
                    n = get_text(hwnd, _FIELD, buf, len(buf))
                    value = buf.value.strip()
                    if not value or n > _LIMIT or len(value.encode('utf8')) > _LIMIT:
                        set_text(hwnd, _NOTICE, '请输入有效的密钥。')
                        return 1
                    result = value
                    return close(hwnd, _OK)
                finally:
                    ctypes.memset(ctypes.addressof(buf), 0, ctypes.sizeof(buf))
        except Exception:
            return close(hwnd, -1)
        return 0

    template = ctypes.create_string_buffer(_template())
    code = modal(None, template, None, handle, 0)
    if code == _CANCEL:
        return None, False
    if code != _OK or not result:
        raise RuntimeError('native-password-window-unavailable')
    return result, True
