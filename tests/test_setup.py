import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

from airpods_panel.system_setup import configured_text, multipoint_configured, DEVICE_ID
from airpods_panel import system_setup


class SetupTests(unittest.TestCase):
    def test_updates_only_the_general_section_and_is_idempotent(self):
        original = '# comment\n[General]\nName = Laptop\n#DeviceID = old\nDeviceID=usb:1234:5678:0000\n\n[LE]\nDeviceID=untouched\n'
        result = configured_text(original)
        self.assertIn('Name = Laptop\n#DeviceID = old\nDeviceID = ' + DEVICE_ID, result)
        self.assertIn('[LE]\nDeviceID=untouched', result)
        self.assertEqual(configured_text(result), result)

    def test_adds_missing_key_and_detects_configuration(self):
        for original in ('', '[General]', '[General]\nName=Laptop\n[LE]\n'):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'main.conf'
                path.write_text(original)
                self.assertFalse(multipoint_configured(path))
                path.write_text(configured_text(original))
                self.assertTrue(multipoint_configured(path))

    def test_service_failure_restores_the_original_file_and_keeps_its_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'main.conf'
            original = '[General]\nName = Laptop\n'
            path.write_text(original)
            path.chmod(0o640)
            failure = subprocess.CalledProcessError(1, ['systemctl'])
            with patch.object(system_setup, 'CONFIG', path), patch.object(system_setup.os, 'geteuid', return_value=0), \
                 patch.object(system_setup.subprocess, 'run', side_effect=[failure, None]) as service:
                with self.assertRaises(subprocess.CalledProcessError):
                    system_setup.enable()
            self.assertEqual(path.read_text(), original)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(path.with_name('main.conf.airpods-panel.bak').read_text(), original)
            self.assertEqual(service.call_count, 2)

    def test_repeated_setup_preserves_the_first_backup_and_does_not_restart_again(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'main.conf'
            original = '[General]\nName = Laptop\n'
            path.write_text(original)
            with patch.object(system_setup, 'CONFIG', path), patch.object(system_setup.os, 'geteuid', return_value=0), \
                 patch.object(system_setup.subprocess, 'run') as service:
                system_setup.enable()
                system_setup.enable()
            self.assertTrue(multipoint_configured(path))
            self.assertEqual(path.with_name('main.conf.airpods-panel.bak').read_text(), original)
            self.assertEqual(service.call_count, 1)
