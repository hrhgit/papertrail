"""Run the reader's browser script in Node without starting the page."""

import json
import shutil
import subprocess

import pytest

from papertrail import web


def run_page(js, data=None):
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node to run the page script")
    script = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const dir = process.argv[1];
const page = fs.readFileSync(dir + "/app.js", "utf8");
const ctx = vm.createContext({
  console, navigator: {}, document: { querySelector: () => null },
  history: {}, sessionStorage: { getItem: () => null },
  URLSearchParams, input: JSON.parse(process.argv[2]),
});
vm.runInContext(fs.readFileSync(dir + "/syntax.js", "utf8"), ctx);
vm.runInContext(page.replace(/\nstart\(\);\s*$/, ""), ctx);
vm.runInContext(process.argv[3], ctx);
"""
    result = subprocess.run(
        [node, "-e", script, str(web.STATIC), json.dumps(data), js],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_find_step_displays_the_log_check_count():
    assert run_page("""
const counts = [0, 3, 12];
console.log(JSON.stringify(counts.map((checked) => buildSteps({
  stage: "find", log_search: { checked, total: 12 },
})[0].detail)));
""") == ["0 of 12 checked", "3 of 12 checked", "12 of 12 checked"]


def test_inferred_line_label_and_basis():
    rows = [
        {"kind": "inferred", "agent": "codex", "basis": "command"},
        {"kind": "inferred", "agent": "claude-code", "basis": "nearby"},
    ]
    assert run_page("console.log(JSON.stringify(input.map(r => [kindLabel(r), kindTip(r)])))", rows) == [
        ["Likely Codex", "A command in this session named the file"],
        ["Likely Claude Code", "Nearest edit to this file by this session"],
    ]


@pytest.mark.parametrize("path,source,expected", [
    ("example.js", """\
function f() {}
async function waitForIt() {
if (ready) {
  foo(bar) {
  }
}
for (;;) {}
while (ready) {}
switch (value) {}
try {} catch (error) {}
// } ignored

return "}";
}
const arrow = () => {}
const asyncArrow = async (a) => {}
const expression = function () {}
const named = function inner() {}
export function namedExport() {}
export default function primary() {}
export const exported = () => {}
class Box {
constructor() {}
static make() {}
async fill() {}
get value() {}
set value(v) {}
work() {
  foo(bar) {
  }
  function nested() {}
}
}
const obj = {
  shorthand() {},
  async fetch() {},
  get value() {},
};
  foo(bar) {
  }
""", [
        ["f", "function", 1, 1, 0], ["waitForIt", "function", 2, 14, 0],
        ["arrow", "function", 15, 15, 0], ["asyncArrow", "function", 16, 16, 0],
        ["expression", "function", 17, 17, 0], ["named", "function", 18, 18, 0],
        ["namedExport", "function", 19, 19, 0], ["primary", "function", 20, 20, 0],
        ["exported", "function", 21, 21, 0], ["Box", "class", 22, 33, 0],
        ["constructor", "constructor", 23, 23, 1], ["make", "method", 24, 24, 1],
        ["fill", "method", 25, 25, 1], ["value", "method", 26, 26, 1],
        ["value", "method", 27, 27, 1], ["work", "method", 28, 32, 1],
        ["nested", "function", 31, 31, 2], ["shorthand", "method", 35, 35, 0],
        ["fetch", "method", 36, 36, 0], ["value", "method", 37, 37, 0],
    ]),
    ("example.ts", """\
export default function () {}
export class Box<T> {
  public static async read(
    key: string = makeKey(")"),
  ): Promise<string> {
    return key;
  }
}
export const from = async (v: string): Promise<string> => {
  return v;
}
""", [
        ["default", "function", 1, 1, 0], ["Box", "class", 2, 8, 0],
        ["read", "method", 3, 7, 1], ["from", "function", 9, 11, 0],
    ]),
    ("example.go", """\
func F() {}
func (r *T) M(
    value int,
    more func() int,
) (int, error) {
// } ignored

return value + more(), nil
}
type T struct {}
type I interface {
    Read() int
}
func Next() {}
""", [
        ["F", "func", 1, 1, 0], ["M", "func", 2, 9, 0],
        ["T", "type", 10, 10, 0], ["I", "type", 11, 13, 0],
        ["Next", "func", 14, 14, 0],
    ]),
    ("Example.java", """\
