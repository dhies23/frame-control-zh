// Resolve PATH for macOS/Linux desktop launches without stalling cold start on
// heavy interactive shell profiles (.zshrc / .bashrc).
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SHELL_PROBE_TIMEOUT_MS = 2000;
const SHELL_PROBE_ARGS = ["-lc", 'printf "\\n__PATH__%s__PATH__" "$PATH"'];

function defaultPath({ platform = process.platform, envPath = process.env.PATH || "", home = os.homedir() } = {}) {
  if (platform === "win32") return envPath;
  const extra = platform === "darwin"
    ? ["/opt/homebrew/bin", "/usr/local/bin", path.join(home, ".homebrew", "bin"), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    : ["/usr/local/bin", "/usr/bin", "/bin"];
  return [...new Set([...envPath.split(":"), ...extra].filter(Boolean))].join(":");
}

function isExecutableFile(target, accessSync = fs.accessSync, statSync = fs.statSync) {
  if (!target) return false;
  try {
    if (!statSync(target).isFile()) return false;
    accessSync(target, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function createPathResolver({
  platform = process.platform,
  env = process.env,
  home = os.homedir(),
  userInfo = os.userInfo,
  run,
  accessSync = fs.accessSync,
  statSync = fs.statSync,
} = {}) {
  const isWin = platform === "win32";
  const isMac = platform === "darwin";
  let cachedPath = null;
  let pending = null;

  function fallbackPath() {
    return defaultPath({ platform, envPath: env.PATH || "", home });
  }

  function hasFastRuntime({ isPackaged = false, bundledPython = "", systemSsh = "/usr/bin/ssh" } = {}) {
    if (isWin) return true;
    return Boolean(
      isPackaged &&
      isExecutableFile(bundledPython, accessSync, statSync) &&
      isExecutableFile(systemSsh, accessSync, statSync)
    );
  }

  async function loginPath() {
    if (isWin) return env.PATH || "";
    if (cachedPath) return cachedPath;
    if (pending) return pending;
    pending = (async () => {
      let shellPath = "";
      try { shellPath = (userInfo().shell || "").trim(); } catch {}
      shellPath = shellPath || env.SHELL || (isMac ? "/bin/zsh" : "/bin/sh");
      let fromShell = "";
      try {
        const { stdout } = await run(shellPath, SHELL_PROBE_ARGS,
                                     { encoding: "utf8", timeout: SHELL_PROBE_TIMEOUT_MS });
        fromShell = (String(stdout || "").match(/__PATH__(.*)__PATH__/) || [])[1] || "";
      } catch {}
      const parts = [...fromShell.split(":"), ...fallbackPath().split(":")];
      const joined = [...new Set(parts.filter(Boolean))].join(":");
      if (fromShell) cachedPath = joined;  // retry next time if the shell didn't answer
      return joined;
    })().finally(() => { pending = null; });
    return pending;
  }

  async function startupPath(runtime = {}) {
    if (isWin) return env.PATH || "";
    if (cachedPath) return cachedPath;
    if (hasFastRuntime(runtime)) return fallbackPath();
    return loginPath();
  }

  return { fallbackPath, hasFastRuntime, loginPath, startupPath, get cached() { return cachedPath; } };
}

module.exports = { SHELL_PROBE_ARGS, SHELL_PROBE_TIMEOUT_MS, defaultPath, isExecutableFile, createPathResolver };
