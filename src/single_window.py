"""Keep one TwinSync GUI per Windows session. The SSH worker never takes this mutex."""

import ctypes
import time
from ctypes import wintypes as w

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
user = ctypes.WinDLL("user32", use_last_error=True)


def api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


create_mutex = api(kernel, "CreateMutexW", w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
wait = api(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
close = api(kernel, "CloseHandle", w.BOOL, w.HANDLE)
find = api(user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
visible = api(user, "IsWindowVisible", w.BOOL, w.HWND)
minimized = api(user, "IsIconic", w.BOOL, w.HWND)
show = api(user, "ShowWindowAsync", w.BOOL, w.HWND, ctypes.c_int)
foreground = api(user, "SetForegroundWindow", w.BOOL, w.HWND)
popup = api(user, "GetLastActivePopup", w.HWND, w.HWND)
window_pid = api(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
allow_focus = api(user, "AllowSetForegroundWindow", w.BOOL, w.DWORD)


def raise_existing(hwnd):
    pid = w.DWORD()
    window_pid(hwnd, ctypes.byref(pid))
    if pid.value:
        allow_focus(pid.value)
    if minimized(hwnd):
        show(hwnd, 9)  # SW_RESTORE preserves a previously maximized window.
        for _ in range(50):
            if not minimized(hwnd):
                break
            time.sleep(0.02)
    dialog = popup(hwnd)
    target = dialog if dialog and visible(dialog) else hwnd
    if minimized(target):
        show(target, 9)
    foreground(target)


def acquire(title, name=r"Local\TwinSync.Desktop.GUI"):
    """The first GUI keeps the handle until process exit, including while starting."""
    mutex = create_mutex(None, True, name)
    error = ctypes.get_last_error()
    if not mutex:
        raise ctypes.WinError(error)
    if error != 183:  # ERROR_ALREADY_EXISTS
        return mutex
    # A rapid second launch can arrive before the first window has been created.
    for _ in range(160):
        state = wait(mutex, 50)
        if state in (0, 0x80):  # acquired, or the previous owner exited
            return mutex
        if state != 258:
            close(mutex)
            raise ctypes.WinError(ctypes.get_last_error())
        hwnd = find(None, title)
        if hwnd and visible(hwnd):
            raise_existing(hwnd)
            break
    close(mutex)
    return None
