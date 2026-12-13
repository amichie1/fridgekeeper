const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("node:module");
const load = Module._load;
const notices = [];
Module._load = (name, ...args) =>
  name === "obsidian"
    ? { Plugin: class {}, ItemView: class {}, PluginSettingTab: class {}, Notice: class { constructor(message) { notices.push(message); } } }
    : load(name, ...args);
const Plugin = require("../main");
Module._load = load;

const LegacyVault = require("./legacy-vault");
function setup(items) {
  const p = new LegacyVault();
  let raw = JSON.stringify({ items, custom: 42 });
  p.app = {
    vault: {
      getAbstractFileByPath: () => true,
      read: async () => raw,
      process: async (_, fn) => {
        raw = fn(raw);
      },
    },
  };
  p.api = async () => ({ claim: "test" });
  return p;
}
function editor(existingId, values = {}) {
  const item = {
    existingId,
    name: "Milk",
    date: "",
    dateType: "unknown",
    opened: "unknown",
    openedDate: "",
    brand: "",
    notes: "",
    ...values,
  };
  const fields = Object.fromEntries(
    Object.entries(item)
      .filter(([k]) => k !== "existingId")
      .map(([k, value]) => [k, { value }])
  );
  return { item, fields, include: { checked: true } };
}
test("partial and stale review preserves latest vault fields", async () => {
  const old = {
    id: "a",
    name: "Milk",
    brand: "B",
    notes: "keep",
    extra: 5,
    date: "2026-12-25",
    dateType: "printed",
    opened: "yes",
    openedDate: "2026-12-10",
  };
  const p = setup([old]);
  await p.approve({ id: "j" }, [editor("a")]);
  assert.deepEqual(await p.read(), {
    custom: 42,
    items: [old],
    appliedJobs: ["j"],
  });
});
test("finish retry and concurrent approvals apply once", async () => {
  const p = setup([]);
  const approve = () => p.approve({ id: "j" }, [editor()]);
  p.api = async (path) => {
    if (!path.endsWith("/finish")) return { claim: "test" };
    throw Error("offline");
  };
  await assert.rejects(approve, /offline/);
  assert.deepEqual((await p.read()).appliedJobs, ["j"]);
  p.api = async () => ({ claim: "test" });
  await Promise.all([approve(), approve(), p.approve({ id: "k" }, [editor()])]);
  assert.deepEqual(
    (await p.read()).items.map((i) => i.id),
    ["j-0", "k-0"]
  );
});
test("removed match cannot be resurrected", async () => {
  const p = setup([]);
  await assert.rejects(p.approve({ id: "j" }, [editor("gone")]));
  assert.deepEqual((await p.read()).items, []);
});
test("explicit candidate replaces a saved date and its type", async () => {
  const p = setup([{ id: "a", date: "2025-12-13", dateType: "estimated" }]);
  const entry = editor("a", { date: "2026-12-13", dateType: "printed" });
  entry.dateSelected = true;
  await p.approve({ id: "j" }, [entry]);
  const [item] = (await p.read()).items;
  assert.equal(item.date, "2026-12-13");
  assert.equal(item.dateType, "printed");
});
test("preserve newer notes and allow explicit edits", async () => {
  const p = setup([{ id: "a", notes: "newer", brand: "old" }]);
  const entry = editor("a", { notes: "stale", brand: "old" });
  entry.fields.brand.value = "updated";
  await p.approve({ id: "j" }, [entry]);
  const [item] = (await p.read()).items;
  assert.equal(item.notes, "newer");
  assert.equal(item.brand, "updated");
});
test("failed validation leaves inventory and job intact", async () => {
  const p = setup([]);
  let finished = false;
  p.api = async () => {
    finished = true;
  };
  await assert.rejects(
    p.approve({ id: "j" }, [editor(), editor(null, { name: "" })])
  );
  assert.deepEqual((await p.read()).items, []);
  assert.equal(finished, false);
});

test("stale review cannot write to the vault", async () => {
  const p = setup([{ id: "old", custom: "keep" }]);
  p.api = async (path) => {
    assert.equal(path, "/jobs/j/claim?attempt=2");
    throw Error("busy");
  };
  await assert.rejects(p.approve({ id: "j", attempts: 2 }, [editor()]), /busy/);
  assert.deepEqual(await p.read(), { custom: 42, items: [{ id: "old", custom: "keep" }] });
});

test("sell-by review preserves other fields and previous jobs", async () => {
  const p = setup([{ id: "a", name: "Kit", custom: 3 }]);
  await p.update((d) => { d.appliedJobs = ["previous"]; });
  await p.approve({ id: "j" }, [editor("a", { dateType: "sell-by", date: "2026-12-13" })]);
  const d = await p.read();
  assert.deepEqual(d.appliedJobs, ["previous", "j"]);
  assert.equal(d.items[0].dateType, "sell-by");
  assert.equal(d.items[0].custom, 3);
});

