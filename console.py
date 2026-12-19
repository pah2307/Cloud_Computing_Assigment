"""Keep Vietnamese console output readable on code pages such as 437 or 1258.

Windows consoles default to an OEM code page that cannot encode most
Vietnamese characters, so ``print`` of the demo messages raises
``UnicodeEncodeError`` and the run never starts. Switch the console and the
text streams to UTF-8 for the lifetime of the process (the previous code page
is restored on exit).
"""

import atexit
import sys

PREVIOUS_CODE_PAGE = None


def enable_utf8():
    """Switch the Windows console and stdout/stderr to UTF-8, once."""
    global PREVIOUS_CODE_PAGE
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            previous = kernel32.GetConsoleOutputCP()
            if previous and kernel32.SetConsoleOutputCP(65001):
                PREVIOUS_CODE_PAGE = previous
                atexit.register(_restore_code_page, previous)
        except (AttributeError, OSError):
            PREVIOUS_CODE_PAGE = None
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def _restore_code_page(code_page):
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(code_page)
    except (AttributeError, OSError):
        pass
