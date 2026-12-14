"""Experimental, removable per-user Decky Loader for Steam Frame (ARM64)."""
import hashlib
import json
import re
import secrets
import framey_compatibility


def __getattr__(name):
    # Keep cold imports free of urllib.request/ssl/email unless release_binary is used.
    if name == "urllib":
        import urllib.request
        globals()["urllib"] = urllib
        return urllib
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _lazy(name):
    return globals()[name] if name in globals() else __getattr__(name)


REPO = "SteamDeckHomebrew/decky-loader"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
MAX_BINARY = 80 * 1024 * 1024
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:[-.][A-Za-z0-9.-]+)?\Z")


PLUGIN_SCAN = r'''
import os

def read_plugin_metadata(path):
    try:
        if isinstance(path, str):
            if os.path.islink(path) or not os.path.isfile(path) or os.stat(path).st_size > 16384:
                return None
            # The size snapshot cannot bound a file that grows before the read.
            with open(path, 'rb') as source: data = source.read(16385)
        else:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
                return None
            with path.open('rb') as source: data = source.read(16385)
        if len(data) > 16384: return None
        return json.loads(data.decode('utf-8'))
    except (OSError, ValueError): return None


def plugins(folder):
    found = []
    use_str = isinstance(folder, str)
    if (os.path.isdir(folder) and not os.path.islink(folder)) if use_str else (folder.is_dir() and not folder.is_symlink()):
        children = ([os.path.join(folder, name) for name in sorted(os.listdir(folder))]
                    if use_str else sorted(folder.iterdir()))
        for child in children:
            if (os.path.islink(child) or not os.path.isdir(child)) if use_str else (child.is_symlink() or not child.is_dir()):
                continue
            name = os.path.basename(child) if use_str else child.name
            info = os.path.join(child, 'plugin.json') if use_str else child / 'plugin.json'
            try:
                data = read_plugin_metadata(info)
                if not isinstance(data, dict): continue
                marker = os.path.join(child, '.frame-control-store.json') if use_str else child / '.frame-control-store.json'
                owned = read_plugin_metadata(marker)
                # Valid JSON can still be a list or scalar. A bad receipt
                # cannot claim ownership or abort the remaining inventory.
                if not isinstance(owned, dict): owned = {}
                # Names and receipt digests are RPC/event identities, not
                # presentation strings. Keep them exact; metadata reads above
                # already bound their size. Never turn a longer or non-string
                # digest into a valid-looking SHA-256 value.
                found.append({'folder': name, 'name': str(data.get('name', name)),
                              'author': str(data.get('author', ''))[:80],
                              'storeId': owned.get('storeId') if type(owned.get('storeId')) is int and owned['storeId']>0 else None,
                              'version': str(owned.get('version', ''))[:40],
                              'sha256': owned.get('sha256') if isinstance(owned.get('sha256'), str) else '',
                              'compatShims': [s[:100] for s in owned.get('compatShims', []) if isinstance(s, str)][:16]
                                  if isinstance(owned.get('compatShims'), list) else []})
            except (ValueError, OSError, UnicodeError): pass
    return found
'''


PLUGINS_PROBE = 'import json, os, sys\n' + PLUGIN_SCAN + r'''
_p = sys.modules.get('pathlib')
_home = os.fspath(_p.Path.home()) if _p is not None else os.path.expanduser('~')
print(json.dumps({'plugins':plugins(os.path.join(_home, '.local/share/frame-control/decky/plugins'))}))
'''


# The installed-panel view needs service state and receipts, not CEF/OS
# diagnostics. Keep it independent of those cold imports and network probes.
PANEL_STATUS_PROBE = 'import json, os, subprocess\n' + PLUGIN_SCAN + r'''
home = os.path.expanduser('~')
managed = os.path.join(home, '.local/share/frame-control/decky')
service = os.path.join(home, '.config/systemd/user/frame-control-decky.service')
release = os.path.join(managed, '.frame-control/receipt.json')
legacy = os.path.join(managed, 'settings/release.json')
try:
    receipt_path = release if os.path.exists(release) else legacy
    with open(receipt_path, encoding='utf-8') as stream:
        metadata = json.loads(stream.read())
    version = metadata.get('version') if isinstance(metadata, dict) and metadata.get('managedBy') == 'Frame Control' else None
except (OSError, ValueError): version = None
running = subprocess.run(['systemctl', '--user', 'is-active', 'frame-control-decky.service'],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2).returncode == 0
print(json.dumps({'managed':os.path.isfile(service) and version is not None,
    'running':running, 'version':version, 'plugins':plugins(os.path.join(managed, 'plugins'))}))
'''


