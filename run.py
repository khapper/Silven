"""Точка входа для сборки в exe (PyInstaller)."""
import sys

from silven.app import main

if __name__ == "__main__":
    sys.exit(main())