public class Example {
    public Example() {}
    @Override
    public static <T> List<T> f(
        T value
    ) throws IOException {
// } ignored

    if (ready) {}
    for (;;) {}
    while (ready) {}
    switch (value) {}
    try {} catch (Exception error) {}
    synchronized (lock) {}
    new Foo(value) {
    };
    return foo(value);
    }
    void next() {}
}
interface Contract {
    List<String> read();
}
""", [
        ["Example", "class", 1, 20, 0], ["Example", "constructor", 2, 2, 1],
        ["f", "method", 4, 18, 1], ["next", "method", 19, 19, 1],
        ["Contract", "interface", 21, 23, 0], ["read", "method", 22, 22, 1],
    ]),
    ("example.py", """\
class Box:
    def method(self):
        def nested():
            pass

        return nested()
def next():
    pass
""", [
        ["Box", "class", 1, 6, 0], ["method", "def", 2, 6, 1],
        ["nested", "def", 3, 4, 2], ["next", "def", 7, 8, 0],
    ]),
])
def test_outline_names_and_ranges(path, source, expected):
    actual = run_page("""
const { path, lines } = input;
console.log(JSON.stringify(outlineOf({ path, lines }).map(
  ({ name, kind, line, end, depth }) => [name, kind, line, end, depth],
)));
""", {"path": path, "lines": source.splitlines()})
    assert actual == expected, actual


def test_browser_history_restores_panels_and_edit_targets():
    assert run_page("""
const assert = (condition, message) => { if (!condition) throw Error(message); };
(async () => {
  const entries = [{ data: { i: 0 }, hash: "" }];
  let at = 0, pushes = 0;
  globalThis.location = { hash: "" };
  Object.defineProperty(history, "state", { get: () => entries[at].data });
  history.replaceState = (data, _, hash = location.hash) => {
    location.hash = hash;
    entries[at] = { data: JSON.parse(JSON.stringify(data)), hash };
  };
  history.pushState = (data, _, hash) => {
    entries.splice(++at);
    pushes++;
    history.replaceState(data, "", hash);
  };
  const travel = async (offset) => {
    at += offset;
    location.hash = entries[at].hash;
    await restoreHash();
    await Promise.resolve();
  };

  const elements = new Map();
  document.getElementById = (id) => {
    if (!elements.has(id)) elements.set(id, {
      querySelector: () => null, replaceChildren() {}, setAttribute() {}, scrollIntoView() {},
    });
    return elements.get(id);
  };
  document.querySelectorAll = () => [];
  globalThis.CSS = { escape: (value) => value };
  h = () => ({ replaceChildren() {} });
  icon = () => null;
  dots = () => null;
  renderFile = renderTabs = renderFiles = renderCrossings = renderSessions = markSelected = record = () => {};
  setPanel = redrawGap = () => {};

  const stops = [
    { kind: "agent", session: "first", edit: "e1", chain: ["h1"] },
    { kind: "agent", session: "second", edit: "e2", chain: ["h2"] },
  ];
  const file = (path) => ({
    path, lines: Array(50).fill("code"), tracks: [],
    gaps: [{ after: 4, kind: "agent", session: "first", edit: "cut", removed: 1,
      text: "gone", wrote: [{ kind: "agent", session: "second", edit: "wrote", lines: 1 }] }],
  });
  let lastChat = null;
  showConversation = async (_, id, target) => { lastChat = { id, target }; };
  let lateTrace;
  api = async (route, args) => {
    if (route === "file") return file(args.path);
    if (route === "gap-trace") return { rows: file(args.path).gaps };
    if (route === "trace" && args.line === 3) return new Promise((resolve) => { lateTrace = resolve; });
    return { rows: stops, ...args };
  };
  state.workspace = { project: "/demo" };
  state.sessions = new Map([["first", {}], ["second", {}]]);

  await openFile("/demo/a.js", 2);
  await openSession("second", { edit: "target", prompt: "2025-01-02" });
  assert(pushes === 0 && history.state.panel.id === "second", "same-position chat must replace");
  selectLine(40);
  await travel(-1);
  assert(state.line === 2 && state.focus === "second", "line and focus restored");
  assert(lastChat.id === "second" && lastChat.target.edit === "target" &&
    lastChat.target.prompt === "2025-01-02" && state.backTo.line === 2, "chat target restored");
  await travel(1);
  assert(state.line === 40 && state.panel.view === "trace", "forward restored line trace");

  selectLine(40, { span: { line: 40, end: 44, name: "f", kind: "function" } });
  await Promise.resolve();
  showStop(1);
  await openFile("/demo/b.js", 1);
  await travel(-1);
  assert(state.file.path === "/demo/a.js" && state.trace.span.end === 44, "span restored across files");
  assert(lastChat.id === "second" && lastChat.target.edit === "e2", "chosen span edit restored");
  await travel(1);
  assert(state.file.path === "/demo/b.js" && state.panel.view === "trace", "forward across files");

  selectGap(4, { open: true });
  let pickWriter;
  h = (tag, attrs) => {
    if (tag === "button" && attrs?.class === "writer") pickWriter = attrs.onclick;
    return { replaceChildren() {} };
  };
  await Promise.resolve();
  renderTraceView();
  pickWriter();
  await openFile("/demo/c.js", null, { keepPanel: true });
  await openFile("/demo/d.js", 20);
  await travel(-1);
  assert(state.file.path === "/demo/c.js" && state.line == null, "location restored apart from panel");
  assert(state.trace.gap === 4 && lastChat.id === "second" && lastChat.target.edit === "wrote",
    "deletion's writer and original edit restored");

  history.replaceState({ i: at }, "", "#file=/demo/c.js&line=5");
  await restoreHash();
  await Promise.resolve();
  assert(state.line === 5 && state.panel.view === "trace" && lastChat.id === "first",
    "old entry falls back to the line trace");
  selectLine(3);
  await openSession("second");
  lateTrace({ rows: stops });
  await Promise.resolve();
  await Promise.resolve();
  assert(state.panel.view === "conversation" && !state.trace && lastChat.id === "second",
    "late trace does not replace a newer conversation at the same line");
  assert(pushes === 4 && entries.length === 5, "restores and panel changes do not push entries");
  console.log(JSON.stringify(true));
})();
""")


def test_background_status_preserves_the_reader_and_its_hover_tip():
    assert run_page("""
