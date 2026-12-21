# SPDX-License-Identifier: Apache-2.0
"""Read the current Windows token environment, not isolated engine variables."""


def desktop_profile():
    import win32api
    import win32profile
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(),
        win32security.TOKEN_QUERY | win32security.TOKEN_DUPLICATE,
    )
    try:
        return win32profile.CreateEnvironmentBlock(token, False)
    finally:
        token.Close()
