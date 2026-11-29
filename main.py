"""
PyTinyTask - Macro Recorder and Player for Linux (Wayland / KDE Plasma)
Main entry point
"""

import logging
import os
import sys

# numpy's OpenBLAS reserves a work buffer per CPU thread when it loads (about
# 360 MB of commit on a 12-thread CPU). PyTinyTask does no heavy matrix math
# (OpenCV matches images with its own threads), so one BLAS thread is enough.
# Must be set before numpy or cv2 is imported.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

# Ensure working directory is writable (use XDG_DATA_HOME/pytinytask inside AppImage/read-only bundles)
_APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_runtime_workdir() -> str:
    override = os.environ.get("PYTINYTASK_DATA_DIR")
    if override:
        # Must be absolute before os.chdir() below, otherwise a relative value
        # like "data" would resolve against the original CWD for makedirs but
        # export a still-relative path afterwards.
        override = os.path.abspath(override)
        os.makedirs(override, exist_ok=True)
        return override
    if os.environ.get("APPIMAGE") or not os.access(_APP_DIR, os.W_OK):
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        data_dir = os.path.join(data_home, "pytinytask")
        os.makedirs(data_dir, exist_ok=True)
        return data_dir
    return _APP_DIR


_DATA_DIR = _resolve_runtime_workdir()
os.chdir(_DATA_DIR)

# Export both directories so every module can distinguish between
# bundled (read-only) app files and user-writable data files.
os.environ["PYTINYTASK_APP_DIR"] = _APP_DIR
os.environ["PYTINYTASK_DATA_DIR"] = _DATA_DIR

# Setup basic logging (only configure root logger once)
_root_logger = logging.getLogger()
if not _root_logger.handlers:
    _root_logger.setLevel(logging.INFO)
    _formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

    _file_handler = logging.FileHandler('pytinytask.log', encoding='utf-8')
    _file_handler.setFormatter(_formatter)
    _root_logger.addHandler(_file_handler)

    _stream_handler = logging.StreamHandler()
    _stream_handler.setFormatter(_formatter)
    _root_logger.addHandler(_stream_handler)

    _CRASH_FILE = None

    def _enable_crash_log(log_path):
        """Keep fatal errors that bypass logging (segfaults, aborts, Fatal Python error)."""
        global _CRASH_FILE
        import faulthandler
        crash_path = os.path.abspath(os.path.splitext(log_path)[0] + "-crash.log")
        try:
            _CRASH_FILE = open(crash_path, "a", encoding="utf-8", buffering=1)
        except OSError:
            return
        faulthandler.enable(file=_CRASH_FILE, all_threads=True)

    _enable_crash_log('pytinytask.log')

logger = logging.getLogger(__name__)


def _check_display() -> bool:
    """Tk needs an X display; on Wayland that is XWayland (enabled by default on KDE)."""
    if os.environ.get("DISPLAY"):
        return True
    sys.stderr.write(
        "No DISPLAY found. PyTinyTask's window runs through XWayland, which is normally started "
        "automatically by KDE Plasma. Start it from a graphical session (not over SSH).\n"
    )
    return False


def main():
    """Initialize and run PyTinyTask"""
    if "--doctor" in sys.argv:
        from linuxio.doctor import main as doctor_main
        sys.exit(doctor_main([a for a in sys.argv[1:] if a != "--doctor"]))

    if not _check_display():
        sys.exit(1)

    from ui import ModernTinyTask

    try:
        logger.info("Starting PyTinyTask")
        app = ModernTinyTask()
        app.mainloop()
    except Exception as e:
        logger.critical(f"Fatal error: {e}", exc_info=True)
        raise


if __name__ == "__main__":
    main()
