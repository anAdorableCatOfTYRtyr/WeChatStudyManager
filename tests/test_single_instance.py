import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication

from ui.single_instance import activation_listener


class SingleInstanceTests(unittest.TestCase):
    def test_second_process_activates_existing_owner(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temporary:
            lock_path = Path(temporary) / "desktop.lock"
            request = lock_path.with_suffix(".activate")
            lock = QLockFile(str(lock_path))
            self.assertTrue(lock.tryLock(0))
            activations = []
            listener = activation_listener(request, lambda: activations.append(True), app)
            script = """
import sys
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QLockFile
from ui.single_instance import acquire_or_activate

app = QCoreApplication([])
lock_path = Path(sys.argv[1])
lock = QLockFile(str(lock_path))
raise SystemExit(1 if acquire_or_activate(lock, lock_path.with_suffix(".activate")) else 0)
"""
            try:
                project = Path(__file__).resolve().parents[1]
                with subprocess.Popen(
                    [sys.executable, "-B", "-c", script, str(lock_path)], cwd=project,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                ) as launcher:
                    deadline = time.monotonic() + 8
                    while launcher.poll() is None and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.01)
                    if launcher.poll() is None:
                        launcher.kill()
                    _, error = launcher.communicate(timeout=5)
                    self.assertEqual(launcher.returncode, 0, error.decode("utf-8", errors="replace"))
                self.assertEqual(activations, [True])
                self.assertFalse(request.exists())
                self.assertFalse(QLockFile(str(lock_path)).tryLock(0))
            finally:
                listener.stop()
                lock.unlock()
