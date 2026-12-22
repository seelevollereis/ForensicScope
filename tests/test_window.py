import unittest

from PySide6.QtWidgets import QApplication

from src.main import MainWindow


class WindowTest(unittest.TestCase):
    def test_main_window(self) -> None:
        app = QApplication.instance() or QApplication(
            ["test_window", "-platform", "offscreen"]
        )
        window = MainWindow()
        try:
            window.show()
            app.processEvents()
            self.assertEqual(window.windowTitle(), "ForensicScope")
            self.assertTrue(window.isVisible())
            self.assertLess(window.minimumWidth(), window.maximumWidth())
            self.assertLess(window.minimumHeight(), window.maximumHeight())
        finally:
            window.close()
            app.processEvents()
        self.assertFalse(window.isVisible())