class Element {
  children = [];
  empty() { this.children = []; }
  createDiv(opts) { return this.createEl("div", opts); }
  createEl(tag, opts) {
    const child = Object.assign(new Element(), { tag }, opts);
    this.children.push(child);
    return child;
  }
  all() { return [this, ...this.children.flatMap((child) => child.all())]; }
}

test("review previews load once and drafts follow the same attempt", async () => {
  const p = new Plugin();
  p.app = { vault:{} };
  let view, requests = 0;
  p.loadData = async () => ({});
  p.registerView = (_, factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  const job = { id: "j", attempts: 1, status: "review", result: { items: [{ name: "Milk" }] } };
  p.api = async (path) => {
    if (path === "/capabilities") return {mode:"server", inventoryId:"db"};
    if (path === "/inventory") return {items:[], inventoryId:"db", revision:1};
    if (path === "/jobs") return [job];
    assert.equal(path, "/jobs/j/photos");
    requests++;
    return ["image"];
  };
  view.tab = "Inbox";
  view.contentEl = new Element();
  await view.render();
  const find = (text) => view.contentEl.all().find((el) => el.text === text);
  const photos = view.contentEl.all().find((el) => el.cls === "fk-photos");
  photos.open = true;
  await Promise.all([photos.ontoggle(), photos.ontoggle()]);
  await photos.ontoggle();
  assert.equal(requests, 1);
  assert.equal(photos.all().filter((el) => el.tag === "img").length, 1);
  const product = find("Product").children[0];
  product.value = "Almond milk";
  product.oninput();
  await view.render();
  assert.equal(find("Product").children[0].value, "Almond milk");
  job.attempts++;
  await view.render();
  assert.equal(find("Product").children[0].value, "Milk");
});

test("a vault edit during claim invalidates the draft", async () => {
  const saved = { id: "a", name: "Milk", notes: "before" };
  const p = setup([saved]);
  const entry = editor("a", saved);
  entry.baseline = JSON.stringify(saved);
  entry.fields.notes.value = "draft";
  p.api = async (path) => {
    if (path.includes("/claim")) await p.update(d => { d.items[0].notes = "latest"; });
    return { claim: "test" };
  };
  await assert.rejects(p.approve({ id: "j" }, [entry]), /Inventory changed/);
  assert.equal((await p.read()).items[0].notes, "latest");
});

test("failed cleanup never releases a saved job", async () => {
  const p = setup([]);
  const calls = [];
  p.api = async path => {
    calls.push(path);
    if (calls.length === 2) throw Error("offline");
    return { claim: "test" };
  };
  await assert.rejects(p.approve({ id: "j" }, [editor()]), /offline/);
  await p.approve({ id: "j" }, []);
  assert.deepEqual(calls, ["/jobs/j/claim?attempt=0", "/jobs/j/finish", "/jobs/j/finish"]);
});

test("mobile clarification selection survives a Today refresh and can be saved", async () => {
  const p = new Plugin();
  p.app = {vault:{}};
  const item = {id:"legacy",name:"Spinach",storage:"unknown",printedDates:{},extra:123};
  const question = {id:"q",key:"storage",text:"Where is this stored?"};
  const viewData = {item, active:true, version:1, group:"Needs clarification", questions:[question]};
  p.api = async (path,body) => {
    if (path === "/capabilities") return {mode:"server",inventoryId:"db"};
    if (path === "/inventory") return {inventoryId:"db",items:[viewData]};
    assert.equal(path,"/clarifications/q/answer");
    assert.equal(body.version,1);
    assert.equal(body.inventoryId,"db");
    assert.ok(body.operation);
    item.storage = body.answer;
    viewData.questions = [];
    viewData.version++;
  };
  let view;
  p.loadData = async () => ({custom:"keep"});
  p.registerView = (_,factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  view.contentEl = new Element();
  await view.render();
  const find = text => view.contentEl.all().find(e => e.text === text);
  const field = () => find("Where is this stored?").children[0];
  field().value = "refrigerator";
  field().oninput();
  await view.render();
  assert.equal(field().value,"refrigerator");
  await find("Save answer").onclick();
  const x = item;
  assert.equal(x.storage,"refrigerator");
  assert.equal(x.extra,123);
  assert.equal(p.cfg.custom,"keep");
});

test("offline cache contains read-only summaries scoped to the server and vault", async t => {
  const map = new Map();
  globalThis.localStorage = {getItem:k => map.get(k), setItem:(k,v) => map.set(k,v), removeItem:k => map.delete(k)};
  t.after(() => { delete globalThis.localStorage; });
  const p = new Plugin();
  p.app = {appId:"vault-a"};
  p.cfg = {api:"private",token:"secret"};
  p.remember({inventoryId:"db",items:[{active:true,group:"Use soon",item:{
    id:"id",name:"Milk",notes:"private notes",history:["private OCR"],photos:["private photo"]}}]});
  assert.equal(p.cached().items[0].item.name,"Milk");
  assert.doesNotMatch(JSON.stringify(p.cached()),/secret|private|history|photo|OCR/);
  p.cfg.api = "elsewhere";
  assert.equal(p.cached(),null);
  p.cfg.api = "private";
  p.clearCache();
  assert.equal(map.size,0);
});

test("vault migration reads original bytes without writing or inventing empty inventory", async () => {
  const p = new Plugin();
  const bytes = Buffer.from('\ufeff{"items":[], "unknown":9007199254740993}\n');
  p.app = {vault:{adapter:{exists: async () => true,readBinary:async () => bytes}}};
  assert.deepEqual(Buffer.from(await p.source(false),"base64"),bytes);
  await assert.rejects(p.source(true),/inventory found/);
  p.app.vault.adapter.exists = async () => false;
  await assert.rejects(p.source(false),/unavailable/);
  assert.deepEqual(JSON.parse(atob(await p.source(true))),{items:[]});
});

test("uncertain action retries reuse the operation ID without creating local writes", async () => {
  const p = new Plugin();
  p.app = {vault:{}};
  let view;
  p.loadData = async () => ({});
  p.registerView = (_,factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  view.snapshot = {inventoryId:"db"};
  view.render = async () => {};
  const calls = [];
  p.api = async (path,body) => {
    calls.push(body);
    if (calls.length === 1) throw Error("offline");
  };
  const retry = () => view.mutate("/inventory/a/actions",{version:2,action:"Freeze today"});
  await assert.rejects(retry(),/offline/);
  await retry();
  assert.deepEqual(calls[0],calls[1]);
});

test("offline dashboard labels stale data and disables uploads and edits", async () => {
  const p = new Plugin();
  p.app = {vault:{}};
  let view;
  p.loadData = async () => ({});
  p.registerView = (_,factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  p.api = async () => { throw Error("offline"); };
  p.cached = () => ({refreshed:1,items:[{active:true,group:"Use soon",item:{name:"Milk",storage:"refrigerator"}}]});
  view.contentEl = new Element();
  await view.render();
  const all = () => view.contentEl.all();
  assert.ok(all().some(el => /Offline.*read only.*stale/.test(el.text)));
  assert.ok(all().some(el => /Milk/.test(el.text)));
  assert.ok(!all().some(el => el.text === "Consumed" || el.tag === "input"));
  view.tab = "Capture";
  await view.render();
  assert.ok(!all().some(el => el.tag === "input" || el.text === "Queue photos"));
});

test("capture sends no vault snapshot and confirms only after server acknowledgement", async () => {
  const p = new Plugin();
  p.app = { vault:{} };
  let view, accept, upload;
  p.loadData = async () => ({});
  p.registerView = (_, factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  const ack = new Promise(resolve => { accept = resolve; });
  p.api = async (path,body) => {
    if (path === "/capabilities") return {mode:"server",inventoryId:"db"};
    if (path === "/inventory") return {inventoryId:"db",items:[]};
    if (path === "/jobs" && !body) return [];
    assert.equal(path,"/jobs");
    upload = body;
    return ack;
  };
  view.contentEl = new Element();
  view.tab = "Capture";
  await view.render();
  const controls = view.contentEl.all();
  controls.find(el => el.tag === "select").value = "Groceries";
  controls.find(el => el.attr?.type === "file").files = [new Blob(["synthetic"])];
  const before = notices.length;
  const submit = controls.find(el => el.text === "Queue photos").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(notices.length,before);
  assert.deepEqual(Object.keys(upload).sort(),["id","images","inventoryId","mode"]);
  assert.equal(upload.inventoryId,"db");
  accept({id:upload.id});
  await submit;
  assert.match(notices.at(-1),/Upload confirmed/);
});

test("phone editor collapses optional metadata and retains edited dates on refresh", async () => {
  const p = new Plugin();
  p.app = {vault:{}};
  let view;
  p.loadData = async () => ({});
  p.registerView = (_,factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  const card = {active:true, group:"Recently added", version:1, questions:[],
    item:{id:"a",name:"Kit",storage:"refrigerator",printedDates:{}}};
  p.api = async path => path === "/capabilities" ? {mode:"server",inventoryId:"db"} :
    {inventoryId:"db",items:[card]};
  view.contentEl = new Element();
  await view.render();
  const group = label => view.contentEl.all().find(el => el.tag === "details" && el.children[0]?.text === label);
  assert.ok(!group("Package and notes").open);
  assert.ok(!group("Printed dates").open);
  const field = () => group("Printed dates").all().find(el => el.text === "Sell by").children[0];
  field().value = "2026-12-13";
  field().oninput();
  await view.render();
  assert.ok(group("Printed dates").open);
  assert.equal(field().value,"2026-12-13");
  card.version++;
  await view.render();
  assert.ok(view.contentEl.all().some(el => el.text === "Discard draft"));
  assert.ok(!view.contentEl.all().some(el => el.text === "Save changes"));
});
