const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const code = fs.readFileSync(require('node:path').join(__dirname, '../webapp/static/takeover_timer.js'), 'utf8');

function pure() {
  const module = {exports: {}};
  vm.runInNewContext(code, {module});
  // Objects of the other context have their own prototypes: compare plain copies.
  const {next, sentence} = module.exports;
  return {next: (state, event) => ({...next(state, event)}), sentence};
}

const TEXTS = {countdown: 'Wird in {sekunden} übernommen.', waiting: 'Übernommen wird mit «Jetzt übernehmen».'};

test('the count runs down and ends in sending', () => {
  const {next} = pure();
  let state = {left: 2, phase: 'counting'};
  state = next(state, 'tick');
  assert.deepEqual(state, {left: 1, phase: 'counting'});
  state = next(state, 'tick');
  assert.deepEqual(state, {left: 0, phase: 'sent'});
  assert.deepEqual(next(state, 'tick'), state);  // sent once
});

test('any other use stops the count for good', () => {
  const {next} = pure();
  const stopped = next({left: 5, phase: 'counting'}, 'stop');
  assert.deepEqual(stopped, {left: 5, phase: 'stopped'});
  assert.deepEqual(next(stopped, 'tick'), stopped);
  assert.deepEqual(next(stopped, 'now'), stopped);  // a click on «Jetzt übernehmen» sends the form itself
});

test('«Jetzt übernehmen» sends at once', () => {
  const {next} = pure();
  assert.deepEqual(next({left: 7, phase: 'counting'}, 'now'), {left: 7, phase: 'sent'});
});

test('the sentence names the seconds, or says that the count stopped', () => {
  const {sentence} = pure();
  assert.equal(sentence(TEXTS, {left: 8, phase: 'counting'}), 'Wird in 8 Sekunden übernommen.');
  assert.equal(sentence(TEXTS, {left: 1, phase: 'counting'}), 'Wird in 1 Sekunde übernommen.');
  assert.equal(sentence(TEXTS, {left: 4, phase: 'stopped'}), 'Angehalten. Übernommen wird mit «Jetzt übernehmen».');
});

// The page: a notice with the form, a document with listeners, a clock driven by the test.
function page({seconds = '3', requestSubmit = true} = {}) {
  const handlers = {};
  const intervals = [];
  const sent = [];
  const button = {tagName: 'BUTTON'};
  const form = {dataset: {}, querySelector: () => button};
  if (requestSubmit) form.requestSubmit = submitter => sent.push(submitter);
  else form.submit = () => sent.push('submit');
  const line = {textContent: ''};
  const strong = {};
  const title = {firstElementChild: strong, children: [strong],
    removeChild(child) { this.children = this.children.filter(c => c !== child); },
    appendChild(child) { this.children.push(child); }};
  const inside = new Set([form, button, line, title, strong]);
  const notice = {dataset: {takeoverSeconds: seconds, takeoverCountdown: TEXTS.countdown, takeoverWaiting: TEXTS.waiting},
    contains: target => inside.has(target),
    querySelector: selector => ({'form[data-takeover-submit]': form, '[data-takeover-time]': line,
      '[role="status"]': title})[selector]};
  const document = {getElementById: id => (id === 'uebernahme' ? notice : null),
    addEventListener(type, fn) { handlers[type] = fn; }};
  const timeouts = [];
  vm.runInNewContext(code, {document,
    setInterval(fn) { intervals.push({fn, active: true}); return intervals.length; },
    clearInterval(id) { if (intervals[id - 1]) intervals[id - 1].active = false; },
    setTimeout(fn) { timeouts.push(fn); }});
  const tick = () => intervals.filter(i => i.active).forEach(i => i.fn());
  const outsideLink = {closest: selector => (selector.includes('a') ? {} : null), matches: () => false};
  return {handlers, tick, sent, form, button, line, title, strong, timeouts, outsideLink};
}

test('on the page: the count runs down and sends the takeover with its button (busy.js locks it)', () => {
  const p = page();
  assert.equal(p.line.textContent, 'Wird in 3 Sekunden übernommen.');
  p.tick(); p.tick();
  assert.equal(p.line.textContent, 'Wird in 1 Sekunde übernommen.');
  assert.deepEqual(p.sent, []);
  p.tick();
  assert.deepEqual(p.sent, [p.button]);
  p.handlers.submit({target: p.form});  // the submission itself
  p.tick(); p.tick();
  assert.equal(p.sent.length, 1);
});

test('on the page: a click on a link outside the notice stops the count and keeps the buttons', () => {
  const p = page();
  p.handlers.click({target: p.outsideLink});
  assert.equal(p.line.textContent, 'Angehalten. Übernommen wird mit «Jetzt übernehmen».');
  p.tick(); p.tick(); p.tick(); p.tick();
  assert.deepEqual(p.sent, []);
});

test('on the page: focus in a field or a key in a form stops the count', () => {
  const field = {matches: selector => selector.includes('input'), closest: () => null};
  let p = page();
  p.handlers.focusin({target: field});
  p.tick(); p.tick(); p.tick();
  assert.deepEqual(p.sent, []);
  p = page();
  p.handlers.keydown({target: {closest: selector => (selector === 'form' ? {} : null)}});
  p.tick(); p.tick(); p.tick();
  assert.deepEqual(p.sent, []);
  assert.match(p.line.textContent, /^Angehalten\./);
});

test('on the page: another form sent (for example «Zurücknehmen») stops the count', () => {
  const p = page();
  p.handlers.submit({target: {}});
  p.tick(); p.tick(); p.tick();
  assert.deepEqual(p.sent, []);
});

test('on the page: «Jetzt übernehmen» clicked by hand ends the count without a second submission', () => {
  const p = page();
  p.handlers.click({target: p.button});  // inside the notice: no stop
  p.handlers.submit({target: p.form});
  p.tick(); p.tick(); p.tick(); p.tick();
  assert.deepEqual(p.sent, []);  // the browser sent the form; the script sends nothing more
});

test('on the page: a form already on its way is not sent again', () => {
  const p = page({seconds: '1'});
  p.form.dataset.busyActive = 'yes';
  p.tick();
  assert.deepEqual(p.sent, []);
});

test('on the page: without requestSubmit the form is sent the plain way', () => {
  const p = page({seconds: '1', requestSubmit: false});
  p.tick();
  assert.deepEqual(p.sent, ['submit']);
});

test('the title is put in again once, so that it is announced', () => {
  const p = page();
  assert.deepEqual(p.title.children, []);
  p.timeouts.forEach(fn => fn());
  assert.deepEqual(p.title.children, [p.strong]);
});

test('without a count on the page nothing happens', () => {
  const handlers = {};
  vm.runInNewContext(code, {document: {getElementById: () => null, addEventListener(type, fn) { handlers[type] = fn; }}});
  assert.deepEqual(handlers, {});
});