PROBE = r'''
import http.client, json, os, pathlib, subprocess
''' + PLUGIN_SCAN + r'''
home = pathlib.Path.home()
managed = home / '.local/share/frame-control/decky'
service = home / '.config/systemd/user/frame-control-decky.service'
release = managed / '.frame-control/receipt.json'
legacy = managed / 'settings/release.json'
def active(name, user=False):
    cmd = ['systemctl'] + (['--user'] if user else []) + ['is-active', name]
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
os_release = {}
for line in pathlib.Path('/etc/os-release').read_text().splitlines():
    if '=' in line:
        k,v = line.split('=',1); os_release[k] = v.strip('"')
connection = http.client.HTTPConnection('127.0.0.1', 8080, timeout=2)
try:
    # This fixed loopback endpoint needs neither URL/proxy handling nor TLS.
    # Avoid their cold imports on the bounded remote status path.
    connection.request('GET', '/json/list')
    reply = connection.getresponse()
    if reply.status != 200: raise ValueError('CEF targets unavailable')
    targets = json.load(reply)
    cef = isinstance(targets, list) and any(
        isinstance(x, dict) and x.get('title') == 'SharedJSContext'
        and isinstance(x.get('url'), str) and 'steamloopback.host' in x['url']
        for x in targets)
except (OSError, ValueError, http.client.HTTPException): cef = False
finally: connection.close()
try:
    metadata = json.loads((release if release.exists() else legacy).read_text())
    version = metadata.get('version') if isinstance(metadata, dict) and metadata.get('managedBy') == 'Frame Control' else None
except (OSError, ValueError): version = None
print(json.dumps({'arch':os.uname().machine, 'frameOS':os_release.get('VERSION_ID'),
    'variant':os_release.get('VARIANT_ID'), 'build':os_release.get('BUILD_ID'), 'cef':cef,
    'managed':service.is_file() and version is not None, 'running':active('frame-control-decky.service', True),
    'version':version, 'upstreamInstall':pathlib.Path('/etc/systemd/system/plugin_loader.service').exists(),
    'plugins':plugins(managed/'plugins'), 'upstreamPlugins':plugins(home/'homebrew/plugins')}))
'''


