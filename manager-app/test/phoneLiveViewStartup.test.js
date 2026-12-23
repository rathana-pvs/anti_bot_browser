import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/components/devices/PhoneLiveView.tsx', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
} });

function mount(autoStart, onScreen = false) {
  const effects = [], timers = new Map(), sockets = [], states = [], decoders = [];
  let timerId = 0;
  const react = {
    useState: value => [value, next => states.push(next)],
    useRef: current => ({ current }),
    useCallback: fn => fn,
    useEffect: setup => effects.push(setup),
  };
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    require: name => name === 'react' ? react
      : name === 'react/jsx-runtime' ? { jsx: () => null, jsxs: () => null }
      : name.endsWith('/services/devices') ? { deviceLiveUrl: () => 'ws://localhost/live' }
      : name.endsWith('/ui/AppDialogProvider') ? { useAppDialog: () => ({ showToast() {} }) }
      : name.endsWith('/phoneVideo') ? { h264DecoderConfig: () => ({codec: 'avc1.640020'}), h264Frame: value => value }
      : name.endsWith('/services/smoothScreen') ? { needsSmoothScreen: () => false } : {},
    window: {
      setTimeout: fn => { timers.set(++timerId, fn); return timerId; },
      clearTimeout: id => timers.delete(id),
    },
    VideoDecoder: class {
      state = 'unconfigured';
      constructor() { decoders.push(this); }
      static async isConfigSupported() { return { supported: true }; }
      configure() { this.state = 'configured'; }
      decode() {}
      close() { this.state = 'closed'; }
    },
    DOMException,
    EncodedVideoChunk: class {},
    WebSocket: class { static OPEN = 1; readyState = 1; constructor() { sockets.push(this); } close() { this.closed = true; } send() {} },
  });
  exports.PhoneLiveView({ runtime: { device_serial: 'PHONE', android_user_id: 0 }, autoStart, onScreen });
  return { effects, timers, sockets, states, decoders, flush() {
    const pending = [...timers.values()];
    timers.clear();
    pending.forEach(fn => fn());
  } };
}

test('temporary disconnects retry three times, then keep a visible error', () => {
  const view = mount(true, true);
  view.effects.forEach(setup => setup());
  view.flush();
  for (let attempt = 1; attempt <= 3; attempt++) {
    view.sockets.at(-1).onclose({ code: 1006, reason: '' });
    assert.match(view.states.at(-1).message, new RegExp(`Retrying.*${attempt}/3`));
    view.flush();
    assert.equal(view.sockets.length, attempt + 1);
  }
  view.sockets.at(-1).onclose({ code: 1011, reason: 'service restarted' });
  assert.match(view.states.findLast(state => state?.kind === 'error').message, /1011: service restarted/);
  assert.equal(view.timers.size, 0);
});

test('automatic reconnect does not start for an account that is not on screen', () => {
  const view = mount(true, false);
  view.effects.forEach(setup => setup());
  view.flush();
  view.sockets[0].onclose({ code: 1006, reason: '' });
  view.flush();
  assert.equal(view.sockets.length, 1);
});

test('closing the viewer cancels a scheduled reconnect', () => {
  const view = mount(true, true);
  const cleanup = view.effects.map(setup => setup());
  view.flush();
  view.sockets[0].onerror();
  cleanup.forEach(fn => fn?.());
  view.flush();
  assert.equal(view.sockets.length, 1);
});

