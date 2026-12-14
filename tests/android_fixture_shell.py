"""Run the Android update and artwork fixtures with the host's sh and file tools."""
import sys


def fixture_command(command):
    """Only these single-writer fixtures can substitute a directory check for Linux flock."""
    if sys.platform not in ('darwin', 'win32'):
        return command

    app = 'Applications/Android/org.test.app'
    command = command.replace(f'exec 9< {app}; flock -x 9;', f'test -d {app};')
    command = command.replace(f'flock -x {app} mv {app}/meta.json.tmp {app}/meta.json',
                              f'test -d {app} && mv {app}/meta.json.tmp {app}/meta.json')
    if sys.platform == 'darwin':
        if command.startswith(f'mv -T {app}/.install-'):
            command = (f'test ! -d {app}/app.apk && test ! -d {app}/launch.sh && ' +
                       command.replace('mv -T ', 'mv '))
    return command
