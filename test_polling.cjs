// Exercise the dashboard job loop with a delayed fetch and controlled timers.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("web/app.js", "utf8");
let resolvePoll, finish, tick, calls = 0, renders = 0;
const context = vm.createContext({
  document: { querySelectorAll: () => [] }, $: () => ({}),
  setInterval(fn) { tick = fn; }, clearInterval() {}, message() {},
  working: false, result: null, snap: null,
  render() { renders++; },
  api() { calls++; return new Promise(resolve => { resolvePoll = resolve; }); },
});
vm.runInContext(source.slice(source.indexOf("let generation"), source.indexOf("async function plan(")), context);
vm.runInContext("mission = 42", context);
async function test() {
  const run = () => context.job("plan", () => new Promise(resolve => { finish = resolve; }));
  const first = run();
  const pending = tick();
  await tick();
  assert.equal(calls, 1);
  finish();
  await first;
  const second = run();
  resolvePoll({mission_revision:42, preview:true, busy:true, incumbents:[1], assignments:[]});
  await pending;
  assert.equal(renders, 0);
  finish();
  await second;
}
test().catch(error => { console.error(error); process.exitCode = 1; });
