"""Produce the Windows icon from our vector logo."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from simulform.ui.style import icon

app = QApplication([])
Path("build").mkdir(exist_ok=True)
if not icon("logo").pixmap(96, 96).save("build/simulform.ico"):
    raise RuntimeError("Qt ICO writer missing")