const label = { textContent: "" };
const meter = { firstChild: { style: {} }, setAttribute() {} };
const progress = { hidden: true, querySelector: (selector) => selector === ".meter" ? meter : label };
const retry = { hidden: true };
const warning = { hidden: true };
const popover = { hidePopover() {} };
const details = { rows: [], replaceChildren(...rows) { this.rows = rows; } };
const rebuild = { hidden: true };
const tip = { hidden: false, textContent: "Current line" };
document.getElementById = (id) => ({
  "history-progress": progress, "history-incomplete": retry, "status-tip": tip,
  "import-warning": warning, "import-issues-pop": popover, "import-issues-list": details, "import-rebuild": rebuild,
})[id];
h = (tag, props, text) => text;
state.workspace = { project: "/demo", ready: true, complete: false };
const full = { running: true, phase: "full", stage: "read", elapsed: 30, fraction: 0.44, sources: [
  { name: "codex", files: 5, read_files: 2, bytes: 1000000, read_bytes: 440000 },
] };
state.building = true;
updateBuild(full);
const running = [progress.hidden, retry.hidden, tip.textContent, label.textContent, progress.title, quickBuildRunning()];
state.building = false;
updateBuild({ phase: "cancelled", running: false });
const stopped = [progress.hidden, retry.hidden, tip.textContent];
state.workspace.complete = true;
state.workspace.import_issues = [{source: "codex", code: "compressed_rollout_without_zstd", count: 3}];
renderHistoryStatus();
console.log(JSON.stringify([running, stopped, retry.hidden, warning.hidden, details.rows, rebuild.hidden]));
""") == [
        [False, True, "Current line", "Reading older logs… 42% · ~40 s left",
         "Codex — 2 of 5 files · 440 KB of 1 MB", False],
        [True, False, "Current line"],
        True, False, ["Skipped 3 compressed logs from Codex. Install zstd or run Paper Trail with Python 3.14+, then rebuild."], False,
    ]


@pytest.mark.parametrize("issues, message", [
    ([], "History complete"),
    ([{"source": "codex", "code": "unreadable_rollout", "count": 1}], "History built with gaps"),
])
def test_build_poll_switches_to_reader_and_refreshes_it_on_completion(issues, message):
    assert run_page("""
