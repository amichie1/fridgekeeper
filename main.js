const {
  Plugin,
  ItemView,
  Notice,
  requestUrl,
  PluginSettingTab,
  Setting,
} = require("obsidian");
const TYPE = "fridgekeeper";
const dateTypes = {
  "best-by": "Best by", "sell-by": "Sell by", "use-by": "Use by",
  expiration: "Expiration", printed: "Printed", cooked: "Cooked",
  opened: "Opened", estimated: "Estimated", unknown: "Unknown",
  "packed-on": "Packed on", harvested: "Harvested",
};
const printed = ["use-by", "expiration", "best-by", "sell-by", "packed-on", "harvested", "printed"];
const storageOptions = ["unknown", "refrigerator", "freezer", "pantry"];
const dates = {
  purchaseDate: "Purchased", addedDate: "Added", trackingStart: "Tracking started",
  openedDate: "Opened", cookedDate: "Cooked", frozenDate: "Frozen",
  thawingDate: "Started thawing", thawedDate: "Fully thawed", mealDate: "Planned meal",
};
module.exports = class extends Plugin {
  async onload() {
    this.cfg = Object.assign({ api: "", token: "" }, await this.loadData());
    this.registerView(TYPE, (l) => new Dashboard(l, this));
    this.addRibbonIcon("refrigerator", "FridgeKeeper", () => this.open());
    this.addCommand({
      id: "open",
      name: "Open dashboard",
      callback: () => this.open(),
    });
    this.addSettingTab(new Settings(this.app, this));
  }
  async open() {
    const l =
      this.app.workspace.getLeavesOfType(TYPE)[0] ||
      this.app.workspace.getLeaf(true);
    await l.setViewState({ type: TYPE, active: true });
    this.app.workspace.revealLeaf(l);
  }
  get cacheKey() {
    return "fridgekeeper-cache/" + (this.app.appId || this.app.vault.getName?.()) + "/" + this.cfg.api;
  }
  clearCache() {
    const storage = globalThis.localStorage;
    const id = storage?.getItem(this.cacheKey);
    if (id) storage.removeItem(this.cacheKey + "/" + id);
    storage?.removeItem(this.cacheKey);
  }
  cached() {
    try {
      const storage = globalThis.localStorage;
      const id = storage?.getItem(this.cacheKey);
      const data = id && JSON.parse(storage.getItem(this.cacheKey + "/" + id));
      return data?.inventoryId === id && data && this.cfg.token ? data : null;
    } catch { return null; }
  }
  remember(snapshot) {
    const { inventoryId, day, items } = snapshot;
    const summary = items.map(({ active, group, item }) => {
      const { name, quantity, storage, reminderDate, reminderReason, lifecycleStatus } = item;
      return { active, group, item: { name, quantity, storage, reminderDate, reminderReason, lifecycleStatus } };
    });
    const data = { inventoryId, day, items: summary, refreshed: Date.now() };
    const storage = globalThis.localStorage;
    if (storage && storage.getItem(this.cacheKey) !== inventoryId) this.clearCache();
    storage?.setItem(this.cacheKey + "/" + inventoryId, JSON.stringify(data));
    storage?.setItem(this.cacheKey, inventoryId);
  }
  async source(empty) {
    const adapter = this.app.vault.adapter;
    const path = "FridgeKeeper/inventory.json";
    if (await adapter.exists(path)) {
      if (empty) throw Error("Vault inventory found. Preview the file instead.");
      return encodeBytes(await adapter.readBinary(path));
    }
    if (!empty) throw Error("Inventory unavailable. Check LiveSync before continuing.");
    return btoa('{"items":[]}');
  }
  async api(path, body, importToken) {
    if (!this.cfg.api || !this.cfg.token)
      throw Error("Configure API URL and token in settings");
    const r = await requestUrl({
      url: this.cfg.api.replace(/\/$/, "") + path,
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + this.cfg.token,
        ...(importToken ? { "X-Import-Token": importToken } : {}) },
      contentType: "application/json",
      body: body === undefined ? undefined : JSON.stringify(body),
      throw: false,
    });
    if (r.status >= 400) {
      const detail = r.json?.detail;
      const error = Error(typeof detail === "string" ? detail : "Request failed (" + r.status + ")");
      error.status = r.status;
      throw error;
    }
    return r.json;
  }
};
class Settings extends PluginSettingTab {
  constructor(a, p) {
    super(a, p);
    this.p = p;
  }
  display() {
    this.containerEl.empty();
    for (const [k, label] of [
      ["api", "FridgeKeeper API URL"],
      ["token", "API token"],
    ])
      new Setting(this.containerEl).setName(label).addText((t) => {
        if (k === "token") t.inputEl.type = "password";
        t.setValue(this.p.cfg[k]).onChange(async (v) => {
          this.p.clearCache();
          this.p.cfg[k] = v.trim();
          await this.p.saveData(this.p.cfg);
        });
      });
  }
}
async function encode(f) {
  return encodeBytes(await f.arrayBuffer());
}
function encodeBytes(bytes) {
  const b = new Uint8Array(bytes);
  let s = "";
  for (let i = 0; i < b.length; i += 8192)
    s += String.fromCharCode(...b.subarray(i, i + 8192));
  return btoa(s);
}
class Dashboard extends ItemView {
  constructor(l, p) {
    super(l);
    this.p = p;
    this.tab = "Today";
    this.drafts = new Map();
    this.pending = new Map();
  }
  getViewType() {
    return TYPE;
  }
  getDisplayText() {
    return "FridgeKeeper";
  }
  getIcon() {
    return "refrigerator";
  }
  async onOpen() {
    await this.render();
  }
  button(e, label, fn) {
    const b = e.createEl("button", { text: label });
    b.onclick = async () => {
      b.disabled = true;
      try {
        await fn();
      } catch (err) {
        new Notice(String(err), 10000);
        if (err.status === 409) await this.render();
      } finally {
        b.disabled = false;
      }
    };
    return b;
  }
  async mutate(path, values, key) {
    const body = { ...values, inventoryId: this.snapshot.inventoryId };
    const request = JSON.stringify([path, body]);
    if (!this.pending.has(request)) this.pending.set(request, crypto.randomUUID());
    try {
      await this.p.api(path, { ...body, operation: this.pending.get(request) });
    } catch (err) {
      if (err.status && err.status < 500) this.pending.delete(request);
      throw err;
    }
    this.pending.delete(request);
    this.drafts.delete(key);
    await this.render();
  }
  inventory(area, items, offline) {
    const groups = new Map((this.tab === "Today"
      ? ["Use soon", "Needs clarification", "Consider thawing", "Recently added"]
      : ["Active", "History"]).map(label => [label, []]));
    for (const view of items) {
      const group = this.tab === "Inventory" ? (view.active ? "Active" : "History") : view.group;
      groups.get(group)?.push(view);
    }
    for (const [label, entries] of groups) {
      if (!entries.length && this.tab === "Today" && items.some(v => v.group)) continue;
      const section = label === "History" ? area.createEl("details") : area;
      section.createEl(label === "History" ? "summary" : "h3", { text: label + " · " + entries.length });
      entries.sort((a,b) => (a.item.reminderDate || "z").localeCompare(b.item.reminderDate || "z"));
      for (const view of entries) this.card(section, view, offline);
    }
  }
  card(area, { item:x, active, questions, version, canUndo }, offline) {
    const row = area.createDiv({ cls: "fk-item" });
    row.createEl("strong", { text: (x.name || "Unnamed food") + " × " + (x.quantity || 1) });
    row.createEl("p", { text: x.storage + " · " + (active ? x.reminderReason ?
      x.reminderReason + " · " + x.reminderDate : "No reminder scheduled" : x.lifecycleStatus) });
    if (offline) return;
    const key = "item/" + x.id;
    const path = "/inventory/" + encodeURIComponent(x.id);
    const draft = this.drafts.get(key) || { version, edits: {} };
    this.drafts.set(key, draft);
    const save = (action, changes = {}) => this.mutate(path + "/actions", { version, action, changes }, key);
    const discard = async () => { this.drafts.delete(key); await this.render(); };
    if (draft.version !== version && Object.keys(draft.edits).length) {
      row.createEl("p", { text: "Changed on another device. Compare your draft with the current values." });
      for (const [k,v] of Object.entries(draft.edits))
        row.createEl("p", { text: k + " · draft " + v + " · current " + (x.printedDates?.[k] ?? x[k] ?? "unknown") });
      this.button(row, "Discard draft", discard);
      return;
    }
    draft.version = version;
    if (!active) {
      this.button(row, "Restore", () => save("Restore"));
      return;
    }
    const options = { storage: storageOptions, category: ["other","fresh spinach","fresh strawberries","deli meat","leftovers","produce","dairy","meat"],
      opened: ["unknown","yes","no"], wasFrozen: ["unknown","yes","no"] };
    const field = (parent, k, text) => {
      const label = parent.createEl("label", { text });
      const value = printed.includes(k) ? x.printedDates[k] : x[k];
      const input = options[k] ? label.createEl("select") :
        label.createEl("input", { attr: { type: k in dates || printed.includes(k) ? "date" : "text" } });
      for (const v of options[k] || []) input.createEl("option", { text: v, attr: { value: v } });
      input.value = Object.hasOwn(draft.edits,k) ? draft.edits[k] || "" : value ?? options[k]?.[0] ?? "";
      input.oninput = input.onchange = () => { draft.edits[k] = input.value || null; };
    };
    const commit = () => save("Corrected", draft.edits);
    const q = questions[0];
    if (q) {
      const answer = (value, skip = false) => this.mutate("/clarifications/" + q.id + "/answer",
        { version, answer:value ?? null, skip }, key);
      field(row, q.key, q.text);
      for (const candidate of q.choices || [])
        this.button(row, candidate, () => answer(candidate));
      if (q.key === "frozenDate" && x.storage !== "freezer")
        this.button(row, "Never frozen", () => answer("never"));
      this.button(row, "Save answer", () => answer(draft.edits[q.key]));
      this.button(row, "Unknown / skip", () => answer(null, true));
    }
    const actions = row.createEl("details");
    actions.createEl("summary", { text: "Update food" });
    for (const action of ["Opened today","Freeze today","Already frozen","Start thawing","Fully thawed",
      "Move to refrigerator","Consumed","Discarded","Remind me later", ...(canUndo ? ["Undo intake"] : [])])
      this.button(actions, action, () => save(action));
    const edit = row.createEl("details");
    edit.open = !!draft.expanded;
    edit.ontoggle = () => { draft.expanded = edit.open; };
    edit.createEl("summary", { text: "Edit food and dates" });
    const fields = (parent, labels) => {
      for (const [k,label] of Object.entries(labels))
        if (k !== q?.key) field(parent, k, label);
    };
    fields(edit, { name:"Product", quantity:"Quantity", category:"Category", storage:"Storage" });
    for (const [title, labels] of [
      ["Storage and meal dates", { opened:"Opened?", wasFrozen:"Previously frozen?", ...dates }],
      ["Printed dates", Object.fromEntries(printed.map(k => [k,dateTypes[k]]))],
      ["Package and notes", { brand:"Brand", packageSize:"Package size", storageInstructions:"Storage instructions",
        openedShelfLifeMin:"Days after opening (minimum)", openedShelfLifeMax:"Days after opening (maximum)", notes:"Notes" }],
    ]) {
      const group = edit.createEl("details");
      group.createEl("summary", { text:title });
      group.open = Object.keys(labels).some(k => Object.hasOwn(draft.edits,k));
      fields(group, labels);
    }
    this.button(edit, "Save changes", commit);
    this.button(edit, "Discard draft", discard);
    const evidence = row.createEl("details");
    evidence.createEl("summary", { text: "History and evidence" });
    evidence.ontoggle = async () => {
      if (!evidence.open || evidence.loaded) return;
      evidence.loaded = true;
      try {
        const detail = await this.p.api(path);
        evidence.createEl("pre", { text: JSON.stringify(detail, null, 2) });
      } catch (err) {
        evidence.loaded = false;
        new Notice(String(err));
      }
    };
  }
  capture(area) {
    const mode = area.createEl("select");
    for (const m of ["Groceries", "Homemade meal", "Fridge scan"])
      mode.createEl("option", { text: m });
    const input = area.createEl("input", {
      attr: { type: "file", accept: "image/*", multiple: "" },
    });
    let id = crypto.randomUUID();
    input.onchange = () => {
      id = crypto.randomUUID();
    };
    area.createEl("p", { text: "For one package, select the front and date label together." });
    this.button(area, "Queue photos", async () => {
      const files = Array.from(input.files);
      if (!files.length) throw Error("Choose photos first");
      const images = [];
      for (const f of files) images.push(await encode(f));
      await this.p.api("/jobs", {
        id,
        mode: mode.value,
        images,
        inventoryId: this.snapshot.inventoryId,
      });
      new Notice("Upload confirmed. You can close Obsidian.");
      this.tab = "Inbox";
      await this.render();
    });
    area.createEl("p", { text: "Keep Obsidian open until upload is confirmed." });
  }
  async inbox(area) {
    const jobs = await this.p.api("/jobs");
    if (!jobs.length) area.createEl("p", { text: "Inbox is clear." });
    for (const j of jobs) {
      const row = area.createDiv({ cls: "fk-item" });
      const path = "/jobs/" + encodeURIComponent(j.id);
      const status = { queued:"Waiting to scan", processing:"Reading photos", review:"Check packages", failed:"Scan incomplete" };
      row.createEl("strong", { text: status[j.status] || "Photo upload" });
      if (j.status === "failed") row.createEl("p", { text: "Recognition failed. Try again or dismiss." });
      if (!["review","failed"].includes(j.status)) continue;
      if (!j.resolved?.length) {
        const retry = dismiss => this.mutate(path + "/reprocess", { attempt:j.attempts || 0, dismiss });
        const tools = j.status === "review" ? row.createEl("details") : row;
        if (tools !== row) tools.createEl("summary", { text:"More options" });
        this.button(tools, "Reprocess photos", () => window.confirm("Replace this review and any draft changes?") && retry(false));
        this.button(tools, "Dismiss upload", () => window.confirm("Dismiss this upload?") && retry(true));
      }
      if (j.status !== "review") continue;
      const photos = row.createEl("details", { cls: "fk-photos" });
      photos.createEl("summary", { text: "Photo previews" });
      let loading = false;
      photos.ontoggle = async () => {
        if (!photos.open || loading) return;
        loading = true;
        try {
          const images = await this.p.api(path + "/photos");
          for (const [i, photo] of images.entries()) {
            const preview = photos.createEl("button", { cls: "fk-preview" });
            preview.createEl("img", {
              attr: { src: "data:image/jpeg;base64," + photo, alt: "Photo " + (i + 1) },
            });
            preview.onclick = () => preview.classList.toggle("expanded");
          }
        } catch (err) {
          loading = false;
          new Notice(String(err));
        }
      };
      const evidence = row.createEl("details");
      evidence.createEl("summary", { text: "Recognition and label readings" });
      evidence.createEl("pre", { text: JSON.stringify(j.result, null, 2) });
      if (j.result?.dateEvidence?.length)
        this.button(evidence, "Show date crops", async () => {
          for (const crop of await this.p.api(path + "/crops"))
            evidence.createEl("img", { attr:{ src:"data:image/jpeg;base64," + crop.image, alt:"Label " + crop.id } });
        });
      for (const [i, item] of (j.result?.items || []).entries()) {
        if (j.resolved?.includes(i)) continue;
        const key = j.id + "/" + j.attempts + "/" + i;
        const box = row.createDiv({ cls: "fk-item" });
        const draft = this.drafts.get(key) || { changes:{}, revision:this.snapshot.revision };
        this.drafts.set(key, draft);
        box.createEl("strong", { text: item.name || "Identify this food" });
        box.createEl("p", { text: "New package or already in inventory?" });
        const choices = this.snapshot.items.filter(v => v.active);
        const select = box.createEl("select");
        select.hidden = !choices.length;
        select.createEl("option", { text:"Choose existing package", attr:{value:""} });
        for (const v of choices)
          select.createEl("option", { text: v.item.name + " · " + (v.item.addedDate || v.item.id),
            attr: { value:v.item.id } });
        select.value = draft.match || "";
        select.onchange = () => {
          draft.match = select.value;
          draft.version = choices.find(v => v.item.id === draft.match)?.version;
        };
        const details = box.createEl("details");
        details.createEl("summary", { text: "Correct recognition" });
        details.open = draft.open ?? !item.name;
        details.ontoggle = () => { draft.open = details.open; };
        for (const [k,label] of Object.entries({name:"Product", quantity:"Quantity", brand:"Brand",
          packageSize:"Package size", ...Object.fromEntries(printed.map(k => [k,dateTypes[k]]))})) {
          const field = details.createEl("label", { text:label }).createEl("input",
            { attr: { type: printed.includes(k) ? "date" : "text" } });
          field.value = Object.hasOwn(draft.changes,k) ? draft.changes[k] || "" : item.printedDates?.[k] ?? item[k] ?? "";
          field.oninput = () => { draft.changes[k] = field.value || null; };
        }
        const resolve = outcome => this.mutate(path + "/resolve", {
          attempt:j.attempts || 0, proposal:i, outcome, revision:draft.revision,
          itemId:draft.match, version:draft.version, changes:draft.changes,
        },key);
        if (draft.revision !== this.snapshot.revision) {
          box.createEl("p", { text:"Inventory changed. Review the latest packages before saving." });
          this.button(box, "Use refreshed list", async () => {
            draft.revision = this.snapshot.revision;
            delete draft.match;
            delete draft.version;
            await this.render();
          });
        } else {
          this.button(box, "New package", () => resolve("new"));
          if (choices.length) this.button(box, "Update selected", () => resolve("match"));
        }
        this.button(box, "Skip package", () => resolve("skip"));
      }
    }
  }
  migration(area, cap) {
    area.createEl("h3", { text: cap.mode === "staged" ? "Verify staged import" : "Set up server inventory" });
    area.createEl("p", { text: "Stop other writers and let LiveSync finish first. Preview backs up the original file on the private server. Activation switches every device to SQLite." });
    const token = area.createEl("input", { attr:{ type:"password", placeholder:"Temporary import token", autocomplete:"off" } });
    const empty = area.createEl("label", { text:" Start empty only if this vault has no inventory " })
      .createEl("input", { attr:{type:"checkbox"} });
    const result = area.createDiv({ cls:"fk-item" });
    const show = info => {
      result.empty();
      result.createEl("p", { text: info.status + " · " + info.items + " items · " + info.appliedJobs + " applied jobs" });
      result.createEl("p", { text: info.similar.length + " possible duplicate pairs · " +
        info.uncertainDates.length + " uncertain dates · " + info.historical.length + " pending uploads" });
      const receipt = result.createEl("details");
      receipt.createEl("summary", { text:"Backup and verification details" });
      receipt.createEl("pre", { text: JSON.stringify(info, null, 2) });
      const path = "/imports/" + info.id;
      if (info.blocked.length) {
        result.createEl("p", { text:"Wait for processing or reconcile outstanding review locks, then preview again." });
      } else if (info.status === "preview") {
        this.button(result, "Stage and verify", async () => {
          const source = await this.p.source(empty.checked);
          show(await this.p.api("/imports/commit", {id:info.id, source}, token.value));
        });
      } else if (info.status === "staged" && info.verified) {
        this.button(result, "Activate server ownership", async () => {
          if (!window.confirm("Checked inventory counts, backups and device sync? Switch all devices to SQLite?")) return;
          const source = await this.p.source(empty.checked);
          await this.p.api(path + "/activate", {source}, token.value);
          token.value = "";
          await this.render();
        });
      }
    };
    this.button(area, "Back up and preview", async () => {
      const source = await this.p.source(empty.checked);
      show(await this.p.api("/imports/preview", {source}, token.value));
    });
    if (cap.mode === "staged")
      this.button(area, "Cancel staged import", async () => {
        if (!window.confirm("Discard only the staged copy and resume vault mode?")) return;
        await this.p.api("/imports/" + cap.importId + "/cancel", {}, token.value);
        await this.render();
      });
  }
  async render() {
    const e = this.contentEl;
    e.empty();
    e.createEl("h2", { text: "FridgeKeeper" });
    const nav = e.createDiv({ cls:"fk-nav" });
    for (const t of ["Today", "Capture", "Inbox", "Inventory"])
      this.button(nav, t, async () => { this.tab = t; await this.render(); });
    const area = e.createDiv();
    this.button(area, "Refresh", () => this.render());
    const seq = this.renderId = (this.renderId || 0) + 1;
    try {
      const cap = await this.p.api("/capabilities");
      if (seq !== this.renderId) return;
      if (!["vault","staged","server"].includes(cap.mode)) throw Error("Upgrade the server before continuing.");
      if (cap.mode !== "server") {
        this.p.clearCache();
        this.migration(area, cap);
        return;
      }
      if (this.p.cached()?.inventoryId !== cap.inventoryId) this.p.clearCache();
      const data = await this.p.api("/inventory");
      if (seq !== this.renderId) return;
      if (data.inventoryId !== cap.inventoryId) throw Error("Inventory changed. Refresh.");
      if (this.snapshot?.inventoryId !== data.inventoryId) this.drafts.clear();
      this.snapshot = data;
      try { this.p.remember(data); } catch { area.createEl("p", {text:"Device cache unavailable."}); }
    } catch (err) {
      if (seq !== this.renderId) return;
      if ([401,403].includes(err.status)) this.p.clearCache();
      const cached = this.p.cached();
      area.createEl("p", { cls:"fk-warning", text: cached ?
        "Offline · read only · stale inventory and reminders from " + new Date(cached.refreshed).toLocaleString() :
        "Server unavailable · " + String(err) });
      if (cached && ["Today","Inventory"].includes(this.tab)) this.inventory(area, cached.items, true);
      return;
    }
    if (this.tab === "Capture") this.capture(area);
    else if (this.tab === "Inbox") {
      try { await this.inbox(area); } catch (err) { area.createEl("p", {text:String(err)}); }
    } else this.inventory(area, this.snapshot.items, false);
    e.createEl("p", { text:"Dates are reminders. Freezing cannot reverse unsafe handling. Smell and appearance alone cannot establish safety." });
  }
}
