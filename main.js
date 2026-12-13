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
const labels = {
  name: "Product", brand: "Brand", packageSize: "Package size", quantity: "Quantity",
  date: "Date", dateType: "Date meaning", notes: "Notes",
  storageInstructions: "Storage instructions", openedShelfLifeMin: "Minimum days after opening",
  openedShelfLifeMax: "Maximum days after opening", opened: "Opened (yes, no or unknown)",
  openedDate: "Date opened",
};
function populated(value) {
  return value != null && value !== "" && value !== "unknown";
}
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
  async read() {
    const f = this.app.vault.getAbstractFileByPath(
      "FridgeKeeper/inventory.json"
    );
    return f ? JSON.parse(await this.app.vault.read(f)) : { items: [] };
  }
  update(change) {
    // Serialize creation too, before there is a file for Vault.process.
    const run = async () => {
      const v = this.app.vault,
        path = "FridgeKeeper/inventory.json";
      const apply = (raw) => {
        const d = JSON.parse(raw);
        if (
          !Array.isArray(d.items) ||
          (d.appliedJobs != null && !Array.isArray(d.appliedJobs))
        )
          throw Error("Invalid inventory");
        const ids = new Set();
        for (const item of d.items) {
          if (!item.id || ids.has(item.id))
            throw Error("Missing or duplicate inventory ID");
          ids.add(item.id);
        }
        change(d);
        return JSON.stringify(d, null, 2);
      };
      const file = v.getAbstractFileByPath(path);
      if (file) return v.process(file, apply);
      if (await v.adapter.exists(path))
        throw Error("Inventory unavailable. Refresh and retry.");
      const contents = apply('{"items":[]}');
      if (!v.getAbstractFileByPath("FridgeKeeper"))
        await v.createFolder("FridgeKeeper");
      return v.create(path, contents);
    };
    this.pending = (this.pending || Promise.resolve()).then(run, run);
    return this.pending;
  }
  async approve(j, editors) {
    const path = "/jobs/" + j.id;
    const apply = (d) => {
      d.appliedJobs = d.appliedJobs || [];
      if (!d.appliedJobs.includes(j.id)) {
        if (!editors.some((x) => x.include.checked))
          throw Error("Select an item or dismiss the job.");
        for (const [i, x] of editors.entries()) {
          if (!x.include.checked) continue;
          const clean = Object.fromEntries(
            Object.entries(x.fields).map(([k, f]) => [k, f.value.trim()])
          );
          if (!clean.name) throw Error("Name required");
          clean.date = clean.date || null;
          clean.openedDate = clean.openedDate || null;
          if (!clean.date) clean.dateType = "unknown";
          if (!["unknown", "yes", "no", ""].includes(clean.opened))
            throw Error("Opened must be yes, no or unknown");
          for (const k of ["openedShelfLifeMin", "openedShelfLifeMax"]) {
            if (clean[k] && !/^\d+$/.test(clean[k]))
              throw Error("Shelf life must be whole days");
            clean[k] = clean[k] ? Number(clean[k]) : null;
          }
          if (
            !Object.hasOwn(dateTypes, clean.dateType)
          )
            throw Error("Invalid date type");

          const id = x.item.existingId;
          if (id) {
            const old = d.items.find((y) => y.id === id);
            if (!old)
              throw Error(
                "Matched item no longer exists. Uncheck it before approving."
              );
            if (x.baseline && x.baseline !== JSON.stringify(old))
              throw Error("Inventory changed. Refresh and review your edits.");
            const edited = (key) =>
              (x.fields[key]?.value ?? "") !== String(x.item[key] ?? "");
            // A retained date can be older than the current vault entry.
            if (
              x.dateSelected ||
              edited("date") ||
              edited("dateType") ||
              (!old.date && clean.date)
            ) {
              old.date = clean.date;
              old.dateType = clean.dateType;
            }
            for (const [key, value] of Object.entries(clean)) {
              if (key === "date" || key === "dateType") continue;
              if (
                !edited(key) &&
                (value == null ||
                  value === "" ||
                  value === "unknown" ||
                  key === "opened" ||
                  key === "openedDate" ||
                  populated(old[key]))
              )
                continue;
              old[key] = value;
            }
          } else {
            const newId = j.id + "-" + i;
            if (d.items.some((y) => y.id === newId))
              throw Error("Duplicate inventory ID");
            d.items.push({ ...clean, id: newId });
          }
        }
        d.appliedJobs.push(j.id);
      }
    };
    // Validate a detached snapshot first, then recheck the latest vault in process().
    const snapshot = await this.read();
    if (snapshot.appliedJobs?.includes(j.id)) {
      await this.api(path + "/finish", {});
      return;
    }
    apply(snapshot);
    const lock = await this.api(path + "/claim?attempt=" + (j.attempts || 0), {});
    if (!lock?.claim) throw Error("Review lock unavailable");
    try {
      await this.update(apply);
    } catch (err) {
      await this.api(path + "/release", lock).catch(() => {});
      throw err;
    }
    // A lost finish response must never reopen a saved review.
    await this.api(path + "/finish", lock);
  }
  async api(path, body) {
    if (!this.cfg.api || !this.cfg.token)
      throw Error("Configure API URL and token in settings");
    const r = await requestUrl({
      url: this.cfg.api.replace(/\/$/, "") + path,
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + this.cfg.token },
      contentType: "application/json",
      body: body === undefined ? undefined : JSON.stringify(body),
      throw: false,
    });
    if (r.status >= 400) throw Error("HTTP " + r.status + ": " + r.text);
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
          this.p.cfg[k] = v.trim();
          await this.p.saveData(this.p.cfg);
        });
      });
  }
}
async function encode(f) {
  const b = new Uint8Array(await f.arrayBuffer());
  let s = "";
  for (let i = 0; i < b.length; i += 8192)
    s += String.fromCharCode(...b.subarray(i, i + 8192));
  return btoa(s);
}
class Dashboard extends ItemView {
  constructor(l, p) {
    super(l);
    this.p = p;
    this.tab = "Capture";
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
      } finally {
        b.disabled = false;
      }
    };
    return b;
  }
  async render() {
    this.drafts ??= new Map();
    const e = this.contentEl;
    e.empty();
    e.createEl("h2", { text: "FridgeKeeper" });
    const nav = e.createDiv({ cls: "fk-nav" });
    for (const t of ["Capture", "Inbox", "Jobs", "Inventory"])
      this.button(nav, t, async () => {
        this.tab = t;
        await this.render();
      });
    const area = e.createDiv();
    try {
      if (this.tab === "Capture") {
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
        this.button(area, "Queue photos", async () => {
          const files = Array.from(input.files);
          if (!files.length) throw Error("Choose photos first");
          const images = [];
          for (const f of files) images.push(await encode(f));
          await this.p.api("/jobs", {
            id,
            mode: mode.value,
            images,
            inventory: (await this.p.read()).items,
            today: new Date().toLocaleDateString("en-CA"),
          });
          new Notice("Queued — safe to close Obsidian");
          this.tab = "Jobs";
          await this.render();
        });
        area.createEl("p", {
          text: "Keep Obsidian open until upload is confirmed.",
        });
      } else if (this.tab === "Inventory") {
        const d = await this.p.read();
        for (const x of [...d.items].sort((a, b) =>
          (a.date || "9999").localeCompare(b.date || "9999")
        )) {
          const row = area.createDiv({ cls: "fk-item" });
          row.createEl("strong", {
            text:
              x.name + " " + (x.quantity || "") + " " + (x.packageSize || ""),
          });
          row.createEl("p", {
            text:
              (x.date || "Date unknown") +
              " · " +
              (dateTypes[x.dateType] || x.dateType || "Unknown") +
              " · " +
              (x.notes || ""),
          });
          if (x.storageInstructions)
            row.createEl("p", { text: x.storageInstructions });
          if (x.opened === "yes" && x.openedDate && x.openedShelfLifeMin) {
            const due = new Date(x.openedDate + "T00:00:00Z");
            due.setUTCDate(due.getUTCDate() + Number(x.openedShelfLifeMin));
            row.createEl("p", {
              text: "After-opening reminder: " + due.toISOString().slice(0, 10),
            });
          }
          if (x.opened !== "yes")
            this.button(row, "Mark as opened", async () => {
              await this.p.update((latest) => {
                const item = latest.items.find((i) => i.id === x.id);
                if (item && item.opened !== "yes") {
                  item.opened = "yes";
                  const now = new Date();
                  item.openedDate = [
                    now.getFullYear(),
                    String(now.getMonth() + 1).padStart(2, "0"),
                    String(now.getDate()).padStart(2, "0"),
                  ].join("-");
                }
              });
              await this.render();
            });
          for (const label of ["Consumed", "Discarded"])
            this.button(row, label, async () => {
              await this.p.update((latest) => {
                latest.items = latest.items.filter((i) => i.id !== x.id);
              });
              await this.render();
            });
        }
      } else {
        this.button(area, "Refresh", () => this.render());
        const jobs = await this.p.api("/jobs");
        const vault = this.tab === "Inbox" ? await this.p.read() : {};
        const inventory = vault.items || [];
        const list = jobs.filter((j) =>
          this.tab === "Inbox" ? j.status === "review" : j.status !== "done"
        );
        if (!list.length) area.createEl("p", { text: "Nothing here yet." });
        for (const j of list) {
          const row = area.createDiv({ cls: "fk-item" });
          row.createEl("strong", {
            text:
              new Date(j.created * 1000).toLocaleString() +
              " · " +
              j.status +
              (j.status === "processing" && j.stage ? " · " + j.stage : ""),
          });
          if (j.error) row.createEl("p", { text: j.error });
          if (j.status === "failed") {
            this.button(row, "Retry", async () => {
              if ((await this.p.read()).appliedJobs?.includes(j.id))
                throw Error("Job already saved. Refresh to finish cleanup.");
              await this.p.api("/jobs/" + j.id + "/retry", {});
              await this.render();
            });
            this.button(row, "Dismiss", async () => {
              await this.p.api("/jobs/" + j.id + "/finish", {});
              await this.render();
            });
          }
          if (this.tab !== "Inbox") continue;
          if (vault.appliedJobs?.includes(j.id)) {
            row.createEl("p", { text: "Already saved in this vault." });
            this.button(row, "Finish saved job", async () => {
              await this.p.approve(j, []);
              await this.render();
            });
            continue;
          }
          const key = j.id + "/" + j.attempts;
          const photos = row.createEl("details", { cls: "fk-photos" });
          photos.createEl("summary", { text: "Photo previews" });
          let loading = false;
          photos.ontoggle = async () => {
            if (!photos.open || loading) return;
            loading = true;
            try {
              const images = await this.p.api("/jobs/" + j.id + "/photos");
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
          const warn = (text) => row.createEl("p", { cls: "fk-warning", text: "Recognition warning — " + text });
          for (const w of j.result.warnings || []) warn(w);
          for (const q of [
            ...(j.result.questions || []),
            ...(j.result.possiblyMissing || []).map(
              (x) => "Check if still present: " + x
            ),
          ])
            if (/failed|invalid|skipped/i.test(q)) warn(q);
            else row.createEl("p", { text: String(q) });
          for (const ev of j.result.dateEvidence || []) {
            row.createEl("p", {
              cls: ev.date ? "" : "fk-warning",
              text:
                ev.label +
                " · " +
                ev.candidates.map((c) => c.raw).join(" / ") +
                " · " +
                (ev.date ? "Matching readings; verify date" : "Uncertain date"),
            });
          }
          if ((j.result.dateEvidence || []).length)
            this.button(row, "Show date crops", async () => {
              if (row.querySelector(".fk-crops")) return;
              const crops = await this.p.api("/jobs/" + j.id + "/crops");
              const cropBox = row.createDiv({ cls: "fk-crops" });
              for (const c of crops) {
                cropBox.createEl("p", { text: "Date evidence " + c.id });
                cropBox.createEl("img", {
                  attr: { src: "data:image/jpeg;base64," + c.image },
                });
              }
            });
          const editors = [];
          const drafts = this.drafts.get(key) || [];
          this.drafts.set(key, drafts);
          for (const [index, proposal] of j.result.items.entries()) {
            const saved =
              proposal.existingId &&
              inventory.find((x) => x.id === proposal.existingId);
            const baseline = JSON.stringify(saved);
            if (drafts[index] && drafts[index].baseline !== baseline) {
              warn("Inventory changed. Review this item again.");
              delete drafts[index];
            }
            const draft = drafts[index] ??= { baseline };
            const item = { ...proposal };
            const box = row.createDiv({ cls: "fk-item" });
            const fields = {};
            const editor = { fields, item, baseline };
            if (item.existingId)
              box.createEl("p", {
                text: "Updating an existing item. Edit saved values to replace them, or choose a date candidate.",
              });
            let section = box;
            for (const [k, label] of Object.entries(labels)) {
              if (k === "storageInstructions") {
                section = box.createEl("details");
                section.createEl("summary", { text: "Advanced" });
              }
              const keep =
                saved && (k === "dateType" ? saved.date : populated(saved[k]));
              if (keep) item[k] = saved[k] ?? "unknown";
              const hint =
                keep &&
                populated(proposal[k]) &&
                String(proposal[k]) !== String(item[k])
                  ? " (suggested " + proposal[k] + ")"
                  : "";
              const wrapper = section.createEl("label", { text: label + hint });
              const f = k === "dateType" ? wrapper.createEl("select") : wrapper.createEl("input", {
                attr: {
                  type: ["date", "openedDate"].includes(k) ? "date" : "text",
                },
              });
              if (k === "dateType") {
                for (const [value, text] of Object.entries(dateTypes))
                  f.createEl("option", { text, attr: { value } });
                item[k] ||= "unknown";
              }
              f.value = item[k] ?? "";
              item[k] = f.value;
              if (Object.hasOwn(draft, k)) f.value = draft[k];
              f.oninput = () => { draft[k] = f.value; };
              fields[k] = f;
            }
            for (const ev of j.result.dateEvidence || []) {
              const dates = ev.date && ev.dateType ? [ev.date] : [];
              for (const date of dates)
                this.button(
                  box,
                  (dateTypes[ev.dateType] || "Printed") + " " + date + " (photo " + (ev.photoIndex + 1) + ")",
                  async () => {
                    draft.dateSelected = editor.dateSelected = true;
                    draft.date = fields.date.value = date;
                    draft.dateType = fields.dateType.value = ev.dateType || "printed";
                  }
                );
            }
            const include = box.createEl("input", {
              attr: { type: "checkbox" },
            });
            editor.dateSelected = draft.dateSelected;
            include.checked = draft.include ?? true;
            include.onchange = () => { draft.include = include.checked; };
            box.createEl("span", { text: " Include item" });
            editor.include = include;
            editors.push(editor);
          }
          this.button(row, "Approve selected", async () => {
            await this.p.approve(j, editors);
            this.drafts.delete(key);
            await this.render();
          });
          this.button(row, "Reprocess photos", async () => {
            if (!window.confirm("Replace this review and unsaved edits using the original photos?")) return;
            if ((await this.p.read()).appliedJobs?.includes(j.id))
              throw Error("Job already saved. Refresh to finish cleanup.");
            await this.p.api("/jobs/" + j.id + "/retry", {});
            this.drafts.delete(key);
            await this.render();
          });
          this.button(row, "Dismiss job", async () => {
            await this.p.api("/jobs/" + j.id + "/finish", {});
            await this.render();
          });
        }
      }
    } catch (err) {
      area.createEl("p", { text: String(err) });
    }
    e.createEl("p", { text: "Dates are reminders, not safety guarantees." });
  }
}