const stages = [];
const phase = (phase, ready, complete) => ({project:"/demo", phase, ready, complete, running:phase !== "done"});
state.workspace = {project:"/demo", ready:false, complete:false};
globalThis.setTimeout = (callback) => { callback(); };
showUnbuilt = async () => { stages.push("build screen"); };
loadOverview = async ({preserve}) => {
  stages.push(["overview", state.workspace.complete, preserve]);
  state.overview = { complete: state.workspace.complete };
};
const next = [phase("full", true, false), {...phase("done", true, true), result: {import_issues: input}}];
api = async () => next.shift();
updateBuild = (status) => stages.push([status.phase, quickBuildRunning()]);
renderHistoryStatus = () => {};
rememberFolder = () => {};
toast = (message) => stages.push(message);
followBuild(phase("quick", false, false)).then(() => console.log(JSON.stringify([stages, state.workspace.import_issues])));
""", issues) == [[
        "build screen", ["quick", True], ["overview", False, True], ["full", False],
        message, ["overview", True, True],
    ], issues]


@pytest.mark.parametrize("route", ["trace", "gap-trace"])
def test_stale_history_response_shows_a_rebuild_message(route):
    assert run_page("""
const path = "/demo/example.py";
state.file = {path, lines: ["line"], status: "current", digest: "open-file"};
state.panel = input === "trace" ? {path, line: 1} : {path, gap: 1};
state.gapsAt.set(1, [{after: 1, session: "old"}]);
const output = [];
api = async (route, params) => {
  output.push([route, params.digest]);
  return {stale: true, rows: []};
};
showStaleHistory = () => output.push("rebuild");
openFile = async (path, _, options) => output.push(["refresh", path, options.refresh]);
record = () => output.push("record");
renderTraceView = () => output.push("trace");
const load = input === "trace" ? loadTrace : loadGapTrace;
load(state.panel).then(() => console.log(JSON.stringify(output)));
""", route) == [[route, "open-file"], "rebuild", ["refresh", "/demo/example.py", True]]


@pytest.mark.parametrize("flag", ["stale", "reload"])
def test_outdated_inline_deletions_refresh_the_open_file_once(flag):
    assert run_page("""
const file = state.file = {path: "/demo/example.py", digest: "before", lines: ["line"]};
let release;
const loading = new Promise((resolve) => { release = resolve; });
const requests = [];
const refreshes = [];
api = async (route, params) => {
  requests.push([route, params.id, params.digest]);
  return {[input]: true, text: null};
};
openFile = async (path, _, options) => {
  refreshes.push([path, options.refresh]);
  await loading;
};
const gaps = [{id: "first", after: 1}, {id: "second", after: 1}];
Promise.all(gaps.map((gap) => loadGapText(file, gap))).then(() => {
  const warnings = gaps.map((gap) => gap.bodyWarning[input] && !gap.bodyReady);
  release();
  console.log(JSON.stringify([requests, refreshes, warnings]));
});
""", flag) == [
        [["deleted", "first", "before"], ["deleted", "second", "before"]],
        [["/demo/example.py", True]],
        [True, True],
    ]


@pytest.mark.parametrize("stale_first", [False, True])
def test_deletion_panel_fetches_only_selected_text_and_refreshes_for_stale_results(stale_first):
    assert run_page("""
const file = {path: "/demo/example.py", digest: "before"};
state.file = {...file};
const earlier = {id: "first", after: 1};
const chosen = {id: "second", after: 1};
state.panel = {view: "trace", path: file.path, gap: 1};
state.trace = {gapFile: file, stops: [earlier, chosen]};
const box = {replaceChildren() {}};
let release;
const slow = new Promise(resolve => { release = resolve; });
const requests = [];
const shown = [];
const refreshes = [];
h = () => ({});
api = async (route, params) => {
  requests.push([route, params.id, params.digest]);
  return params.id === earlier.id ? slow : {text: "second line"};
};
showConversation = (_, session, target) => shown.push([session, [...target.del]]);
openFile = async (path, _, options) => refreshes.push([path, options.refresh]);
(async () => {
  const first = showGapConversation(box, earlier, "older", {}, "del");
  const initial = requests.slice();
  await showGapConversation(box, chosen, "chosen", {}, "del");
  release(input ? {stale: true, text: null} : {text: "first line"});
  await first;
  console.log(JSON.stringify([initial, requests, shown, refreshes]));
})();
""", stale_first) == [
        [["deleted", "first", "before"]],
        [["deleted", "first", "before"], ["deleted", "second", "before"]],
        [["chosen", ["second line"]]],
        [["/demo/example.py", True]] if stale_first else [],
    ]


def test_deletion_panel_shows_text_load_errors():
    assert run_page("""
