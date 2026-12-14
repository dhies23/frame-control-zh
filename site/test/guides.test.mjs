import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';

const publicDir = fileURLToPath(new URL('../public', import.meta.url));
const siteScript = readFileSync(new URL('../public/js/site.js', import.meta.url), 'utf8');

const GUIDE_ROUTES = [
  '/guides/',
  '/guides/webxr-chromium/',
  '/guides/vr-apks/',
  '/guides/obs-headset-source/',
  '/guides/tailscale/',
];

const EXPECTED_SITEMAP_ROUTES = [
  '/',
  ...GUIDE_ROUTES,
  '/feedback/',
  '/privacy/',
];

function collectHtmlFiles(dir) {
  const out = [];
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) out.push(...collectHtmlFiles(full));
    else if (entry.endsWith('.html')) out.push(full);
  }
  return out.sort();
}

function routeToFile(route) {
  const clean = route.replace(/^\/+/, '');
  if (!clean) return path.join(publicDir, 'index.html');
  if (clean.endsWith('/')) return path.join(publicDir, clean, 'index.html');
  const direct = path.join(publicDir, clean);
  if (existsSync(direct) && statSync(direct).isFile()) return direct;
  return path.join(publicDir, clean, 'index.html');
}

function extractIds(html) {
  const ids = new Set();
  for (const match of html.matchAll(/\bid="([^"]+)"/g)) ids.add(match[1]);
  return ids;
}

test('all guide hub and article pages exist with required SEO metadata and download CTAs', () => {
  for (const route of GUIDE_ROUTES) {
    const file = routeToFile(route);
    assert.ok(existsSync(file), `missing file for ${route}`);
    const html = readFileSync(file, 'utf8');
    const expectedUrl = `https://framecontrol.fun${route}`;

    assert.match(html, /<title>[^<]+<\/title>/, `${route}: missing <title>`);
    assert.match(html, /<meta name="description" content="[^"]{30,}">/, `${route}: missing meta description`);
    assert.ok(html.includes(`<link rel="canonical" href="${expectedUrl}">`), `${route}: canonical mismatch`);
    assert.ok(html.includes(`<meta property="og:url" content="${expectedUrl}">`), `${route}: og:url mismatch`);
    assert.match(html, /<meta property="og:title" content="[^"]+">/, `${route}: missing og:title`);
    assert.match(html, /<meta property="og:description" content="[^"]+">/, `${route}: missing og:description`);
    assert.match(html, /<meta property="og:image" content="https:\/\/framecontrol\.fun\/img\/og\.jpg">/, `${route}: missing og:image`);
    assert.match(html, /<meta name="twitter:card" content="summary_large_image">/, `${route}: missing twitter:card`);

    // OS-aware CTA + safe fallbacks for all platforms and GitHub Releases
    assert.ok(html.includes('data-download-cta'), `${route}: missing data-download-cta`);
    assert.ok(html.includes('data-os-badge'), `${route}: missing data-os-badge`);
    assert.ok(html.includes('data-version'), `${route}: missing data-version`);
    assert.ok(html.includes('href="/#download"'), `${route}: missing /#download fallback`);
    assert.ok(html.includes('href="/#download-mac"'), `${route}: missing macOS fallback`);
    assert.ok(html.includes('href="/#download-windows"'), `${route}: missing Windows fallback`);
    assert.ok(html.includes('href="/#download-linux"'), `${route}: missing Linux fallback`);
    assert.ok(html.includes('href="https://github.com/saphid/frame-control/releases"'), `${route}: missing GitHub Releases fallback`);
  }
});

test('guide OS-aware CTA highlights detected desktop OS without guessing CPU architecture', () => {
  function visitGuide(navigator) {
    const ctas = [0, 1].map(() => {
      const label = { textContent: 'Choose your computer’s download' };
      return { href: '/#download', label, querySelector: sel => sel === '[data-label]' ? label : null };
    });
    const badges = [0, 1].map(() => ({ textContent: '', hidden: true }));
    const makeOsLink = () => {
      const classes = [];
      return { classes, classList: { add(c) { classes.push(c); } } };
    };
    const osLinks = {
      mac: [makeOsLink()],
      windows: [makeOsLink()],
      linux: [makeOsLink()],
    };
    const context = {
      navigator,
      location: { hash: '' },
      window: { addEventListener: () => {} },
      document: {
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: (sel) => {
          if (sel === '[data-download-cta]') return ctas;
          if (sel === '[data-os-badge]') return badges;
          const m = sel.match(/^\[data-os-link="([^"]+)"\]$/);
          if (m) return osLinks[m[1]] || [];
          return [];
        },
        addEventListener: () => {},
      },
    };
    runInNewContext(siteScript, context);
    return { ctas, badges, osLinks };
  }

  for (const [label, nav, expectedOs, expectedName] of [
    ['macOS', { platform: 'MacIntel', userAgent: 'Macintosh' }, 'mac', 'macOS'],
    ['Windows', { platform: 'Win32', userAgent: 'Windows NT 10.0' }, 'windows', 'Windows'],
    ['Linux', { platform: 'Linux x86_64', userAgent: 'Linux x86_64' }, 'linux', 'Linux'],
    ['iPhone', { platform: 'iPhone', userAgent: 'iPhone' }, null, null],
    ['iPad desktop mode', { platform: 'MacIntel', userAgent: 'Macintosh', maxTouchPoints: 5 }, null, null],
    ['Android', { platform: 'Linux armv8l', userAgent: 'Linux Android' }, null, null],
    ['unknown', { userAgent: '' }, null, null],
  ]) {
    const { ctas, badges, osLinks } = visitGuide(nav);
    for (const cta of ctas) {
      assert.equal(cta.href, expectedOs ? `/#download-${expectedOs}` : '/#download', `${label}: cta href`);
      assert.equal(
        cta.label.textContent,
        expectedName ? `Choose a ${expectedName} download` : 'Choose your computer’s download',
        `${label}: cta label`,
      );
    }
    for (const badge of badges) {
      assert.equal(badge.hidden, !expectedOs, `${label}: badge hidden`);
      assert.equal(badge.textContent, expectedName ? `${expectedName} detected` : '', `${label}: badge text`);
    }
    for (const os of ['mac', 'windows', 'linux']) {
      assert.deepEqual(osLinks[os][0].classes, os === expectedOs ? ['mine'] : [], `${label}: osLink ${os}`);
    }
  }
});

