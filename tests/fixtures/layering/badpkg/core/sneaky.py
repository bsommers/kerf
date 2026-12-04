# Deliberate violation via dynamic import.
import importlib

QtGui = importlib.import_module("PySide6.QtGui")