APPLY = r'''
import fcntl, hashlib, json, os, pathlib, subprocess, sys
action, token, digest, version = sys.argv[1:]
home = pathlib.Path.home()
base = home / '.local/share/frame-control/decky'
service = home / '.config/systemd/user/frame-control-decky.service'
binary = base / 'PluginLoader'
receipt = base / '.frame-control/receipt.json'
legacy = base / 'settings/release.json'
stage = pathlib.Path('/tmp/frame-control-decky-' + token)
transaction_lock = None
def systemd(*args):
    p = subprocess.run(['systemctl','--user',*args], capture_output=True, text=True, timeout=20)
    if p.returncode: raise RuntimeError((p.stderr or p.stdout).strip() or 'systemd failed')
def release_metadata(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError): return {}
def owned():
    return release_metadata(receipt if receipt.exists() else legacy).get('managedBy') == 'Frame Control' and service.is_file()
try:
    # The desktop and headset servers are separate processes. Lock the shared
    # user-service transaction on the Frame before inspecting or changing it.
    base.parent.mkdir(parents=True, exist_ok=True)
    lock_path = base.parent / 'decky-transaction.lock'
    transaction_lock = os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+b')
    try: fcntl.flock(transaction_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: raise RuntimeError('Another Decky change is in progress; try again after it finishes')
    if action == 'remove':
        if not owned(): raise RuntimeError('No Frame Control managed Decky install to remove')
        systemd('disable','--now','frame-control-decky.service')
        service.unlink()
        systemd('daemon-reload')
        binary.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        if legacy.exists() and release_metadata(legacy).get('managedBy') == 'Frame Control': legacy.unlink()
        print(json.dumps({'message':'Removed Frame Control managed Decky service and binary. Plugin files were kept. Restart Steam or the headset to clear its menu.'}))
    else:
        if action not in ('install','update'): raise RuntimeError('Invalid Decky action')
        if (home/'homebrew/services/PluginLoader').exists() or pathlib.Path('/etc/systemd/system/plugin_loader.service').exists():
            raise RuntimeError('An upstream Decky installation exists; remove it with its own installer first')
        if action == 'update' and not owned(): raise RuntimeError('No Frame Control managed Decky install to update')
        if action == 'install' and (service.exists() or receipt.exists() or legacy.exists() or binary.exists()):
            raise RuntimeError('Decky files already exist at the managed path')
        data = stage.read_bytes()
        if len(data) > 80*1024*1024 or len(data) < 1024 or hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError('Decky binary digest or size did not match')
        if data[:4] != b'\x7fELF' or int.from_bytes(data[18:20], 'little') != 183:
            raise RuntimeError('Decky release is not an ARM64 Linux binary')
        base.mkdir(parents=True, exist_ok=True)
        (base/'plugins').mkdir(exist_ok=True)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        service.parent.mkdir(parents=True, exist_ok=True)
        old_binary = binary.read_bytes() if binary.exists() else None
        old_receipt = receipt.read_bytes() if receipt.exists() else legacy.read_bytes() if legacy.exists() else None
        old_service = service.read_bytes() if service.exists() else None
        if old_service: systemd('stop','frame-control-decky.service')
        try:
            next_binary = base / 'PluginLoader.next'
            next_binary.write_bytes(data)
            os.replace(next_binary, binary)
            binary.chmod(0o700)
            # The Frame's user-installed tools (including its Tailscale CLI)
            # live here, while the systemd user manager omits this directory.
            # Keep standard system paths for plugins that invoke OS tools.
            plugin_path = ':'.join((str(home / '.local/bin'), '/usr/local/sbin',
                                    '/usr/local/bin', '/usr/sbin', '/usr/bin',
                                    '/sbin', '/bin'))
            text = ('[Unit]\nDescription=Decky Loader (Frame Control experimental user install)\n'
              'After=default.target\n[Service]\nType=simple\nRestart=on-failure\n'
              # The packaged loader forwards SIGTERM to its Python child.
              # Signal its main process once; keep cgroup-wide final cleanup.
              'RestartSec=5\nKillMode=mixed\nExecStart='+str(binary)+'\n'
              'Environment=UNPRIVILEGED_PATH='+str(base)+'\n'
              'Environment=PRIVILEGED_PATH='+str(base)+'\n'
              'Environment=CHOWN_PLUGIN_PATH=0\nEnvironment=LIVE_RELOAD=0\n'
              'Environment=USE_CEF_CLOSE_WORKAROUND=0\nEnvironment=KEEP_SYSTEMD_SERVICE=1\n'
              'Environment=PATH='+plugin_path+'\n'
              '[Install]\nWantedBy=default.target\n')
            service.write_text(text)
            receipt.write_text(json.dumps({'managedBy':'Frame Control','version':version,'sha256':digest})+'\n')
            if legacy.exists() and release_metadata(legacy).get('managedBy') == 'Frame Control': legacy.unlink()
            systemd('daemon-reload')
            systemd('enable','--now','frame-control-decky.service')
            systemd('is-active','frame-control-decky.service')
        except Exception:
            (base/'PluginLoader.next').unlink(missing_ok=True)
            if old_binary is None: binary.unlink(missing_ok=True)
            else: binary.write_bytes(old_binary); binary.chmod(0o700)
            if old_receipt is None: receipt.unlink(missing_ok=True)
            else: receipt.write_bytes(old_receipt)
            if old_service is None: service.unlink(missing_ok=True)
            else: service.write_bytes(old_service)
            subprocess.run(['systemctl','--user','daemon-reload'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if old_service: subprocess.run(['systemctl','--user','start','frame-control-decky.service'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            raise
        print(json.dumps({'message':'Decky Loader '+version+' is running as a user service. The VR menu is experimental.'}))
finally:
    stage.unlink(missing_ok=True)
    if transaction_lock is not None: transaction_lock.close()
'''


def _parse_json_object(raw, label):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f'Invalid {label} response')
    return data


def plugin_status(ssh):
    """Fresh managed inventory for panel receipt checks; no OS/service/CEF probes."""
    return _parse_json_object(ssh('python3 -', stdin=PLUGINS_PROBE, timeout=15), 'Decky plugin status')


