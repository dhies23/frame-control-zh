// Own one Python relay. Async preparation can be cancelled before a process exists.
const net = require('net');

const ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const KEY_ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const SSH_HOSTNAME = /^[A-Za-z0-9:][A-Za-z0-9.:-]{0,252}(?:%%[A-Za-z0-9._-]{1,32})?$/;
const ALLOWED_SSH_OPTIONS = Object.freeze({
  hostname: 'HostName',
  userknownhostsfile: 'UserKnownHostsFile',
  hostkeyalias: 'HostKeyAlias',
  port: 'Port',
  user: 'User',
  stricthostkeychecking: 'StrictHostKeyChecking',
  hashknownhosts: 'HashKnownHosts',
});
const FORBIDDEN_KNOWN_HOSTS = new Set(['none', '/dev/null', 'nul', 'nul:', '//./nul']);
const BAD_PATH_CHARS = /[\s\x00-\x1f\x7f%"'`;|&$<>]/;

function validateSshPort(raw) {
  if (typeof raw === 'number') {
    if (!Number.isInteger(raw) || raw < 1 || raw > 65535) throw new Error(`SSH 端口无效： ${raw}`);
    return raw;
  }
  if (typeof raw !== 'string' || !/^[0-9]{1,5}$/.test(raw)) throw new Error(`SSH 端口无效： ${raw}`);
  const port = Number(raw);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(`SSH 端口无效： ${raw}`);
  return port;
}

function validateSshHostname(value) {
  if (typeof value !== 'string' || !SSH_HOSTNAME.test(value)
      || value.includes('..') || value.toLowerCase().endsWith('.invalid')) {
    throw new Error(`SSH HostName 无效： ${value}`);
  }
  const zoneIdx = value.indexOf('%%');
  const base = zoneIdx === -1 ? value : value.slice(0, zoneIdx);
  if (zoneIdx !== -1 && !base.includes(':')) throw new Error(`SSH HostName 区域无效： ${value}`);
  if (base.includes(':') && !net.isIPv6(base)) throw new Error(`SSH IPv6 HostName 无效： ${value}`);
  return value;
}

function validateKnownHostsFile(value) {
  if (typeof value !== 'string' || value.length < 1 || value.length > 512
      || value.startsWith('-') || BAD_PATH_CHARS.test(value)
      || value.split(/[/\\]/).includes('..')) {
    throw new Error(`SSH UserKnownHostsFile 无效： ${value}`);
  }
  const norm = value.replace(/\\/g, '/').toLowerCase();
  if (FORBIDDEN_KNOWN_HOSTS.has(norm) || norm.endsWith('/dev/null')) {
    throw new Error(`SSH UserKnownHostsFile 不安全： ${value}`);
  }
  return value;
}

function buildSshRouteArgs(sshOptions = []) {
  if (sshOptions == null) return [];
  if (!Array.isArray(sshOptions) || sshOptions.length % 2 !== 0) {
    throw new Error('SSH 路由选项无效。');
  }
  const routeArgs = [];
  const seen = new Set();
  let sshPort = null;
  for (let i = 0; i < sshOptions.length; i += 2) {
    const flag = sshOptions[i];
    const raw = sshOptions[i + 1];
    if (flag === '-p') {
      if (seen.has('Port')) throw new Error('SSH 路由选项重复：Port');
      sshPort = validateSshPort(raw);
      seen.add('Port');
      continue;
    }
    if (flag !== '-o' || typeof raw !== 'string') {
      throw new Error(`不支持的 SSH 路由标志： ${String(flag)}`);
    }
    const eq = raw.indexOf('=');
    if (eq <= 0) throw new Error(`SSH 路由选项格式错误： ${raw}`);
    const key = raw.slice(0, eq);
    const value = raw.slice(eq + 1);
    if (/[\s\x00-\x1f\x7f]/.test(key)) throw new Error(`SSH 路由选项名称无效： ${key}`);
    const canonical = Object.prototype.hasOwnProperty.call(ALLOWED_SSH_OPTIONS, key.toLowerCase())
      ? ALLOWED_SSH_OPTIONS[key.toLowerCase()] : null;
    if (!canonical) throw new Error(`不支持的 SSH 路由选项： ${key}`);
    if (seen.has(canonical)) throw new Error(`SSH 路由选项重复： ${canonical}`);
    if (canonical === 'HostName') {
      routeArgs.push('--ssh-option', `HostName=${validateSshHostname(value)}`);
    } else if (canonical === 'UserKnownHostsFile') {
      routeArgs.push('--ssh-option', `UserKnownHostsFile=${validateKnownHostsFile(value)}`);
    } else if (canonical === 'HostKeyAlias') {
      if (!KEY_ALIAS.test(value)) throw new Error(`SSH HostKeyAlias 无效： ${value}`);
      routeArgs.push('--ssh-option', `HostKeyAlias=${value}`);
    } else if (canonical === 'User') {
      if (!ALIAS.test(value)) throw new Error(`SSH 用户无效： ${value}`);
      routeArgs.push('--ssh-option', `User=${value}`);
    } else if (canonical === 'StrictHostKeyChecking') {
      if (value !== 'yes' && value !== 'accept-new') {
        throw new Error(`不支持的 StrictHostKeyChecking 值： ${value}`);
      }
      routeArgs.push('--ssh-option', `StrictHostKeyChecking=${value}`);
    } else if (canonical === 'HashKnownHosts') {
      if (value !== 'no' && value !== 'yes') {
        throw new Error(`不支持的 HashKnownHosts 值： ${value}`);
      }
      routeArgs.push('--ssh-option', `HashKnownHosts=${value}`);
    } else if (canonical === 'Port') {
      sshPort = validateSshPort(value);
    }
    seen.add(canonical);
  }
  if (sshPort !== null) routeArgs.push('--ssh-port', String(sshPort));
  return routeArgs;
}

function createObsSource({ prepare, spawn, onState = () => {}, supported = true }) {
  let child = null, attempt = 0;
  let state = { state: 'idle', alias: '', port: 15099, error: '', supported };
  const status = () => ({ ...state });
  function set(next, alias = state.alias, port = state.port, error = '') {
    state = { state: next, alias, port, error, supported };
    onState(status()); return status();
  }
  function stop() {
    ++attempt;
    if (!child) return set('idle');
    set('stopping');
    if (child.stdin && !child.stdin.writableEnded) child.stdin.end();
    return status();
  }
  async function start(alias, port = 15099) {
    if (!supported) return status();
    if (typeof alias !== 'string' || !ALIAS.test(alias)) throw new Error('请先选择有效的头显。');
    if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('OBS 端口必须是 1024 到 65535 之间的整数。');
    if (child || state.state === 'starting') return status();
    const id = ++attempt;
    set('starting', alias, port);
    try {
      const { executable, args = [], env, sshOptions = [] } = await prepare(alias);
      if (id !== attempt) return status();
      const routeArgs = buildSshRouteArgs(sshOptions);
      const proc = spawn(executable, [...args, ...routeArgs, '--frame', alias, '--port', String(port), '--control-stdin'],
                         { env, stdio: ['pipe', 'ignore', 'pipe'], windowsHide: true });
      child = proc;
      // The helper may exit between a click and closing its control pipe.
      proc.stdin.on('error', () => {});
      let output = '';
      proc.stderr.on('data', chunk => {
        output = (output + chunk.toString('utf8')).slice(-2048);
        if (child === proc && state.state === 'starting' && output.includes('Frame Control OBS stream is ready'))
          set('running', alias, port);
      });
      proc.once('error', error => {
        if (child !== proc) return;
        child = null; set('failed', alias, port, `无法启动 OBS 源： ${error.message}`);
      });
      // close follows stderr EOF, so the final failure message is available.
      proc.once('close', (code, signal) => {
        if (child !== proc) return;
        const stopping = state.state === 'stopping';
        child = null;
        set(stopping ? 'idle' : 'failed', alias, port,
            stopping ? '' : `OBS 源已停止（${signal || code}). ${output.trim().split('\n').pop() || '请检查 SteamVR 和 SSH。'}`);
      });
      return status();
    } catch (error) {
      if (id !== attempt) return status();
      return set('failed', alias, port, error.message);
    }
  }
  return { start, stop, status, get child() { return child; } };
}
module.exports = { createObsSource, buildSshRouteArgs };
