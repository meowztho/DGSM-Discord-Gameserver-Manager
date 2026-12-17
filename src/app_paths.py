"""Single owner for locating DGSM's runtime data root (source and frozen builds)."""
import os
import sys


def runtime_base_dir() -> str:
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates = (
            os.path.join(exe_dir, "src"),
            os.path.join(os.path.dirname(exe_dir), "src"),
            os.path.join(os.path.dirname(os.path.dirname(exe_dir)), "src"),
            os.path.join(os.getcwd(), "src"),
            exe_dir,
        )
        for candidate in candidates:
            if os.path.isdir(candidate):
                return os.path.abspath(candidate)
        return os.path.abspath(exe_dir)
    return os.path.dirname(os.path.abspath(__file__))
