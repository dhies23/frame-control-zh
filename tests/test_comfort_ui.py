"""Run the actual ConnectionUI comfort renderer & polling against a minimal DOM/bridge."""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONN_UI_PATH = str(ROOT / 'ui/connection-ui.js')


@unittest.skipUnless(shutil.which('node'), 'Node exercises the shared page JS')
class ComfortUI(unittest.TestCase):
    def test_switch_seeds_history_without_replaying_recent_alerts(self):
        setup = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const elements = new Map(), notifications = [], toasts = [];
const $ = id => {{
  if (!elements.has(id)) elements.set(id, {{textContent:'',hidden:true,disabled:false,
    value:'30',defaultValue:'30',checked:true,defaultChecked:true,type:'number'}});
  return elements.get(id);
}};
const shared = {{ devGen: 0, online: true }};
const ui = ConnectionUI.mount({{
  document: {{ hidden: false, querySelectorAll: () => [] }},
  window: {{ frameApp: {{ notify: async message => {{ notifications.push(message); }} }} }},
  $,
  log: () => {{}},
  toast: message => toasts.push(message),
  shared,
  bind: false,
  startPolling: false,
}});
const snapshot = (id, events=[]) => ({{id,active:true,time:100,remaining:600,events}});
const event = (id, message) => ({{id,kind:'break',time:99,message}});
"""
        checks = r'''
ui.renderComfort(snapshot('a'));
if (SCENARIO === 'return_device') {
  shared.devGen++;
  ui.renderComfort(snapshot('b'));
}
const switched = SCENARIO !== 'same_device_new_session';
if (switched) shared.devGen++;
const id = SCENARIO === 'same_session_id' || SCENARIO === 'return_device' ? 'a' : 'new';
const history = event('history', 'Recent history');
ui.renderComfort(snapshot(id,[history]));
assert.match($('comfortEvents').textContent,/Recent history/,'history stays visible');
assert.equal(notifications.length,switched ? 0 : 1,'first new-headset snapshot must only seed history');
assert.equal(toasts.length,switched ? 0 : 1);
assert.equal($('comfortAnnouncement').textContent,switched ? '' : 'Recent history');
const fresh = event('fresh','New break');
ui.renderComfort(snapshot(id,[history,fresh]));
assert.deepEqual(notifications,switched ? ['New break'] : ['Recent history','New break']);
assert.equal($('comfortAnnouncement').textContent,'New break');
ui.renderComfort(snapshot(id,[history,fresh]));
assert.equal(notifications.filter(x=>x==='New break').length,1,'ordinary polls must not replay alerts');
'''
        for scenario in ('new_device', 'same_session_id', 'return_device', 'same_device_new_session'):
            with self.subTest(scenario=scenario):
                result = subprocess.run(['node', '-e', setup + f'const SCENARIO={scenario!r};\n' + checks],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_late_status_cannot_overwrite_session_changes(self):
        page = (ROOT / 'ui/index.html').read_text(encoding='utf-8')
        api_code = page[page.index('let devGen ='):page.index('\nfunction setOnline(')]
        setup = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const elements = new Map();
const $ = id => {{
  const value = {{sessionMinutes:'30',breakMinutes:'20',stillMinutes:'30'}}[id] || '';
  if (!elements.has(id)) elements.set(id, {{textContent:'',hidden:true,disabled:false,
    value,defaultValue:value,checked:true,defaultChecked:true,
    type:/Alert$/.test(id)?'checkbox':'number'}});
  return elements.get(id);
}};
let notifications = 0;
globalThis.window = {{connDevice:'one',frameApp:{{notify:async()=>{{notifications++;}}}}}};
const UI_KEY = 'test', log = ()=>{{}}, toast = ()=>{{}};
let online = true;
const setOnline = ok => {{ online = ok; }};
const requests = [];
const fetch = (path, opts) => new Promise((resolve, reject) => {{
  requests.push({{body:JSON.parse(opts.body),resolve,reject}});
}});
const reply = (request, value) => request.resolve({{ok:true,json:async()=>value}});
const inactive = {{id:'session',active:false,time:100,events:[]}};
const active = {{...inactive,active:true,remaining:1800,
  options:{{minutes:30,breakMinutes:20,stillMinutes:30,batteryAlert:true,heatAlert:true}}}};
{api_code}
const shared = {{
  get devGen() {{ return devGen; }}, set devGen(v) {{ devGen = v; }},
  get online() {{ return online; }}, set online(v) {{ online = v; }},
}};
const ui = ConnectionUI.mount({{
  document: {{ hidden: false, querySelectorAll: () => [] }},
  window: globalThis.window,
  location: {{ hash: '#comfort' }},
  $,
  api,
  act,
  log,
  toast,
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  shared,
  startPolling: false,
}});
"""
        checks = r'''
(async()=>{
  const start = ACTION === 'start';
  ui.renderComfort(start ? inactive : active);
  const pendingPoll = ui.pollComfort();
  assert.equal(requests.length,1);
  const mutation = start ? $('comfortForm').onsubmit({preventDefault(){}})
                         : $('sessionCancel').onclick();
  assert.equal(requests[1].body.action,ACTION);
  const duringMutation = ui.pollComfort();
  await duringMutation;
  assert.equal(requests.length,2,'no status request while a session change is pending');
  reply(requests[1],start ? active : inactive);
  await mutation;
  const expected = $('comfortStatus').textContent;
  if (FAIL) requests[0].reject(Error('late network failure'));
  else reply(requests[0],start ? inactive : active);
  await pendingPoll;
  assert.equal($('comfortStatus').textContent,expected,'old poll replaced the completed action');
  assert.equal($('sessionStart').disabled,start);
  assert.equal($('sessionCancel').disabled,!start);
  assert.equal(notifications,0);
  const next = ui.pollComfort();
  assert.equal(requests.length,3,'polling resumes after the change');
  reply(requests[2],{...active,remaining:1200});
  await next;
  assert.match($('comfortStatus').textContent,/20 min/);
  // No older poll is running now: the mutation itself must suppress new polls.
  const failedCancel = $('sessionCancel').onclick();
  assert.equal(requests.length,4);
  await ui.pollComfort();
  assert.equal(requests.length,4);
  requests[3].resolve({ok:false,status:500,json:async()=>({error:'Cancel failed'})});
  await failedCancel;
  assert.match($('comfortStatus').textContent,/20 min/);
  const recovery = ui.pollComfort();
  reply(requests[4],inactive);
  await recovery;
  assert.equal($('sessionStart').disabled,false);
  // The shared api rejects old-headset answers; the comfort error path must
  // preserve the new headset's display rather than show "Switched headsets".
  const switchingPoll = ui.pollComfort();
  devGen++;
  ui.resetComfort();
  window.connDevice = 'two';
  $('comfortStatus').textContent = 'New headset';
  if (FAIL) requests[5].reject(Error('old headset transport failed'));
  else reply(requests[5],active);
  await switchingPoll;
  assert.equal($('comfortStatus').textContent,'New headset');
  const newHeadsetPoll = ui.pollComfort();
  reply(requests[6],inactive);
  await newHeadsetPoll;
  assert.equal($('comfortStatus').textContent,'No session running.');
  // A current failure still appears and a later poll can recover.
  const currentFailure = ui.pollComfort();
  requests[7].resolve({ok:false,status:500,json:async()=>({error:'Status failed'})});
  await currentFailure;
  assert.equal($('comfortStatus').textContent,'Session status unavailable: Status failed');
  const finalPoll = ui.pollComfort();
  reply(requests[8],inactive);
  await finalPoll;
  assert.equal($('comfortStatus').textContent,'No session running.');
  ui.destroy();
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
        for action in ('start', 'cancel'):
            for fail in (False, True):
                with self.subTest(action=action, late_failure=fail):
                    constants = f"const ACTION = '{action}', FAIL = {str(fail).lower()};\n"
                    result = subprocess.run(['node', '-e', setup + constants + checks],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_notification_failure_survives_poll_until_success(self):
        setup = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const elements = new Map();
const $ = id => {{
  if (!elements.has(id)) elements.set(id, {{textContent:'', hidden:true, disabled:false, type: 'number'}});
  return elements.get(id);
}};
let denied = 0;
const win = {{frameApp:{{notify:async()=>{{denied++;throw Error('permission denied');}}}}}};
const ui = ConnectionUI.mount({{
  document: {{ hidden: false, querySelectorAll: () => [] }},
  window: win,
  $,
  log: () => {{}},
  toast: () => {{}},
  shared: {{ devGen: 0, online: true }},
  bind: false,
  startPolling: false,
}});
"""
        checks = r'''
