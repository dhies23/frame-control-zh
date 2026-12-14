const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  SHELL_PROBE_ARGS,
  SHELL_PROBE_TIMEOUT_MS,
  defaultPath,
  createPathResolver,
} = require("../shell-path");

test("shell PATH probe uses non-interactive -lc with a 2 s timeout", async () => {
  assert.equal(SHELL_PROBE_ARGS[0], "-lc");
  assert.equal(SHELL_PROBE_TIMEOUT_MS, 2000);
  const calls = [];
  const resolver = createPathResolver({
    platform: "darwin",
    env: { PATH: "/usr/bin:/bin", SHELL: "/bin/zsh" },
    home: "/Users/test",
    userInfo: () => ({ shell: "/bin/zsh" }),
    run: async (cmd, args, opts) => {
      calls.push({ cmd, args, opts });
      return { stdout: "\n__PATH__/custom/bin:/usr/bin__PATH__\n" };
    },
  });
  const [first, second] = await Promise.all([resolver.loginPath(), resolver.loginPath()]);
  assert.equal(calls.length, 1, "concurrent probes share one login shell invocation");
  assert.equal(calls[0].cmd, "/bin/zsh");
  assert.deepEqual(calls[0].args, SHELL_PROBE_ARGS);
  assert.equal(calls[0].opts.timeout, 2000);
  assert.equal(first, second);
  assert.ok(first.startsWith("/custom/bin:"));
  assert.ok(first.includes("/opt/homebrew/bin"));
  // Subsequent calls return the cached value without re-probing.
  assert.equal(await resolver.loginPath(), first);
  assert.equal(calls.length, 1);
});

test("packaged macOS/Linux cold start skips shell probing when bundled Python and /usr/bin/ssh exist", async () => {
  let shellRuns = 0;
  const existing = new Set(["/app/python/bin/python3", "/usr/bin/ssh"]);
  const resolver = createPathResolver({
    platform: "darwin",
    env: { PATH: "/usr/bin:/bin" },
    home: "/Users/test",
    userInfo: () => ({ shell: "/bin/zsh" }),
    run: async () => {
      shellRuns++;
      return { stdout: "\n__PATH__/from/shell__PATH__\n" };
    },
    accessSync: (p) => { if (!existing.has(p)) throw new Error("ENOENT"); },
    statSync: (p) => {
      if (!existing.has(p)) throw new Error("ENOENT");
      return { isFile: () => true };
    },
  });

  const fast = await resolver.startupPath({ isPackaged: true, bundledPython: "/app/python/bin/python3" });
  assert.equal(shellRuns, 0, "packaged cold start must not block on login shell probing");
  assert.ok(fast.includes("/opt/homebrew/bin"));
  assert.ok(fast.includes("/usr/bin"));

  // Unpackaged checkouts still fall back to non-interactive -lc probing.
  const dev = await resolver.startupPath({ isPackaged: false, bundledPython: "/app/python/bin/python3" });
  assert.equal(shellRuns, 1);
  assert.ok(dev.includes("/from/shell"));
});

test("defaultPath keeps Windows PATH unchanged and adds standard Unix dirs", () => {
  assert.equal(defaultPath({ platform: "win32", envPath: "C:\\Windows\\System32" }), "C:\\Windows\\System32");
  const mac = defaultPath({ platform: "darwin", envPath: "/usr/bin", home: "/Users/alex" });
  assert.ok(mac.includes("/opt/homebrew/bin"));
  assert.ok(mac.includes("/Users/alex/.homebrew/bin"));
  assert.ok(mac.includes("/usr/local/bin"));
  const linux = defaultPath({ platform: "linux", envPath: "/usr/bin", home: "/home/alex" });
  assert.ok(linux.includes("/usr/local/bin"));
  assert.ok(linux.includes("/bin"));
});

test("Electron wrapper uses unified frame_connect.py setup, current URLs, and aligned menu shortcuts", () => {
  const root = path.resolve(__dirname, "..");
  const mainJs = fs.readFileSync(path.join(root, "main.js"), "utf8");
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));

  // Stale URLs removed and canonical URLs present.
  assert.ok(!mainJs.includes("frame-control.pages.dev"), "stale pages.dev feedback URL remains in app/main.js");
  assert.ok(!mainJs.includes("saphid/steam-frame"), "stale saphid/steam-frame URL remains in app/main.js");
  assert.ok(mainJs.includes("https://framecontrol.fun/feedback/"));
  assert.ok(mainJs.includes("https://github.com/saphid/frame-control"));
  assert.ok(mainJs.includes('const DISCORD_URL = "https://discord.gg/eq8VMhqGYw"'));
  assert.match(mainJs, /label: "Join the Discord", click: \(\) => shell\.openExternal\(DISCORD_URL\)/);
  assert.equal(pkg.homepage, "https://github.com/saphid/frame-control");

  // macOS setup parity: no connect.sh fork in setUpConnection.
  assert.ok(!mainJs.includes("connect.sh"), "app/main.js should unify macOS onto ui/frame_connect.py");
  assert.match(mainJs, /frame_connect\.py"\),\s*"--alias",\s*name/);

  // Cold start: no interactive -ilc probe in app/main.js.
  assert.ok(!mainJs.includes('"-ilc"'), "app/main.js should not use interactive -ilc shell probing");

  // Menu shortcuts aligned with the 4 top-nav tabs and Devices….
  assert.ok(!mainJs.includes("CmdOrCtrl+5"), "orphaned CmdOrCtrl+5 accelerator should be replaced");
  assert.ok(mainJs.includes('label: "Devices…", accelerator: "CmdOrCtrl+Shift+D"'));
  for (const [label, key] of [["Apps", "1"], ["Games", "2"], ["Tools", "3"], ["Settings", "4"]]) {
    assert.ok(mainJs.includes(`label: "${label}", accelerator: "CmdOrCtrl+${key}"`),
              `View menu should bind ${label} to CmdOrCtrl+${key}`);
  }
});
