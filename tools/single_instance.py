import ctypes

_ERROR_ALREADY_EXISTS = 183
_mutex_handle = None


def acquire_single_instance(name: str = "Local\\JARVIS_AI_Assistant_SingleInstance") -> bool:
    """Acquire a Windows named mutex. Returns False if another instance is already running."""
    global _mutex_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True  # Fail open only if Windows refuses mutex creation
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle  # Keep alive for process lifetime
    return True