def status(ssh):
    return _with_compatibility(_parse_json_object(ssh('python3 -', stdin=PROBE, timeout=15), 'Decky status'))


def panel_status(ssh):
    """Fresh service/ownership/inventory state without OS or CEF diagnostics."""
    return _with_compatibility(_parse_json_object(ssh('python3 -', stdin=PANEL_STATUS_PROBE, timeout=15), 'Decky panel status'))


def _with_compatibility(result):
    if not isinstance(result, dict):
        raise ValueError('Invalid Decky status response')
    plugins = result.get('plugins', [])
    if not isinstance(plugins, list):
        raise ValueError('Invalid Decky plugin inventory')
    for plugin in plugins:
        if not isinstance(plugin, dict):
            raise ValueError('Invalid Decky plugin entry')
        plugin['compatibility'] = framey_compatibility.lookup(
            plugin.get('storeId'), plugin.get('sha256'), plugin.get('version'),
            installed_shims=plugin.get('compatShims', []))
    return result


def release_binary():
    urllib_request = _lazy('urllib').request
    request = urllib_request.Request(API, headers={'User-Agent': 'Frame-Control'})
    with urllib_request.urlopen(request, timeout=20) as response:
        if hasattr(response, 'geturl') and not str(response.geturl()).startswith('https://'):
            raise ValueError('Decky release metadata must use HTTPS')
        raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError('Decky release metadata response is too large')
        info = json.loads(raw.decode('utf-8'))
    if not isinstance(info, dict):
        raise ValueError('Invalid Decky release metadata')
    version = info.get('tag_name')
    if not isinstance(version, str) or not TAG.fullmatch(version):
        raise ValueError('Invalid Decky release version')
    assets = info.get('assets')
    if not isinstance(assets, list):
        raise ValueError('Decky release has no valid ARM64 asset')
    asset = next((a for a in assets if isinstance(a, dict) and a.get('name') == 'PluginLoader-arm64'), None)
    expected_url = f'https://github.com/{REPO}/releases/download/{version}/PluginLoader-arm64'
    if (not asset or asset.get('browser_download_url') != expected_url or
            type(asset.get('size')) is not int or not 1024 < asset['size'] <= MAX_BINARY):
        raise ValueError('Decky release has no valid ARM64 asset')
    digest = asset.get('digest', '')
    if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
        raise ValueError('Decky release has no published SHA-256 digest')
    expected_digest = digest[7:].lower()
    with urllib_request.urlopen(urllib_request.Request(expected_url, headers={'User-Agent': 'Frame-Control'}), timeout=45) as response:
        if hasattr(response, 'geturl') and not str(response.geturl()).startswith('https://'):
            raise ValueError('Decky download redirect must use HTTPS')
        data = response.read(MAX_BINARY + 1)
    if len(data) != asset['size'] or hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError('Decky download did not match its published digest')
    if data[:4] != b'\x7fELF' or int.from_bytes(data[18:20], 'little') != 183:
        raise ValueError('Decky download is not an ARM64 Linux binary')
    return version, expected_digest, data


def change(ssh, action):
    if not isinstance(action, str) or action not in ('install', 'update', 'remove'):
        raise ValueError('Invalid Decky action')
    current = status(ssh)
    if action == 'remove':
        if not current['managed']:
            raise ValueError('No Frame Control managed Decky install to remove')
        return json.loads(ssh('python3 - remove none none none', stdin=APPLY, timeout=45))
    if current['arch'] != 'aarch64' or current['variant'] != 'vr' or not current['cef']:
        raise ValueError('Decky needs a Steam Frame with an active Steam CEF debug page')
    if current['upstreamInstall']:
        raise ValueError('An upstream Decky installation exists; use its own installer')
    if action == 'install' and current['managed']:
        raise ValueError('Decky is already installed; use Update')
    if action == 'update' and not current['managed']:
        raise ValueError('Decky is not installed by Frame Control')
    version, digest, data = release_binary()
    token = secrets.token_hex(12)
    remote = '/tmp/frame-control-decky-' + token
    try:
        ssh('umask 077; cat > ' + remote, stdin=data, text=False, timeout=120)
        result = ssh(f'python3 - {action} {token} {digest} {version}', stdin=APPLY, timeout=50)
        return json.loads(result)
    finally:
        try: ssh('rm -f ' + remote, timeout=10)
        except Exception: pass
