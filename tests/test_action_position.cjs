const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const code = fs.readFileSync(require('node:path').join(__dirname, '../webapp/static/action_position.js'), 'utf8');
function run(path, hash = '', blocked = false, sections = 1) {
  const result = {details: Array.from({length: sections}, () => ({open: false}))};
  let saved = JSON.stringify({path: '/dialoge', at: Date.now(), y: 740, count: 1, details: [0]});
  vm.runInNewContext(code, {
    location: {pathname: path, hash}, scrollY: 740,
    scrollTo: (_, y) => {result.y = y;}, requestAnimationFrame: fn => fn(),
    sessionStorage: {getItem() {if (blocked) throw Error('blocked'); return saved;}, removeItem() {saved = null;}, setItem(_, value) {saved = value;}},
    document: {addEventListener(_, fn) {result.submit = fn;}, querySelectorAll: () => result.details,
      querySelector: () => null, getElementById: () => ({scrollIntoView() {result.anchor = true;}})}
  });
  return result;
}
test('same-screen POST restores position and expanded details', () => {
  const result = run('/dialoge'); assert.equal(result.y, 740); assert.equal(result.details[0].open, true);
});
test('explicit result anchor has priority', () => {
  const result = run('/dialoge', '#result'); assert.equal(result.anchor, true); assert.equal(result.y, undefined);
});
test('different screen and disabled storage preserve normal navigation', () => {
  assert.equal(run('/versand').y, undefined); assert.equal(run('/dialoge', '', true).y, undefined);
});
test('sections are opened only where the screen still has the same sections', () => {
  const result = run('/dialoge', '', false, 3);
  assert.equal(result.y, 740); assert.deepEqual(result.details.map(d => d.open), [false, false, false]);
});
test('a POST saves the number of sections with the opened ones', () => {
  const result = run('/dialoge', '', false, 2); let stored;
  vm.runInNewContext(code, {location: {pathname: '/dialoge', hash: ''}, scrollY: 10, scrollTo() {}, requestAnimationFrame() {},
    sessionStorage: {getItem: () => null, removeItem() {}, setItem(_, value) {stored = JSON.parse(value);}},
    document: {addEventListener(_, fn) {result.submit = fn;}, querySelectorAll: () => [{open: false}, {open: true}], querySelector: () => null}});
  result.submit({target: {method: 'post'}});
  assert.equal(stored.count, 2); assert.deepEqual(stored.details, [1]);
});
