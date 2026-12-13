const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("node:module");
const load = Module._load;
Module._load = (name, ...args) =>
  name === "obsidian"
    ? { Plugin: class {}, ItemView: class {}, PluginSettingTab: class {} }
    : load(name, ...args);
const Plugin = require("../main");
Module._load = load;

function setup(items) {
  const p = new Plugin();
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

test("review previews load once and drafts follow the same attempt", async () => {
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
  const p = setup([]);
  let view, requests = 0;
  p.loadData = async () => ({});
  p.registerView = (_, factory) => { view = factory({}); };
  p.addRibbonIcon = p.addCommand = p.addSettingTab = () => {};
  await p.onload();
  const job = { id: "j", attempts: 1, status: "review", result: { items: [{ name: "Milk" }] } };
  p.api = async (path) => {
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
