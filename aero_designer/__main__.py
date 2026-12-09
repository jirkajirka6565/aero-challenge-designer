import os
import sys

os.environ.setdefault("QT_API", "pyside6")

from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from .mainwindow import APP_NAME, MainWindow
from .theme import stylesheet


def main():
    if sys.platform == "win32":                 # vlastní ikona na hlavním panelu (ne ikona Pythonu)
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SkodaAeroChallenge.Designer")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "app.ico")
    if os.path.isfile(ico):
        app.setWindowIcon(QIcon(ico))
    app.setStyle("Fusion")
    f = QFont("Segoe UI")
    f.setPointSizeF(9)
    app.setFont(f)
    app.setStyleSheet(stylesheet())
    from . import updater
    try:
        if updater.startup(app):            # nahrála se nová verze z GitHubu -> spustit ji
            updater.restart()
            sys.exit(0)
    except Exception:  # noqa: BLE001  – aktualizace nesmí zablokovat spuštění
        import traceback
        traceback.print_exc()
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