(async()=>{
  const active = {id:'session-one',active:true,time:100,remaining:120,
    options:{minutes:2,breakMinutes:1,stillMinutes:1,batteryAlert:true,heatAlert:true},
    events:[{id:'event-one',kind:'battery',time:99,message:'Low battery'}]};
  ui.renderComfort(active); // initial history must not replay even a fresh event
  assert.equal(denied,0);
  assert.equal($('comfortAnnouncement').textContent,'');
  active.events.push({id:'event-two',kind:'break',time:100,message:'Take a break'});
  ui.renderComfort(active);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(denied,1);
  assert.equal($('comfortAnnouncement').textContent,'Take a break');
  assert.equal($('comfortNotificationStatus').hidden,false);
  assert.match($('comfortNotificationStatus').textContent,/notification settings/);
  ui.renderComfort({...active,time:105}); // the next normal poll must not erase failure
  assert.equal($('comfortNotificationStatus').hidden,false);
  assert.equal($('sessionStart').disabled,true);
  assert.equal($('sessionMinutes').disabled,true);
  assert.equal($('sessionCancel').disabled,false);
  let requests=0;
  win.frameApp.notify=async()=>{requests++;};
  ui.renderComfort({...active,time:106});
  assert.equal($('comfortAnnouncement').textContent,'Take a break');
  assert.equal(requests,0); // polling does not replay an already-seen event
  await ui.localNotification('test',true);
  assert.equal($('comfortNotificationStatus').hidden,true);
  ui.renderComfort({...active,active:false});
  assert.equal($('sessionStart').disabled,false);
  assert.equal($('sessionMinutes').disabled,false);
  assert.equal($('sessionCancel').disabled,true);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
        result = subprocess.run(['node', '-e', setup + checks], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_finished_session_leaves_the_defaults(self):
        """A one-minute test session that has ended mustn't fill the form with 1 / 0 / 0."""
        setup = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const elements = new Map();
const $ = id => {{
  const value = {{sessionMinutes:'30', breakMinutes:'20', stillMinutes:'30'}}[id] || '';
  if (!elements.has(id)) elements.set(id, {{textContent:'', hidden:true, disabled:false, value, defaultValue:value,
    checked:true, defaultChecked:true, type: /Alert$/.test(id) ? 'checkbox' : 'number'}});
  return elements.get(id);
}};
const ui = ConnectionUI.mount({{
  document: {{ hidden: false, querySelectorAll: () => [] }},
  window: {{ frameApp: {{ notify: async () => {{}} }} }},
  $,
  log: () => {{}},
  toast: () => {{}},
  shared: {{ devGen: 0, online: true }},
  bind: false,
  startPolling: false,
}});
"""
        checks = r'''
ui.renderComfort({id:'old', active:false, time:100, options:{minutes:1,breakMinutes:0,stillMinutes:0,batteryAlert:false,heatAlert:false},
  events:[{id:'old:1',kind:'finished',time:90,message:'Session ended'}]});
assert.equal($('sessionMinutes').value, '30');
assert.equal($('breakMinutes').value, '20');
assert.equal($('batteryAlert').checked, true);
assert.match($('comfortEvents').textContent, /Session ended/);
assert.notEqual($('comfortEvents').textContent, 'Session ended');  // it carries a time
ui.renderComfort({id:'new', active:true, time:200, remaining:600, options:{minutes:45,breakMinutes:15,stillMinutes:20,batteryAlert:true,heatAlert:false}, events:[]});
assert.equal($('sessionMinutes').value, 45);  // a running session shows its own settings
assert.equal($('heatAlert').checked, false);
// The page stays open while that session ends: the next one starts from the defaults again.
ui.renderComfort({id:'new', active:false, time:900, options:{minutes:45,breakMinutes:15,stillMinutes:20,batteryAlert:true,heatAlert:false},
  events:[{id:'new:1',kind:'finished',time:899,message:'Session ended'}]});
assert.equal($('sessionMinutes').value, '30');
assert.equal($('breakMinutes').value, '20');
assert.equal($('heatAlert').checked, true);
ui.renderComfort({id:'new', active:false, time:905, options:{minutes:45}, events:[]});
$('sessionMinutes').value = '50';  // what's typed for the next session
ui.renderComfort({id:'new', active:false, time:910, options:{minutes:45}, events:[]});
assert.equal($('sessionMinutes').value, '50');  // later polls leave it alone
'''
        result = subprocess.run(['node', '-e', setup + checks], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_poll_waits_while_the_frame_is_unreachable(self):
        js = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const el = {{textContent: 'Checking session…'}};
const $ = () => el;
const shared = {{ online: false, devGen: 0 }};
let calls = 0, timers = 0;
const ui = ConnectionUI.mount({{
  document: {{ hidden: false, querySelectorAll: () => [] }},
  window: {{}},
  location: {{ hash: '#comfort' }},
  $,
  api: async () => {{ calls++; return {{ active: false, time: 100, events: [] }}; }},
  setTimeout: () => {{ timers++; return timers; }},
  clearTimeout: () => {{}},
  shared,
  bind: false,
  startPolling: false,
}});
(async () => {{
  await ui.pollComfort();
  assert.equal(calls, 0);  // no ssh attempt while the status check can't reach the Frame
  assert.match(el.textContent, /when the Frame is connected/);
  assert.equal(timers, 1);  // still scheduled, to resume when it's back
  shared.online = true;
  await ui.pollComfort();
  assert.equal(calls, 1);
  shared.online = null;  // a status check that failed for another reason: keep polling
  await ui.pollComfort();
  assert.equal(calls, 2);
}})().catch(e => {{ console.error(e); process.exitCode = 1; }});
"""
        result = subprocess.run(['node', '-e', js], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_idle_polling_stops_off_view_and_backs_off_when_hidden(self):
        js = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const el = {{textContent: 'Checking session…'}};
const $ = () => el;
const shared = {{ online: true, devGen: 0 }};
const location = {{ hash: '#apps' }};
const doc = {{ hidden: false, querySelectorAll: () => [] }};
let calls = 0, scheduled = [], cleared = [], nextId = 1, reply = {{active: false, time: 100, events: []}};
const ui = ConnectionUI.mount({{
  document: doc,
  window: {{}},
  location,
  $,
  api: async () => {{ calls++; return reply; }},
  setTimeout: (fn, ms) => {{ const id = nextId++; scheduled.push({{id, ms}}); return id; }},
  clearTimeout: id => {{ cleared.push(id); }},
  shared,
  bind: false,
  startPolling: false,
}});
(async () => {{
  // Idle and off the comfort view: pollComfort() must NOT hit SSH or schedule timers.
  await ui.pollComfort();
  assert.equal(calls, 0);
  assert.equal(scheduled.length, 0);

  // Status says comfortActive: false while off-view -> still zero SSH calls, shows idle text.
  ui.syncComfortPolling({{comfortActive: false}});
  assert.equal(calls, 0);
  assert.equal(el.textContent, 'No session running.');

  // Status says comfortActive: true -> kicks off comfort poll and schedules 5 s timer.
  reply = {{active: true, time: 100, remaining: 600, events: []}};
  ui.syncComfortPolling({{comfortActive: true}});
  await new Promise(setImmediate);
  assert.equal(calls, 1);
  assert.equal(ui.comfortActive, true);
  assert.equal(scheduled.at(-1).ms, 5000);

  // Window hides while comfort session is active -> backs off to 30 s.
  doc.hidden = true;
  ui.handleComfortVisibility();
  assert.equal(scheduled.at(-1).ms, 30000);

  // Window returns while active -> polls immediately and restores 5 s cadence.
  doc.hidden = false;
  ui.handleComfortVisibility();
  await new Promise(setImmediate);
  assert.equal(calls, 2);
  assert.equal(scheduled.at(-1).ms, 5000);

  // Active session finishes while off-view -> stops scheduling further timers.
  const beforeFinish = scheduled.length;
  reply = {{active: false, time: 120, events: []}};
  await ui.pollComfort();
  assert.equal(calls, 3);
  assert.equal(ui.comfortActive, false);
  assert.equal(scheduled.length, beforeFinish);
  assert.equal(ui.comfortTimer, null);

  // Navigating to #comfort while idle -> hydrates immediately and polls every 5 s.
  location.hash = '#comfort';
  ui.syncComfortForPage('comfort');
  await new Promise(setImmediate);
  assert.equal(calls, 4);
  assert.equal(scheduled.at(-1).ms, 5000);

  // Hiding window while idle on #comfort -> pauses timer completely.
  const activeTimer = ui.comfortTimer;
  doc.hidden = true;
  ui.handleComfortVisibility();
  assert.equal(ui.comfortTimer, null);
  assert.ok(cleared.includes(activeTimer));
  await ui.pollComfort();
  assert.equal(calls, 4);

  // Returning to visible on #comfort -> resumes immediately.
  doc.hidden = false;
  ui.handleComfortVisibility();
  await new Promise(setImmediate);
  assert.equal(calls, 5);
  assert.equal(scheduled.at(-1).ms, 5000);

  // Navigating away from #comfort while idle -> cancels timer.
  const openTimer = ui.comfortTimer;
  location.hash = '#apps';
  ui.syncComfortForPage(null);
  assert.equal(ui.comfortTimer, null);
  assert.ok(cleared.includes(openTimer));

  // Headset switch resets state and clears any running timer.
  ui.renderComfort({{id: 'sess-1', active: true, time: 100, remaining: 600, events: [{{id: 'evt-1', kind: 'break', time: 99, message: 'Hi'}}]}});
  ui.scheduleComfortPoll();
  const runningTimer = ui.comfortTimer;
  assert.ok(runningTimer !== null);
  ui.resetComfort();
  assert.equal(ui.comfortActive, false);
  assert.equal(ui.comfortHydrated, false);
  assert.equal(ui.comfortBusy, false);
  assert.equal(ui.comfortSession, null);
  assert.equal(ui.comfortSeen.size, 0);
  assert.equal(ui.comfortTimer, null);
  assert.ok(cleared.includes(runningTimer));
}})().catch(e => {{ console.error(e); process.exitCode = 1; }});
"""
        result = subprocess.run(['node', '-e', js], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reset_comfort_clears_ui_and_inflight_poll_cannot_drop_new_headset(self):
        js = f"""
const assert = require('node:assert/strict');
const ConnectionUI = require({json.dumps(CONN_UI_PATH)});
const elements = new Map();
const $ = id => {{
  const value = {{sessionMinutes:'30', breakMinutes:'20', stillMinutes:'30'}}[id] || '';
  if (!elements.has(id)) elements.set(id, {{textContent:'', hidden:true, disabled:false,
    value, defaultValue:value, checked:true, defaultChecked:true,
    type: /Alert$/.test(id) ? 'checkbox' : 'number'}});
  return elements.get(id);
}};
const location = {{hash:'#comfort'}};
const doc = {{hidden:false, querySelectorAll: () => []}};
const shared = {{online: true, devGen: 0}};
const timers = new Map(), cleared = [];
let nextTimerId = 1;
const requests = [];
const ui = ConnectionUI.mount({{
  document: doc,
  window: {{frameApp:{{notify:async()=>{{}}}}}},
  location,
  $,
  log: () => {{}},
  toast: () => {{}},
  setTimeout: (fn, ms) => {{ const id = nextTimerId++; timers.set(id, {{fn, ms}}); return id; }},
  clearTimeout: id => {{ cleared.push(id); timers.delete(id); }},
  api: () => new Promise((resolve, reject) => {{ requests.push({{resolve, reject}}); }}),
  shared,
  bind: false,
  startPolling: false,
}});
(async () => {{
  // R1: Populate Headset A active session state + UI, then switch headset while on #comfort.
  ui.renderComfort({{
    id: 'sess-a', active: true, time: 100, remaining: 900,
    options: {{minutes: 45, breakMinutes: 10, stillMinutes: 15, batteryAlert: false, heatAlert: false}},
    events: [{{id: 'e1', kind: 'started', time: 95, message: 'Session started'}}],
  }});
  ui.renderComfort({{
    id: 'sess-a', active: true, time: 105, remaining: 840,
    options: {{minutes: 45, breakMinutes: 10, stillMinutes: 15, batteryAlert: false, heatAlert: false}},
    events: [
      {{id: 'e1', kind: 'started', time: 95, message: 'Session started'}},
      {{id: 'e2', kind: 'break', time: 104, message: 'Take a break'}},
    ],
  }});
  assert.equal($('sessionMinutes').value, 45);
  assert.equal($('sessionMinutes').disabled, true);
  assert.equal($('batteryAlert').checked, false);
  assert.equal($('sessionStart').disabled, true);
  assert.equal($('sessionCancel').disabled, false);
  assert.match($('comfortEvents').textContent, /Take a break/);
  assert.equal($('comfortAnnouncement').textContent, 'Take a break');

  shared.online = false;
  shared.devGen++;
  ui.resetComfort();
  assert.equal(ui.comfortBusy, false);
  assert.equal(ui.comfortActive, false);
  assert.equal(ui.comfortHydrated, false);
  assert.equal(ui.comfortSession, null);
  assert.equal(ui.comfortSeen.size, 0);
  for (const id of ['sessionMinutes', 'breakMinutes', 'stillMinutes']) {{
    assert.equal($(id).value, $(id).defaultValue, id);
    assert.equal($(id).disabled, false, id);
  }}
  for (const id of ['batteryAlert', 'heatAlert']) {{
    assert.equal($(id).checked, $(id).defaultChecked, id);
    assert.equal($(id).disabled, false, id);
  }}
  assert.equal($('sessionStart').disabled, false);
  assert.equal($('sessionCancel').disabled, true);
  assert.equal($('comfortEvents').textContent, '');
  assert.equal($('comfortAnnouncement').textContent, '');
  assert.equal($('comfortStatus').textContent, 'Checking session…');
  assert.ok(ui.comfortTimer !== null, 'resetComfort must re-trigger polling while #comfort is open');
  // Firing the scheduled poll while offline renders the offline message on #comfort.
  const offlineCb = timers.get(ui.comfortTimer).fn;
  await offlineCb();
  assert.equal($('comfortStatus').textContent, 'Session status appears when the Frame is connected.');

  // R2: In-flight poll from Headset A cannot block or cancel active polling on Headset B.
  shared.online = true;
  location.hash = '#apps';
  ui.syncComfortForPage(null);
  ui.comfortActive = true;
  const pollA = ui.pollComfort();
  assert.equal(requests.length, 1);
  assert.equal(ui.comfortBusy, true);

  // Switch to Headset B while pollA is still in flight.
  shared.devGen++;
  ui.resetComfort();
  assert.equal(ui.comfortBusy, false);
  assert.equal(ui.comfortTimer, null);

  // Headset B has an active comfort session -> starts immediately despite pollA still pending.
  ui.syncComfortPolling({{comfortActive: true}});
  assert.equal(requests.length, 2, 'Headset B poll must not be blocked by stale Headset A comfortBusy');
  assert.equal(ui.comfortBusy, true);

  // Stale Headset A poll settles while Headset B poll is still in flight.
  requests[0].resolve({{id: 'sess-a', active: false, time: 120, events: []}});
  await pollA;
  assert.equal(ui.comfortBusy, true, 'Headset A finally must not clear Headset B comfortBusy');
  assert.equal(ui.comfortTimer, null, 'Headset A must return early without scheduling');

  // Headset B poll resolves -> active polling timer is scheduled for Headset B.
  requests[1].resolve({{id: 'sess-b', active: true, time: 200, remaining: 600, events: []}});
  await new Promise(setImmediate);
  assert.equal(ui.comfortBusy, false);
  assert.equal(ui.comfortActive, true);
  assert.ok(ui.comfortTimer !== null);

  // Reverse race: Headset C finishes and schedules a timer, then an older Headset B poll rejects.
  const pollB = ui.pollComfort();
  assert.equal(requests.length, 3);
  shared.devGen++;
  ui.resetComfort();
  ui.syncComfortPolling({{comfortActive: true}});
  assert.equal(requests.length, 4);
  requests[3].resolve({{id: 'sess-c', active: true, time: 300, remaining: 500, events: []}});
  await new Promise(setImmediate);
  const timerC = ui.comfortTimer;
  assert.ok(timerC !== null);
  requests[2].reject(Error('stale headset B failure'));
  await pollB;
  assert.equal(ui.comfortTimer, timerC, 'stale poll rejection must not clear or replace Headset C timer');
  assert.equal(ui.comfortActive, true);
}})().catch(e => {{ console.error(e); process.exitCode = 1; }});
"""
        result = subprocess.run(['node', '-e', js], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
