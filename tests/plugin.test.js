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
  p.api = async () => {};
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
  p.api = async () => {
    throw Error("offline");
  };
  await assert.rejects(approve, /offline/);
  p.api = async () => {};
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
