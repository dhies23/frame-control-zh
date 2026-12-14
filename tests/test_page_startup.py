"""Opening any page or section hash at startup runs showPage() cleanly without TDZ errors."""
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONN_UI_PATH = str(ROOT / 'ui/connection-ui.js')


@unittest.skipUnless(shutil.which('node'), 'Node runs the page code')
class PageStartup(unittest.TestCase):
    def test_opening_any_page_or_section_at_startup_runs(self):
        page = (ROOT / 'ui/index.html').read_text(encoding='utf-8')
        # Verify startup calls connUI.showPage() only after all 4 modules are mounted.
        for mount_call in ('FrameConnectionUI.mount(', 'FrameCaptureUI.mount(', 'FrameStoreUI.mount(', 'FrameInputPad.mount('):
            self.assertIn(mount_call, page)
            self.assertLess(page.index(mount_call), page.index('connUI.showPage();'))

        js = f"""
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const hashes = [
  '', '#home', '#apps', '#games', '#android', '#tools', '#settings', '#devices', '#control', '#nowhere',
  ...Object.keys(ConnectionUI.SECTION_PAGE).map(k => '#' + k),
];
const failures = [];
const makeNode = () => ({{
  hidden: false, textContent: '', innerHTML: '', value: '',
  classList: {{ toggle() {{}}, add() {{}}, remove() {{}} }},
  scrollIntoView() {{}}, append() {{}}, prepend() {{}},
  setAttribute() {{}}, removeAttribute() {{}},
}});
for (const hash of hashes) {{
  const ui = ConnectionUI.mount({{
    document: {{ querySelectorAll: () => [], title: '', hidden: false }},
    window: {{}},
    location: {{ hash }},
    $: id => id === 'nowhere' ? null : makeNode(),
    scroller: () => ({{ scrollTop: 0, scrollTo() {{}} }}),
    scrollToY: () => {{}},
    requestAnimationFrame: fn => fn(),
    shared: {{ statusReady: false, telemetryReady: false, devGen: 0 }},
    bind: false,
    startPolling: false,
  }});
  try {{ ui.showPage(); }}
  catch (e) {{ failures.push(`${{hash}}: ${{e.message}}`); }}
  finally {{ ui.destroy(); }}
}}
console.log(JSON.stringify(failures));
"""
        r = subprocess.run(['node', '-e', js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [])


if __name__ == '__main__':
    unittest.main()
