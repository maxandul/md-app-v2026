const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const code = fs.readFileSync(require('node:path').join(__dirname, '../webapp/static/busy.js'), 'utf8');

function classes() {
  const set = new Set();
  return {add: name => set.add(name), remove: name => set.delete(name), contains: name => set.has(name)};
}
function element(tag, attributes = {}, dataset = {}) {
  const el = {tagName: tag, dataset: {...dataset}, attributes: {...attributes}, children: [], classList: classes(),
    textContent: '', value: '', disabled: false, removed: false,
    getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    removeAttribute(name) { delete this.attributes[name]; },
    append(child) { this.children.push(child); child.parentNode = this; },
    insertBefore(child) { this.children.push(child); child.parentNode = this; },
    contains(child) { return child.parentNode === this || this.children.includes(child); },
    remove() { this.removed = true; }};
  return el;
}
function setup() {
  const handlers = {}; const timers = [];
  const window = {addEventListener(type, fn) { handlers[type] = fn; }};
  vm.runInNewContext(code, {window, document: {createElement: tag => element(tag.toUpperCase())},
    setTimeout(fn, ms) { timers.push({fn, ms}); return timers.length; }, clearTimeout(id) { if (timers[id - 1]) timers[id - 1].fn = () => {}; }});
  const run = (maxMs = 0) => { timers.splice(0).filter(t => t.ms <= maxMs).forEach(t => t.fn()); };
  return {handlers, timers, run};
}
function form(attributes = {method: 'post'}, dataset = {}) {
  const f = element('FORM', attributes, dataset);
  const button = element('BUTTON', {name: 'action', value: 'send'});
  button.textContent = 'Jetzt senden';
  f.append(button);
  return {f, button};
}
function submit(handlers, f, button, prevented = false) {
  const event = {target: f, submitter: button, defaultPrevented: prevented, prevented: false,
    preventDefault() { this.prevented = true; }};
  handlers.submit(event);
  return event;
}

test('the clicked button is locked only after the form data is taken, with a wait text', () => {
  const {handlers, run} = setup(); const {f, button} = form();
  submit(handlers, f, button);
  assert.equal(button.disabled, false);  // still enabled: its name and value are sent
  run();
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, 'Bitte warten …');
  assert.equal(f.getAttribute('aria-busy'), 'true');
  assert.equal(f.children.length, 1);  // no status line without data-busy
});

test('data-busy adds a status line that is read out', () => {
  const {handlers, run} = setup();
  const {f, button} = form({method: 'post'}, {busy: 'Das Postfach wird gelesen. Das kann eine Minute dauern.'});
  submit(handlers, f, button); run();
  const status = f.children.find(child => child.className === 'busy-status');
  assert.ok(status);
  assert.equal(status.getAttribute('role'), 'status');
  assert.equal(status.getAttribute('aria-live'), 'polite');
  assert.equal(status.textContent, 'Das Postfach wird gelesen. Das kann eine Minute dauern.');
});

test('a second submission while the first is on its way is stopped', () => {
  const {handlers} = setup(); const {f, button} = form();
  submit(handlers, f, button);
  assert.equal(submit(handlers, f, button).prevented, true);
});

test('GET forms, downloads, other windows and forms stopped by another script stay untouched', () => {
  const cases = [form({method: 'get'}), form({}), form({method: 'post'}, {busy: 'off'}),
    form({method: 'post', target: '_blank'})];
  for (const {f, button} of cases) {
    const {handlers, run} = setup();
    assert.equal(submit(handlers, f, button).prevented, false);
    run();
    assert.equal(button.disabled, false); assert.equal(f.dataset.busyActive, undefined);
  }
  const {handlers, run} = setup(); const {f, button} = form();
  submit(handlers, f, button, true); run();
  assert.equal(button.disabled, false);
  const off = form(); off.button.dataset.busy = 'off';
  const other = setup(); submit(other.handlers, off.f, off.button); other.run();
  assert.equal(off.button.disabled, false);
});

test('the lock is lifted when the page is shown again or after a while', () => {
  let env = setup(); let {f, button} = form({method: 'post'}, {busy: 'Bitte die Seite offen lassen.'});
  submit(env.handlers, f, button); env.run();
  env.handlers.pageshow();
  assert.equal(button.disabled, false); assert.equal(button.textContent, 'Jetzt senden');
  assert.equal(f.dataset.busyActive, undefined); assert.equal(f.getAttribute('aria-busy'), null);
  assert.equal(f.children.find(child => child.className === 'busy-status').removed, true);
  env = setup(); ({f, button} = form());
  submit(env.handlers, f, button); env.run(Infinity);
  assert.equal(button.disabled, false); assert.equal(button.textContent, 'Jetzt senden');
});

test('an input button keeps its value for the sent data and shows the wait text afterwards', () => {
  const {handlers, run} = setup(); const f = element('FORM', {method: 'POST'});
  const input = element('INPUT', {type: 'submit'}); input.value = 'Speichern'; f.append(input);
  submit(handlers, f, input);
  assert.equal(input.value, 'Speichern');
  run();
  assert.equal(input.value, 'Bitte warten …');
  handlers.pageshow();
  assert.equal(input.value, 'Speichern');
});
