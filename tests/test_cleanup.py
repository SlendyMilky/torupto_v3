import os
import shutil
import sys
import tempfile
import time
import types
import unittest


def _install_apscheduler_stub():
    apscheduler_module = types.ModuleType("apscheduler")
    triggers_module = types.ModuleType("apscheduler.triggers")
    interval_module = types.ModuleType("apscheduler.triggers.interval")

    class IntervalTrigger:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    interval_module.IntervalTrigger = IntervalTrigger
    sys.modules.setdefault("apscheduler", apscheduler_module)
    sys.modules.setdefault("apscheduler.triggers", triggers_module)
    sys.modules.setdefault("apscheduler.triggers.interval", interval_module)


_install_apscheduler_stub()
from modules import cleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp_root = tempfile.mkdtemp(prefix="cleanup-test-")
        self.original_download_directory = cleanup.download_directory
        self.original_get_active_dirs = cleanup.get_active_job_dirs
        cleanup.download_directory = self.temp_root

    def tearDown(self):
        cleanup.download_directory = self.original_download_directory
        cleanup.get_active_job_dirs = self.original_get_active_dirs
        shutil.rmtree(self.temp_root, ignore_errors=True)

    def test_cleanup_keeps_active_job_directory(self):
        active_dir = os.path.join(self.temp_root, "active-job")
        old_dir = os.path.join(self.temp_root, "old-job")
        os.makedirs(active_dir, exist_ok=True)
        os.makedirs(old_dir, exist_ok=True)

        old_file = os.path.join(old_dir, "old.txt")
        active_file = os.path.join(active_dir, "active.txt")
        with open(old_file, "w", encoding="utf-8") as file_obj:
            file_obj.write("old")
        with open(active_file, "w", encoding="utf-8") as file_obj:
            file_obj.write("active")

        old_time = time.time() - (31 * 60)
        os.utime(old_file, (old_time, old_time))
        os.utime(old_dir, (old_time, old_time))
        os.utime(active_file, (old_time, old_time))
        os.utime(active_dir, (old_time, old_time))

        cleanup.get_active_job_dirs = lambda: {active_dir}
        cleanup.cleanup()

        self.assertTrue(os.path.exists(active_file))
        self.assertFalse(os.path.exists(old_file))
