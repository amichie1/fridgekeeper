// Frozen 0.2.5 vault writer for pre-cutover regression tests and migration fixtures.
const dateTypes = {
  "best-by": "Best by", "sell-by": "Sell by", "use-by": "Use by",
  expiration: "Expiration", printed: "Printed", cooked: "Cooked",
  opened: "Opened", estimated: "Estimated", unknown: "Unknown",
  "packed-on": "Packed on", harvested: "Harvested",
};
function populated(value) {
  return value != null && value !== "" && value !== "unknown";
}
module.exports = class LegacyVault {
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
};

// Emit a real pre-cutover approval with a lost finish acknowledgement.
if (require.main === module) {
  const legacy = new module.exports();
  let raw = JSON.stringify({ items:[], appliedJobs:["older"], extra:{ untouched:true } });
  legacy.app = { vault:{
    getAbstractFileByPath: () => true,
    read: async () => raw,
    process: async (_, change) => { raw = change(raw); },
  }};
  legacy.api = async path => {
    if (path.endsWith("/finish")) throw Error("lost finish");
    return {claim:"legacy"};
  };
  const item = {name:"Milk", dateType:"sell-by", date:"2026-12-13", opened:"unknown"};
  const fields = Object.fromEntries(Object.entries(item).map(([key,value]) => [key,{value}]));
  legacy.approve({id:"old-job"}, [{item, fields, include:{checked:true}}]).catch(err => {
    if (err.message !== "lost finish") throw err;
    process.stdout.write(raw);
  });
}
