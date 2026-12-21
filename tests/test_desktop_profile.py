# SPDX-License-Identifier: Apache-2.0
"""The user token is always closed, including when environment lookup fails."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from desktop_profile import desktop_profile


class DesktopProfileTests(unittest.TestCase):
    def test_returns_access_token_environment_and_closes_token(self):
        token = Mock()
        profile = {'APPDATA': 'C:/Projects/profile'}
        with patch('win32security.OpenProcessToken', return_value=token), \
                patch('win32profile.CreateEnvironmentBlock', return_value=profile) as create:
            self.assertIs(desktop_profile(), profile)
        create.assert_called_once_with(token, False)
        token.Close.assert_called_once_with()

    def test_does_not_leak_token_when_environment_lookup_fails(self):
        token = Mock()
        with patch('win32security.OpenProcessToken', return_value=token), \
                patch('win32profile.CreateEnvironmentBlock', side_effect=OSError('unavailable')):
            with self.assertRaises(OSError):
                desktop_profile()
        token.Close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
