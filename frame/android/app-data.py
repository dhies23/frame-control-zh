"""Private-data archives, run under podman unshare on the Frame. Stdlib only."""
import contextlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time

MAX_BYTES = 20 * 1024 ** 3
MAX_FILES = 100000
MAX_MANIFEST = 1024 * 1024
PKG_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$', re.ASCII)


@contextlib.contextmanager
def app_directory(components, *, parent=None, private=True):
    flags = os.O_RDONLY | os.O_DIRECTORY | (os.O_NOFOLLOW if private else 0)
    with contextlib.ExitStack() as stack:
        for component in components:
            parent = os.open(component, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent


def read_file(directory, name, *, private=True):
    flags = os.O_RDONLY | os.O_NONBLOCK | (os.O_NOFOLLOW if private else 0)
    if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=not private).st_mode):
        raise ValueError('Expected a regular app installation file')
    with os.fdopen(os.open(name, flags, dir_fd=directory), 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('App installation file changed')
        return source.read()


def installed_metadata(directory, package, expected=None):
    for marker in ('.frame-update-backup', 'update-recovery.json'):
        try:
            os.stat(marker, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError('Finish the pending app update or recovery first')
    text = read_file(directory, 'meta.json').decode('utf-8')
    record = json.loads(text)
    if not isinstance(record, dict) or record.get('package') != package:
        raise ValueError('Installed package does not match its folder')
    instance = record.get('instance')
    if isinstance(instance, str) and re.fullmatch('[0-9]+', instance):
        instance = int(instance)
    if type(instance) is not int or instance <= 0 or (expected is not None and instance != expected):
        raise ValueError('Installed app instance is invalid or has changed')
    launcher = read_file(directory, 'instance.id')
    canonical = str(instance).encode('ascii')
    if launcher not in (canonical, canonical + b'\n'):
        raise ValueError('Launcher instance does not match app metadata')
    return text


def metadata_records(private, package):
    records = []
    try:
        with app_directory((Path.home(), 'Applications', 'Android'), private=private) as root:
            for folder in [package] if package else sorted(os.listdir(root)):
                text = None
                try:
                    if stat.S_ISREG(os.stat(folder, dir_fd=root, follow_symlinks=False).st_mode):
                        continue
                    with app_directory((folder,), parent=root, private=private) as directory:
                        if private:
                            text = installed_metadata(directory, folder)
                        else:
                            text = read_file(directory, 'meta.json', private=False).decode('utf-8')
                except (OSError, ValueError, RecursionError):
                    pass
                records.append((folder, text))
    except FileNotFoundError:
        return []
    except OSError:
        raise ValueError('Cannot safely read Android app folders. Check the installation and retry') from None
    return records


@contextlib.contextmanager
def installation_guard(root, package, instance, *, copying=False):
    import fcntl
    components = (Path.home(), 'Applications', 'Android', package)

    def check(directory):
        with app_directory(components) as current:
            if not os.path.samestat(os.fstat(directory), os.fstat(current)) or root.resolve() != root.absolute():
                raise ValueError('App installation or data directory changed')
            installed_metadata(current, package, instance)

    with app_directory(components) as directory:
        fcntl.flock(directory, fcntl.LOCK_SH)
        check(directory)
        yield
        if copying:
            check(directory)


def _validate_target(package, instance):
    if not isinstance(package, str) or not PKG_RE.fullmatch(package):
        raise ValueError('invalid package name')
    if type(instance) is not int or instance < 0:
        raise ValueError('invalid instance id')


def inspect_archive(path, package, instance):
    _validate_target(package, instance)
    names, total, manifest = set(), 0, None
    with tarfile.open(path, 'r:gz') as archive:
        for member in archive:
            name = member.name
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith('/') or '..' in parts or
                    name != '/'.join(parts) or name in names or '\\' in name):
                raise ValueError('unsafe or duplicate archive path')
            if name == 'data' and not member.isdir():
                raise ValueError('data root must be a directory')
            names.add(name)
            if len(names) > MAX_FILES or not (member.isdir() or member.isfile()):
                raise ValueError('archive has too many files, links or special files')
            if member.uid < 0 or member.gid < 0 or member.uid > 65535 or member.gid > 65535:
                raise ValueError('archive owner outside Android user namespace')
            if member.size < 0:
                raise ValueError('archive member has negative size')
            total += member.size
            if total > MAX_BYTES:
                raise ValueError('archive exceeds 20 GiB')
            if name == 'manifest.json' and member.isfile() and member.size <= MAX_MANIFEST:
                with archive.extractfile(member) as manifest_fp:
                    manifest = json.load(manifest_fp)
            elif parts[0] != 'data':
                raise ValueError('unexpected archive member')
        if (not isinstance(manifest, dict) or
                type(manifest.get('format')) is not int or manifest.get('format') != 1 or
                manifest.get('package') != package or
                type(manifest.get('instance')) is not int or manifest.get('instance') != instance or
                'data' not in names):
            raise ValueError('backup does not match this package and instance')
    skipped = manifest.get('skipped_link_count', 0)
    if type(skipped) is not int or skipped < 0:
        raise ValueError('invalid skipped link count in backup manifest')
    return {'files': len(names) - 1, 'bytes': total, 'package': package, 'instance': instance,
            'skipped_links': skipped}


def backup(root, package, instance, output):
    import io
    _validate_target(package, instance)
    source = root / package
    if source.is_symlink() or not source.is_dir():
        raise ValueError('private app data does not exist or is a symlink')
    count, total, links, skipped = 0, 0, [], 0

    def checked(member):
        nonlocal count, total, skipped
        if member.issym():  # never followed or restored; listed in the manifest instead
            skipped += 1
            if len(links) < 1000:
                links.append({'path': member.name[:512], 'target': member.linkname[:256]})
            return None
        if member.islnk():  # a second name for a file already archived: store its content again
            if not member.name.startswith('data/'):
                raise ValueError('unexpected hardlink archive path')
            member.type, member.linkname = tarfile.REGTYPE, ''
            member.size = os.lstat(str(source / member.name[len('data/'):])).st_size
        count += 1
        total += member.size
        if not (member.isdir() or member.isfile()) or count > MAX_FILES or total > MAX_BYTES:
            raise ValueError('private data contains special files or exceeds backup limits')
        return member

    with tarfile.open(fileobj=output, mode='w|gz', dereference=False) as archive:
        archive.add(str(source), arcname='data', filter=checked)
        # Written last so that it can list what was skipped.
        manifest = json.dumps({'format': 1, 'package': package, 'instance': instance,
                               'skipped_links': links, 'skipped_link_count': skipped}).encode()
        member = tarfile.TarInfo('manifest.json')
        member.size, member.mode = len(manifest), 0o600
        archive.addfile(member, io.BytesIO(manifest))


def restore(root, package, instance, input_stream, *, commit_guard=None):
    _validate_target(package, instance)
    source = root / package
    if source.is_symlink() or not source.is_dir():
        raise ValueError('private app data does not exist or is a symlink')
    with tempfile.TemporaryDirectory(prefix='.frame-restore-', dir=str(root)) as work:
        work = Path(work)
        archive_path = work / 'backup.tar.gz'
        with archive_path.open('wb') as output:
            size = 0
            while True:
                chunk = input_stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError('compressed backup exceeds 20 GiB')
                output.write(chunk)
        result = inspect_archive(archive_path, package, instance)
        stage = work / 'stage'
        stage.mkdir(mode=0o700)
        with tarfile.open(archive_path, 'r:gz') as archive:
            directories = []
            for member in archive:
                if member.name == 'manifest.json':
                    continue
                target = stage / member.name
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    directories.append((target, member))
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as src, target.open('xb') as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    apply_metadata(target, member)
            for target, member in reversed(directories):
                apply_metadata(target, member)
        with package_lock(root, package), commit_guard or contextlib.nullcontext():
            if source.is_symlink() or not source.is_dir():
                raise ValueError('private app data does not exist or is a symlink')
            previous = root / ('.' + package + '.before-restore-' + str(time.time_ns()))
            source.rename(previous)
            try:
                (stage / 'data').rename(source)
            except BaseException:
                previous.rename(source)
                raise
            # Keep only the newest pre-restore copy of this package's data.
            for old in root.glob('.' + package + '.before-restore-*'):
                if old != previous and not old.is_symlink():
                    shutil.rmtree(str(old), ignore_errors=True)
        result['previous'] = str(previous)
        return result


@contextlib.contextmanager
def package_lock(root, package):
    import fcntl
    fd = os.open(str(root / ('.' + package + '.restore.lock')), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # releases the lock


def apply_metadata(path, member):
    os.chown(str(path), member.uid, member.gid)
    os.chmod(str(path), member.mode & 0o777)
    os.utime(str(path), (member.mtime, member.mtime))


def main():
    action, package, instance_arg = sys.argv[1:]
    if action == 'metadata':
        if package and not PKG_RE.fullmatch(package):
            raise ValueError('invalid package name')
        print(json.dumps(metadata_records(instance_arg != 'library', package)))
        return
    if not re.fullmatch(r'[0-9]+', instance_arg):
        raise ValueError('invalid instance id')
    instance = int(instance_arg)
    _validate_target(package, instance)
    root = Path.home() / '.local/share/Steam/steamapps/compatdata' / str(instance) / 'internal'
    if root.is_symlink() or root.resolve() != root.absolute():
        raise ValueError('private-data directory traverses a symlink')
    if action == 'backup':
        with installation_guard(root, package, instance, copying=True):
            backup(root, package, instance, sys.stdout.buffer)
    elif action == 'restore':
        guard = installation_guard(root, package, instance)
        print(json.dumps(restore(root, package, instance, sys.stdin.buffer, commit_guard=guard)))
    else:
        raise ValueError('unknown app-data action')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RecursionError, tarfile.TarError) as error:
        sys.exit(str(error))
