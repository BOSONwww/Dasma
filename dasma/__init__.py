"""Dasma — a fast, Material You file manager for Arch Linux.

See README.md for what it does and how to install it.
"""

__version__ = "1.0.1"

# The Qt environment variables in config.py must be set before Qt is used, so config is always imported first.
from dasma import config  # noqa: F401,E402
