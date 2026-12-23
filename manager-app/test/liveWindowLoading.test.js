import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
const { outputText } = ts.transpileModule(readFileSync(new URL('../src/LiveWindowApp.tsx', import.meta.url), 'utf8'), { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
} });
function mount(fetchProfiles, initializeBackendSession = async () => {}) {
  const state = [], effects = [];
  let cursor = 0, effectCursor = 0, poll;
  const react = {
    useState(initial) {
      const index = cursor++;
      if (!(index in state)) state[index] = initial;
      return [state[index], next => { state[index] = typeof next === 'function' ? next(state[index]) : next; }];
    },
    useEffect(setup, deps) {
      const index = effectCursor++;
      const previous = effects[index];
      if (!previous || deps.some((dep, i) => dep !== previous.deps[i])) {
        previous?.cleanup?.();
        effects[index] = { setup, deps, pending: true };
      }
    },
  };
  const exports = {};
  const jsx = (type, props) => ({ type, props });
  vm.runInNewContext(outputText, {
    exports,
    require: name => name === 'react' ? react
      : name === 'react/jsx-runtime' ? { jsx, jsxs: jsx }
      : name.endsWith('/services/api') ? { BACKEND_BASE: '', fetchProfiles, initializeBackendSession }
      : name.endsWith('/services/visibleInterval') ? { setVisibleInterval: fn => { poll = fn; return () => { poll = null; }; } }
      : name.endsWith('/devices/useDevices') ? { useDevices: () => ({ devices: [] }) }
      : name.endsWith('/accounts/accountModel') ? { isAndroid: () => false, STATUS_TONE: {}, STATUS_LABEL: {} }
      : name.endsWith('/ui/AppDialogProvider') ? { useAppDialog: () => ({}) }
      : name.endsWith('/ui/cn') ? { cn: (...values) => values.filter(Boolean).join(' ') } : {},
  });
  return {
    render() {
      cursor = effectCursor = 0;
      const tree = exports.LiveWindowApp({ profileId: 'account' });
      for (const effect of effects) if (effect.pending) {
        effect.pending = false;
        effect.cleanup = effect.setup();
      }
      return tree;
    },
    poll: () => poll(),
    close: () => effects.forEach(effect => effect.cleanup?.()),
  };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
function nodes(tree) {
  if (!tree || typeof tree !== 'object') return [];
  const children = tree.props?.children;
  return [tree, ...(Array.isArray(children) ? children : [children]).flat(Infinity).flatMap(nodes)];
}
const text = tree => JSON.stringify(tree);
test('initial failure displays its actual error and Retry recovers the account', async () => {
  let fail = true, sessions = 0;
  const view = mount(async () => {
    if (fail) throw new Error('Session expired (HTTP 401)');
    return [{ id: 'account', name: 'Recovered', status: 'stopped' }];
  }, async () => { sessions++; });
  assert.match(text(view.render()), /Loading account/);
  await settle();
  const failed = view.render();
  assert.match(text(failed), /Session expired \(HTTP 401\)/);
  fail = false;
  nodes(failed).find(node => node.props?.children === 'Retry').props.onClick();
  view.render();
  await settle();
  assert.match(text(view.render()), /Recovered/);
  assert.doesNotMatch(text(view.render()), /Session expired/);
  assert.equal(sessions, 2);
  view.close();
});
test('session initialization errors are visible and polling retries initialization', async () => {
  let fail = true;
  const view = mount(async () => [], async () => { if (fail) throw new Error('Private service unavailable'); });
  view.render();
  await settle();
  assert.match(text(view.render()), /Private service unavailable/);
  fail = false;
  await view.poll();
  assert.match(text(view.render()), /This account no longer exists/);
  view.close();
});
test('a refresh failure preserves the account and shows the error', async () => {
  let fail = false;
  const view = mount(async () => {
    if (fail) throw new Error('Network connection lost');
    return [{ id: 'account', name: 'Still open', status: 'stopped' }];
  });
  view.render();
  await settle();
  fail = true;
  await view.poll();
  const tree = text(view.render());
  assert.match(tree, /Still open/);
  assert.match(tree, /Could not refresh this account: /);
  assert.match(tree, /Network connection lost/);
  view.close();
});