test('all internal links, assets and hash fragments across site/public resolve cleanly', () => {
  const htmlFiles = collectHtmlFiles(publicDir);
  assert.ok(htmlFiles.length >= 9, `expected at least 9 HTML pages, found ${htmlFiles.length}`);

  const idsByFile = new Map(htmlFiles.map((f) => [f, extractIds(readFileSync(f, 'utf8'))]));

  for (const file of htmlFiles) {
    const relFile = path.relative(publicDir, file);
    const html = readFileSync(file, 'utf8');

    // Enforce CSP: no inline <script> blocks without a src attribute and no inline event handlers.
    for (const scriptMatch of html.matchAll(/<script\b([^>]*)>/gi)) {
      assert.match(scriptMatch[1], /\bsrc="/, `${relFile}: inline <script> violates CSP`);
    }
    assert.doesNotMatch(html, /\son[a-z]+\s*=/i, `${relFile}: inline event handler violates CSP`);

    for (const match of html.matchAll(/\b(?:href|src|poster)="([^"]+)"/g)) {
      const raw = match[1];
      if (
        raw === '#' ||
        raw.startsWith('http://') ||
        raw.startsWith('https://') ||
        raw.startsWith('mailto:') ||
        raw.startsWith('data:')
      ) {
        continue;
      }

      const [rawPath, hash] = raw.split('#');
      const pathWithoutQuery = rawPath.split('?')[0];

      let targetFile;
      if (!pathWithoutQuery) {
        targetFile = file;
      } else if (pathWithoutQuery.startsWith('/')) {
        targetFile = routeToFile(pathWithoutQuery);
      } else {
        targetFile = path.resolve(path.dirname(file), pathWithoutQuery);
        if (existsSync(targetFile) && statSync(targetFile).isDirectory()) {
          targetFile = path.join(targetFile, 'index.html');
        }
      }

      assert.ok(existsSync(targetFile), `${relFile}: broken link target "${raw}" -> ${targetFile}`);
      if (hash) {
        const targetIds = idsByFile.get(targetFile) || extractIds(readFileSync(targetFile, 'utf8'));
        assert.ok(targetIds.has(hash), `${relFile}: missing anchor "#${hash}" in ${path.relative(publicDir, targetFile)}`);
      }
    }
  }
});

test('sitemap.xml and robots.txt cover all canonical pages', () => {
  const sitemapPath = path.join(publicDir, 'sitemap.xml');
  const robotsPath = path.join(publicDir, 'robots.txt');
  assert.ok(existsSync(sitemapPath), 'missing sitemap.xml');
  assert.ok(existsSync(robotsPath), 'missing robots.txt');

  const robots = readFileSync(robotsPath, 'utf8');
  assert.match(robots, /^Sitemap:\s*https:\/\/framecontrol\.fun\/sitemap\.xml$/m);

  const sitemap = readFileSync(sitemapPath, 'utf8');
  const locs = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]);
  assert.deepEqual(
    locs,
    EXPECTED_SITEMAP_ROUTES.map((r) => `https://framecontrol.fun${r}`),
  );

  for (const loc of locs) {
    const route = new URL(loc).pathname;
    const file = routeToFile(route);
    assert.ok(existsSync(file), `sitemap URL ${loc} has no backing file`);
    const html = readFileSync(file, 'utf8');
    assert.ok(html.includes(`<link rel="canonical" href="${loc}">`), `${route}: canonical missing or mismatched with sitemap`);
  }
});

test('homepage and navigation expose /guides/ and all 4 guides', () => {
  const home = readFileSync(path.join(publicDir, 'index.html'), 'utf8');
  for (const route of GUIDE_ROUTES) {
    assert.ok(home.includes(`href="${route}"`), `index.html missing link to ${route}`);
  }
  for (const route of GUIDE_ROUTES.slice(1)) {
    const count = home.split(`href="${route}"`).length - 1;
    assert.ok(count >= 3, `expected ${route} to be cross-linked from features/spotlights and #guides (found ${count})`);
  }
  const obsGuide = readFileSync(path.join(publicDir, 'guides/obs-headset-source/index.html'), 'utf8');
  assert.ok(!obsGuide.includes('Windows button is hidden'), 'OBS guide should reflect Windows OBS headset source support');
  assert.ok(obsGuide.includes('Windows, macOS and Linux'), 'OBS guide should mention Windows, macOS and Linux');
  assert.ok(obsGuide.includes('Windows needs Frame Control 0.4.67 or later'), 'OBS guide should state the first Windows version with Start OBS source');
  assert.ok(obsGuide.includes('href="#blank-source"') && obsGuide.includes('id="blank-source"'), 'OBS guide should link its blank-source checklist');
  for (const page of ['privacy/index.html', 'feedback/index.html', '404.html']) {
    const html = readFileSync(path.join(publicDir, page), 'utf8');
    assert.ok(html.includes('href="/guides/"'), `${page} missing link to /guides/`);
  }
});