const file = {path: "/demo/example.py", digest: "before"};
state.panel = {view: "trace", path: file.path, gap: 1};
state.trace = {gapFile: file};
const messages = [];
const box = {replaceChildren(message) { messages.push(message); }};
h = (tag, attrs, text) => text;
api = async () => { throw new Error("Deletion text could not be loaded"); };
showConversation = () => messages.push("show conversation");
showGapConversation(box, {id: "missing", after: 1}, "writer", {}, "del")
  .then(() => console.log(JSON.stringify(messages)));
""") == ["Loading the conversation…", "Deletion text could not be loaded"]


BUILD_REFRESH_PAGE = """
const panelBox = {scrollTop: 40};
const chatBox = {scrollTop: 150};
document.getElementById = (id) => ({"panel":panelBox, "chat-body":chatBox})[id];
state.workspace = {project:"/demo", ready:true, complete:false};
state.overview = {complete:false};
const overview = {project:"/demo", complete:true, home:"/", sessions:[], files:[], crossings:[]};
const file = (path, status="current") => ({path, status, tracks:[], lines:["one", "two"], gaps:[]});
state.file = file("/demo/a.py", "untracked");
for (const init of [
  () => renderHistoryStatus = () => {},
  () => record = () => {},
  () => buildEntries = () => [],
  () => renderSummary = () => {},
  () => renderFiles = () => {},
  () => renderCrossings = () => {},
  () => renderSessions = () => {},
  () => addTab = () => {},
  () => ensureExpanded = () => {},
  () => renderFile = () => {},
  () => renderTabs = () => {},
  () => markFileRow = () => {},
  () => markSelected = () => {},
  () => writeHash = () => {},
]) init();
"""


@pytest.mark.parametrize("selection", ["line", "deletion", "outline"])
def test_build_refresh_reloads_selected_history_panel(selection):
    assert run_page(BUILD_REFRESH_PAGE + """
const calls = [];
const reload = file("/demo/a.py");
const deletion = {after: 0, session:"new"};
state.line = 2;
switch (input) {
  case "line":
    state.panel = {view:"trace", path:reload.path, line:2, text:"two"};
    break;
  case "deletion":
    state.line = null;
    state.gap = 0;
    reload.gaps = [deletion];
    state.panel = {view:"trace", path:reload.path, gap:0};
    break;
  case "outline":
    state.panel = {view:"span", path:reload.path, span:{line:2, end:2, name:"example"}};
}
api = async (name, params) => {
  calls.push(name);
  if (name === "overview") return overview;
  if (name === "tree") return {};
  if (name === "file") return reload;
  if (name === "trace") return {rows:[{chain:["edit"], kind:"agent", session:"new"}]};
  if (name === "gap-trace") return {rows:reload.gaps};
  if (name === "span") return {rows:[{kind:"agent", session:"new"}], end:2};
};
h = () => ({});
setPanel = () => { panelBox.scrollTop = chatBox.scrollTop = 0; };
renderTraceView = async () => {
  await Promise.resolve();
  chatBox.scrollTop = 0;
};
loadOverview({preserve:true}).then(() => {
  const loaded = state.trace?.stops[0]?.session === "new";
  console.log(JSON.stringify([loaded, calls.filter(n => ["trace","gap-trace","span"].includes(n)), panelBox.scrollTop, chatBox.scrollTop]));
});
""", selection) == [True, {"line": ["trace"], "deletion": ["gap-trace"], "outline": ["span"]}[selection], 40, 150]


def test_build_refresh_does_not_swallow_a_delayed_file_click():
    assert run_page(BUILD_REFRESH_PAGE + """
const requests = [];
let release;
const delayed = new Promise(resolve => { release = resolve; });
api = async (name, params) => {
  if (name === "overview") return overview;
  if (name === "tree") return {};
  const path = params.path;
  requests.push(path);
  return requests.length === 1 ? delayed : file(path);
};
showPanel = () => {};
(async () => {
  const click = openFile("/demo/b.py");
  const refresh = loadOverview({preserve:true});
  // Let the overview finish while the file request is still in flight.
  for (let i = 0; i < 8; i++) await Promise.resolve();
  release(file("/demo/b.py", "untracked"));
  await Promise.all([click, refresh]);
  console.log(JSON.stringify([state.file.path, state.file.status, requests]));
})();
""") == ["/demo/b.py", "current", ["/demo/b.py", "/demo/b.py"]]
