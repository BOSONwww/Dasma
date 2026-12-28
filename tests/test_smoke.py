"""Smoke tests: the package imports, reports its version, and core logic works."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_version():
    import dasma
    assert dasma.__version__ == "1.0.1"


def test_app_id():
    from dasma.config import APP_ID
    assert APP_ID == "dasma"


def test_core_imports():
    from dasma.core import archives, fileops, formatting, ipc  # noqa: F401


def test_formatting():
    from dasma.core.formatting import human_size
    assert human_size(0)
    assert human_size(1536)
