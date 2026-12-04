# Deliberate layering violation: a core module importing Qt (used by SEC-02 to prove the guard fires).
from PySide6 import QtCore  # noqa: F401
