import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linuxio.applications import list_desktop_applications


class DesktopApplicationDiscoveryTests(unittest.TestCase):
    def test_lists_visible_apps_and_expands_desktop_entry_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            data_home = Path(temp) / 'data'
            apps_dir = data_home / 'applications'
            apps_dir.mkdir(parents=True)
            (apps_dir / 'sample.desktop').write_text(
                '[Desktop Entry]\n'
                'Type=Application\n'
                'Name=Sample App\n'
                'Comment=Testing launcher\n'
                'Exec=/usr/bin/sample --name=%c --file=%k %U --literal=%% %i\n'
                'Icon=sample-icon\n',
                encoding='utf-8',
            )
            (apps_dir / 'hidden.desktop').write_text(
                '[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\nExec=hidden\n',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {
                'XDG_DATA_HOME': str(data_home),
                'XDG_DATA_DIRS': str(Path(temp) / 'system'),
            }, clear=False):
                apps = list_desktop_applications()

        self.assertEqual([app.name for app in apps], ['Sample App'])
        self.assertEqual(apps[0].command[:3], ('/usr/bin/sample', '--name=Sample App', f'--file={apps_dir / "sample.desktop"}'))
        self.assertIn('--literal=%', apps[0].command)
        self.assertEqual(apps[0].command[-2:], ('--icon', 'sample-icon'))
        self.assertIn('Sample App', apps[0].command_text)

    def test_user_hidden_entry_overrides_system_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            user_apps = root / 'user' / 'applications'
            system_apps = root / 'system' / 'applications'
            user_apps.mkdir(parents=True)
            system_apps.mkdir(parents=True)
            (user_apps / 'same.desktop').write_text(
                '[Desktop Entry]\nType=Application\nName=Same\nHidden=true\nExec=app\n',
                encoding='utf-8',
            )
            (system_apps / 'same.desktop').write_text(
                '[Desktop Entry]\nType=Application\nName=Same\nExec=app\n',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {
                'XDG_DATA_HOME': str(root / 'user'),
                'XDG_DATA_DIRS': str(root / 'system'),
            }, clear=False):
                apps = list_desktop_applications()
        self.assertEqual(apps, [])


if __name__ == '__main__':
    unittest.main()