test('backend errors are shown without automatic reconnect', async () => {
  const view = mount(true, true);
  view.effects.forEach(setup => setup());
  view.flush();
  view.sockets[0].onmessage({ data: JSON.stringify({ type: 'error', message: 'ADB is running as root' }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.states.findLast(state => state?.kind === 'error').message, 'ADB is running as root');
  view.flush();
  assert.equal(view.sockets.length, 1);
});

test('policy closes preserve the close code and reason without retrying', () => {
  const view = mount(true, true);
  view.effects.forEach(setup => setup());
  view.flush();
  view.sockets[0].onclose({ code: 1008, reason: 'Invalid session' });
  assert.match(view.states.findLast(state => state?.kind === 'error').message, /1008: Invalid session/);
  view.flush();
  assert.equal(view.sockets.length, 1);
});

test('StrictMode effect replay opens one phone connection and cleans it up', () => {
  const view = mount(true);
  view.effects.map(setup => setup()).forEach(cleanup => cleanup?.());
  const cleanup = view.effects.map(setup => setup());
  assert.equal(view.sockets.length, 0);
  view.flush();
  assert.equal(view.sockets.length, 1);
  cleanup.forEach(fn => fn?.());
  assert.equal(view.sockets[0].closed, true);
});

test('closing the viewer before startup never contacts the phone', () => {
  const view = mount(true);
  view.effects.map(setup => setup()).forEach(cleanup => cleanup?.());
  view.flush();
  assert.equal(view.sockets.length, 0);
});

test('account viewers still wait for the user to start them', () => {
  const view = mount(false);
  view.effects.forEach(setup => setup());
  view.flush();
  assert.equal(view.sockets.length, 0);
});

test('a sleeping phone shows the screen-off state, not a live black picture', async () => {
  const view = mount(true);
  view.effects.forEach(setup => setup());
  view.flush();
  const socket = view.sockets[0];
  const sent = [];
  socket.send = message => sent.push(JSON.parse(message));
  const screen = async awake => {
    socket.onmessage({ data: JSON.stringify({ type: 'screen', awake }) });
    await new Promise(resolve => setImmediate(resolve));
  };
  await screen(false);
  assert.equal(view.states.at(-1).kind, 'asleep');
  await screen(true);
  assert.equal(view.states.at(-1).kind, 'connecting');
  assert.deepEqual(sent, [{ type: 'reset_video' }]);
});

// Exercise the actual connection handlers when a decoder accepts video but never outputs a frame.
test('a silent decoder retries in software, then shows a reconnect error', async () => {
  const view = mount(true);
  view.effects.forEach(setup => setup());
  view.flush();
  const socket = view.sockets[0];
  socket.onmessage({ data: JSON.stringify({ type: 'meta' }) });
  const config = new ArrayBuffer(13);
  const header = new DataView(config);
  header.setBigUint64(0, 1n << 63n);
  header.setUint32(8, 1);
  socket.onmessage({ data: config });
  // Drain the ordered message chain and asynchronous decoder support check.
  await new Promise(resolve => setImmediate(resolve));
  view.flush();
  assert.equal(view.decoders.length, 2);
  view.flush();
  const error = view.states.findLast(state => state?.kind === 'error');
  assert.ok(error, 'the video timeout reports an error');
  assert.match(error.message, /did not show a video frame/);
  assert.equal(socket.closed, true);
});

test('a phone busy with another account’s job shows why and connects again on its own', async () => {
  const view = mount(true);
  view.effects.forEach(setup => setup());
  view.flush();
  const socket = view.sockets[0];
  socket.onmessage({ data: JSON.stringify({ type: 'busy', message: 'This phone is posting for P6_2. The screen opens when it finishes.' }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.states.at(-1).kind, 'busy');
  assert.match(view.states.at(-1).message, /posting for P6_2/);
  assert.equal(socket.closed, true);
  view.flush();
  assert.equal(view.sockets.length, 2);
});

test('a queued job on the account being watched turns the view to view only, then back', async () => {
  const view = mount(true);
  view.effects.forEach(setup => setup());
  view.flush();
  const socket = view.sockets[0];
  socket.onmessage({ data: JSON.stringify({ type: 'view_only', on: true, message: 'Posting for P6_5. View only until it finishes.' }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.states.at(-1), 'Posting for P6_5. View only until it finishes.');
  socket.onmessage({ data: JSON.stringify({ type: 'view_only', on: false }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.states.at(-1), null);
  assert.equal(socket.closed, undefined);
});
