"""Every name the single-file app imported at the top (also the ones the app itself no longer uses).

Custom tool files (~/.config/dasma/tools/*.py, and tools written by an AI) are run in a namespace that
must contain everything the single-file app had, because the AI prompt promises names like Path, os,
QColor, QLabel … without an import. tools/registry.py builds that namespace from this module plus the
globals of every dasma module.
Send this file for: "a custom tool cannot find a name that used to work".
"""
# ruff: noqa: F401
from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import random
import tempfile
import threading
import time
from functools import lru_cache
from hashlib import md5
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from PyQt6.QtCore import (
    qInstallMessageHandler,
    QAbstractTableModel, QByteArray, QCollator, QDateTime, QDir, QElapsedTimer, QEvent,
    QFileInfo, QLocale,
    QMarginsF, QMimeData, QMimeDatabase, QModelIndex, QObject, QPoint, QPointF, QRect,
    QRectF, QRunnable, QSettings, QSize, QSortFilterProxyModel, QStandardPaths,
    QSizeF, QStorageInfo, Qt, QThreadPool, QTimer, QUrl, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QColor, QDesktopServices, QFileSystemModel, QFont, QFontMetrics,
    QGuiApplication, QIcon, QImageReader, QKeySequence, QPainter, QPainterPath,
    QPalette, QPen, QPixmap, QTextLayout, QTextOption, QImage, QCursor, QImageWriter, QPageLayout,
    QPageSize, QPdfWriter, QTransform, QLinearGradient, QBrush, QRadialGradient, QDrag,
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QComboBox, QDialog,
    QFileDialog, QFileIconProvider, QProgressBar, QProgressDialog, QPushButton,
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListView,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit,
    QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget,
    QStyledItemDelegate, QStyle, QTreeView, QVBoxLayout, QWidget, QInputDialog, QMessageBox, QToolTip, QAbstractScrollArea,
)
