import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../public/js/site.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../public/index.html', import.meta.url), 'utf8');

function visit(navigator, hash = '') {
  const label = { textContent: 'Choose your computer’s download' };
  const hero = { href: '#download', querySelector: () => label };
  const cards = Object.fromEntries(['mac', 'windows', 'linux'].map(os => [os, {
    classes: [], classList: { add(name) { cards[os].classes.push(name); } },
    tag: { hidden: true }, querySelector() { return this.tag; },
  }]));
  const osLinks = Object.fromEntries(['mac', 'windows', 'linux'].map(os => [os, {
    classes: [], classList: { add(name) { osLinks[os].classes.push(name); } },
  }]));
  const details = { tagName: 'DETAILS', open: false };
  details.closest = () => details;
  const summary = { closest: () => details };
  const listeners = {};
  const context = {
    navigator, location: { hash }, window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    document: {
      querySelectorAll: selector => {
        const match = selector.match(/^\[data-os-link="([^"]+)"\]$/);
        return match && osLinks[match[1]] ? [osLinks[match[1]]] : [];
      },
      getElementById: id => id === 'hero-download' ? hero : id === 'mac-opening' ? details : id === 'mac-first-launch' ? summary : null,
      querySelector: selector => cards[selector.match(/data-os="([^"]+)"/)[1]],
      addEventListener: (name, fn) => { listeners['document:' + name] = fn; },
    },
  };
  runInNewContext(script, context);
  return { hero, cards, osLinks, details, listeners, context };
}

for (const [name, navigator, expected] of [
  ['Intel Mac', { platform: 'MacIntel', userAgent: 'Macintosh' }, 'mac'],
  ['Apple Silicon browser with Intel hint', { platform: 'MacIntel', userAgent: 'Macintosh', userAgentData: { platform: 'macOS' } }, 'mac'],
  ['Windows', { platform: 'Win32', userAgent: 'Windows NT 10.0' }, 'windows'],
  ['Linux x64', { platform: 'Linux x86_64', userAgent: 'Linux x86_64' }, 'linux'],
  ['Linux ARM', { platform: 'Linux aarch64', userAgent: 'Linux aarch64' }, 'linux'],
  ['iPhone', { platform: 'iPhone', userAgent: 'iPhone' }, null],
  ['iPad desktop mode', { platform: 'MacIntel', userAgent: 'Macintosh', maxTouchPoints: 5 }, null],
  ['Android', { platform: 'Linux armv8l', userAgent: 'Linux Android' }, null],
  ['unknown', { userAgent: '' }, null],
]) {
  test(`${name} opens choices instead of guessing an installer architecture`, () => {
    const { hero, cards, osLinks } = visit(navigator);
    assert.equal(hero.href, expected ? `#download-${expected}` : '#download');
    assert.ok(html.includes(`id="${hero.href.slice(1)}"`));
    assert.deepEqual(Object.keys(cards).filter(os => !cards[os].tag.hidden), expected ? [expected] : []);
    assert.deepEqual(Object.keys(osLinks).filter(os => osLinks[os].classes.includes('mine')), expected ? [expected] : []);
  });
}

test('opening help expands for direct and in-page links; unknown fragments are safe', () => {
  const result = visit({ userAgent: '' }, '#mac-opening');
  assert.equal(result.details.open, true);
  result.details.open = false;
  result.context.location.hash = '#unknown';
  result.listeners.hashchange();
  assert.equal(result.details.open, false);
  result.context.location.hash = '#mac-opening';
  result.listeners.hashchange();
  assert.equal(result.details.open, true);
});

test('published FAQ fragments and repeated clicks reopen the containing answer', () => {
  const result = visit({ userAgent: '' }, '#mac-first-launch');
  assert.equal(result.details.open, true);
  result.details.open = false;
  result.listeners['document:click']({ target: { closest: () => ({ getAttribute: () => '#mac-first-launch' }) } });
  assert.equal(result.details.open, true);
});

test('homepage download section highlights Windows, Linux and macOS in order with OS links', () => {
  const winIdx = html.indexOf('id="download-windows"');
  const linIdx = html.indexOf('id="download-linux"');
  const macIdx = html.indexOf('id="download-mac"');
  assert.ok(winIdx > 0 && linIdx > winIdx && macIdx > linIdx, 'expected Windows -> Linux -> macOS card order');
  for (const os of ['windows', 'linux', 'mac']) {
    assert.ok(html.includes(`href="#download-${os}" data-os-link="${os}"`), `missing hero OS link for ${os}`);
  }
});

test('homepage feature showcase and simplified setup copy reflect shipped capabilities', () => {
  assert.ok(!html.includes('About 4,500 F-Droid apps'), 'stale F-Droid-only copy should be removed');
  assert.ok(!html.includes('Add a headset'), 'legacy manual macOS setup workaround should be removed from #setup');
  for (const snippet of [
    'OBS Headset Source',
    'Windows, macOS and Linux',
    'GitHub VR picks',
    'SideQuest',
    'Quest USB import',
    'ARM64',
    'SteamGridDB',
    'Backup &amp; recovery',
    'Return to Game Mode',
    'Frame Control in VR',
    'Android phones',
    'TestFlight',
  ]) {
    assert.ok(html.includes(snippet), `homepage missing expected feature copy: ${snippet}`);
  }
});
