// Discover: search every open job a member can see (GET /api/search). The filters live in the address
// (#/jobs?q=nurse&level=internship&no_finnish=1&page=2), so a search can be bookmarked, shared or reloaded.
// "Finnish not required" and "Summer jobs" sit up front; the rest folds out under "More filters".
import { api, getState, h, message, register } from "../core.js";
import { finnishLabel } from "../finnish.js";
import { sourceAttrs, translateSwitch } from "../translate.js";
import { label, pairs, salaryText } from "../labels.js";
import { dateTime, daysUntil, lang, pick, t, whenText } from "../i18n.js";

// "field" is special: absent means "my fields" (the server's default), field=all means every field
const LIST_KEYS = ["level", "type", "mode", "sector"];
const FLAG_KEYS = ["no_finnish", "paid", "with_studies"];

function readFilters(query) {
  const p = new URLSearchParams(query || "");
  const f = { q: p.get("q") || "", region: p.get("region") || "", sort: p.get("sort") || "newest", page: Number(p.get("page")) || 1 };
  for (const key of LIST_KEYS) f[key] = (p.get(key) || "").split(",").filter(Boolean);
  for (const key of FLAG_KEYS) f[key] = p.get(key) === "1";
  f.field = !p.has("field") ? null : p.get("field") === "all" ? [] : p.get("field").split(",").filter(Boolean);
  return f;
}

function toQuery(f) {
  const p = new URLSearchParams();
  if (f.q.trim()) p.set("q", f.q.trim());
  if (f.field) p.set("field", f.field.length ? f.field.join(",") : "all");
  for (const key of LIST_KEYS) if (f[key].length) p.set(key, f[key].join(","));
  for (const key of FLAG_KEYS) if (f[key]) p.set(key, "1");
  if (f.region) p.set("region", f.region);
  if (f.sort !== "newest") p.set("sort", f.sort);
  if (f.page > 1) p.set("page", String(f.page));
  return p.toString();
}

const closes = iso => {
  const d = daysUntil(iso);
  return d == null ? "" : d < 0 ? t("jobs.closed") : t("jobs.closes", { when: whenText(d, iso) });
};

function finnishTag(j) {
  if (j.lang_fi === "unclear" && j.finnish_not_required) return h("span", { class: "tag new" }, t("discover.noFinnishMentioned"));
  const [text, cls] = finnishLabel(j.lang_fi);
  return h("span", { class: cls }, text);
}

const regionName = r => (r.en === r.fi ? r.en : lang() === "fi" ? r.fi : `${r.en} (${r.fi})`);

function jobCard(j, onSave, savedCompanies, onSaveCompany) {
  const place = j.municipality || j.location || (j.work_mode === "remote" ? label("mode", "remote") : "");
  const meta = [j.company, place, j.deadline ? closes(j.deadline) : ""].filter(Boolean);
  const pay = salaryText(j);
  const saved = !!j.status;
  const companyKey = (j.company || "").trim().toLowerCase();
  const companySaved = companyKey && savedCompanies.has(companyKey);
  return h("article", { class: "job-card discover-card" },
    h("div", { class: "job-main" },
      h("h3", null, j.url ? h("a", { href: j.url, target: "_blank", rel: "noopener", ...sourceAttrs(j) }, j.title)
        : h("span", sourceAttrs(j), j.title)),
      h("p", { class: "job-meta muted" }, meta.join(" · ")),
      h("p", { class: "job-tags" },
        j.is_new ? h("span", { class: "tag new" }, t("jobs.new")) : "",
        ...j.employment_types.filter(x => x === "summer").map(x => h("span", { class: "tag warn" }, label("employment", x))),
        ...j.levels.map(l => h("span", { class: "tag" }, label("level", l))),
        ...j.employment_types.filter(x => x !== "summer").map(x => h("span", { class: "tag" }, label("employment", x))),
        j.work_mode ? h("span", { class: "tag" }, label("mode", j.work_mode)) : "",
        finnishTag(j),
        pay ? h("span", { class: "tag" }, pay) : "",
        j.paid === 0 ? h("span", { class: "tag bad" }, t("discover.unpaid")) : "",
        j.internship_credits ? h("span", { class: "tag" }, t("discover.credits", { count: j.internship_credits })) : "",
        j.combinable_with_studies ? h("span", { class: "tag" }, t("discover.withStudies")) : ""),
      j.permits.length ? h("p", { class: "muted small" }, j.permits.map(p => label("permit", p)).join(" · ")) : "",
      h("p", { class: "job-source muted small" },
        j.source === "Employer" ? t("discover.source.employer") : j.source === "Community" ? t("discover.source.member")
          : t("discover.source.feed", { source: j.source }),
        j.attribution ? ` ${j.attribution}` : "",
        j.url ? [" · ", h("a", { href: j.url, target: "_blank", rel: "noopener" }, t("discover.openOriginal"))] : "")),
    h("div", { class: "job-actions" },
      saved ? h("a", { class: "btn secondary small", href: "#/myjobs" }, t(`status.${j.status}`))
        : h("button", { class: "secondary", "aria-label": t("jobs.saveLabel", { title: j.title }), onclick: e => onSave(j, e.target) }, t("common.save")),
      companyKey ? (companySaved
        ? h("a", { class: "btn secondary small", href: "#/companies" }, t("companies.savedBadge"))
        : h("button", {
          type: "button",
          class: "link small",
          "aria-label": t("companies.bookmarkLabel", { name: j.company }),
          onclick: e => onSaveCompany(j, e.target),
        }, t("companies.bookmark"))) : ""));
}

async function renderDiscover(main, query) {
  if (new URLSearchParams(query || "").get("add")) {      // old bookmarklets and links: adding is part of My jobs
    location.replace(`#/myjobs?${query}`);
    return;
  }
  const state = await getState();
  let f = readFilters(query);
  const results = h("div", { "aria-live": "polite", "aria-busy": "false" });
  const translation = translateSwitch(() => results);      // Original / English titles, translated on the device
  const count = h("p", { class: "muted small job-count", role: "status" });
  const checkStatus = h("span", { class: "muted small", role: "status" });

  // Keep the address in step with the filters without reloading the page (so typing keeps focus)
  function apply(changes, keepPage = false) {
    f = { ...f, ...changes, page: keepPage ? (changes.page || f.page) : 1 };
    history.replaceState(null, "", `#/jobs${toQuery(f) ? `?${toQuery(f)}` : ""}`);
    syncControls();
    load();
  }

  const search = h("input", { type: "search", name: "q", value: f.q, placeholder: t("discover.search.placeholder"),
    "aria-label": t("discover.search.label"), autocomplete: "off" });
  const region = h("select", { "aria-label": t("discover.region"), onchange: () => apply({ region: region.value }) },
    h("option", { value: "" }, t("discover.region.all")),
    ...state.regions.map(r => h("option", { value: r.code, selected: f.region === r.code }, regionName(r))));
  const searchForm = h("form", { class: "discover-search", role: "search", onsubmit: e => { e.preventDefault(); apply({ q: search.value }); } },
    search, region, h("button", { type: "submit" }, t("discover.search.button")));

  // Quick toggles: the two most asked-for filters, plus the student levels
  const toggle = (list, value) => list.includes(value) ? list.filter(v => v !== value) : [...list, value];
  const toggles = [
    ["no_finnish", t("discover.toggle.noFinnish"), () => f.no_finnish, () => apply({ no_finnish: !f.no_finnish })],
    ["summer", t("discover.toggle.summer"), () => f.type.includes("summer"), () => apply({ type: toggle(f.type, "summer") })],
    ["internship", t("discover.toggle.internship"), () => f.level.includes("internship"), () => apply({ level: toggle(f.level, "internship") })],
    ["thesis", t("discover.toggle.thesis"), () => f.level.includes("thesis"), () => apply({ level: toggle(f.level, "thesis") })],
    ["entry", t("discover.toggle.entry"), () => f.level.includes("entry"), () => apply({ level: toggle(f.level, "entry") })],
    ["remote", t("discover.toggle.remote"), () => f.mode.includes("remote"), () => apply({ mode: toggle(f.mode, "remote") })],
  ];
  // An "on" chip is filled AND carries a tick, so it reads as selected without relying on colour
  const toggleButtons = toggles.map(([id, text, on, click]) =>
    h("button", { type: "button", class: "chip toggle" + (id === "no_finnish" ? " toggle-key" : ""), "data-toggle": id,
      "aria-pressed": on() ? "true" : "false", onclick: click },
      h("span", { class: "chip-tick", "aria-hidden": "true" }, "✓"), text, h("span", { class: "toggle-count" })));

  const checks = (key, group, codes) => h("fieldset", null, h("legend", null, group),
    ...codes.map(([code, text]) => h("label", { class: "check" },
      h("input", { type: "checkbox", value: code, "data-key": key, checked: f[key].includes(code),
        onchange: e => apply({ [key]: e.target.checked ? [...f[key], code] : f[key].filter(v => v !== code) }) }), ` ${text}`)));
  // Every career field can be searched; with none ticked, all are. The member's own fields are ticked
  // until they change the selection (the server says which fields it used: defaultFields).
  let defaultFields = [];
  const shownFields = () => f.field ?? defaultFields;
  const fieldNote = h("p", { class: "muted small" });
  const fieldChecks = h("fieldset", { class: "discover-fields" }, h("legend", null, t("discover.field")), fieldNote,
    h("div", { class: "field-checks" }, ...state.fields.map(x => h("label", { class: "check" },
      h("input", { type: "checkbox", value: x.id, "data-field": "1", onchange: e => {
        const now = shownFields();
        apply({ field: e.target.checked ? [...now, x.id] : now.filter(v => v !== x.id) });
      } }), ` ${pick(x, "label_")}`, h("span", { class: "toggle-count", "data-field-count": x.id })))));
  const flag = (key, text) => h("label", { class: "check" }, h("input", { type: "checkbox", "data-flag": key, checked: f[key],
    onchange: e => apply({ [key]: e.target.checked }) }), ` ${text}`);
  const sort = h("select", { "aria-label": t("discover.sort"), onchange: () => apply({ sort: sort.value }) },
    h("option", { value: "newest", selected: f.sort === "newest" }, t("discover.sort.newest")),
    h("option", { value: "deadline", selected: f.sort === "deadline" }, t("discover.sort.deadline")));
  // How many filters are on, so one hidden in the folded "More filters" panel is never a surprise
  const activeInMore = () => LIST_KEYS.reduce((n, k) => n + f[k].length, 0) + (f.paid ? 1 : 0) + (f.with_studies ? 1 : 0)
    + (f.field ? f.field.length : 0);
  const activeTotal = () => activeInMore() + (f.no_finnish ? 1 : 0) + (f.q.trim() ? 1 : 0) + (f.region ? 1 : 0);
  const moreBadge = h("span", { class: "filter-badge" });
  const clearAll = () => apply({ q: "", region: "", sort: "newest", field: [],
    ...Object.fromEntries(LIST_KEYS.map(k => [k, []])), ...Object.fromEntries(FLAG_KEYS.map(k => [k, false])) });
  const clearQuick = h("button", { type: "button", class: "chip chip-clear", onclick: clearAll }, t("discover.clear"));
  const more = h("details", { class: "discover-more" },
    h("summary", null, t("discover.more"), moreBadge),
    h("div", { class: "discover-filters" },
      fieldChecks,
      checks("level", t("discover.level"), pairs("level")),
      checks("type", t("discover.type"), pairs("employment")),
      checks("mode", t("discover.mode"), pairs("mode")),
      checks("sector", t("discover.sector"), pairs("sector")),
      h("fieldset", null, h("legend", null, t("discover.students")),
        flag("paid", t("discover.paid")), flag("with_studies", t("discover.withStudiesFilter")))),
    h("div", { class: "row" }, h("label", { class: "field inline" }, t("discover.sort"), " ", sort),
      h("button", { type: "button", class: "secondary small", onclick: clearAll }, t("discover.clear"))));

  function syncControls() {
    search.value = f.q;
    region.value = f.region;
    sort.value = f.sort;
    toggleButtons.forEach((b, i) => b.setAttribute("aria-pressed", toggles[i][2]() ? "true" : "false"));
    for (const input of more.querySelectorAll("input[data-key]")) input.checked = f[input.dataset.key].includes(input.value);
    for (const input of more.querySelectorAll("input[data-flag]")) input.checked = f[input.dataset.flag];
    const ticked = shownFields();
    for (const input of more.querySelectorAll("input[data-field]")) input.checked = ticked.includes(input.value);
    fieldNote.textContent = !ticked.length ? t("discover.field.all") : f.field === null ? t("discover.field.mine") : "";
    const inMore = activeInMore();
    moreBadge.textContent = inMore ? t("discover.more.active", { count: inMore }) : "";
    moreBadge.hidden = !inMore;
    clearQuick.hidden = !activeTotal();
  }

  const savedCompanies = new Set();
  const savedCompaniesReady = api("/api/companies").then(r => {
    for (const c of (r.companies || [])) savedCompanies.add((c.name || "").trim().toLowerCase());
  }).catch(() => {});

  async function save(job, button) {
    button.disabled = true;
    try {
      await api(`/api/jobs/${job.id}/status`, { method: "POST", body: { status: "Saved" } });
      button.replaceWith(h("a", { class: "btn secondary small", href: "#/myjobs" }, t("status.Saved")));
    } catch (error) {
      button.disabled = false;
      results.prepend(message(error.message, true));
    }
  }

  async function saveCompany(job, button) {
    button.disabled = true;
    try {
      let website = "";
      if (job.url) {
        try {
          const parsed = new URL(job.url);
          if (!/(tyomarkkinatori|valtiolle|kuntarekry|duunitori|oikotie|linkedin)/i.test(parsed.hostname)) {
            website = parsed.origin;
          }
        } catch { /* ignore invalid URL */ }
      }
      await api("/api/companies", {
        method: "POST",
        body: { name: job.company, website_url: website, target_role: job.title || "" },
      });
      savedCompanies.add((job.company || "").trim().toLowerCase());
      button.replaceWith(h("a", { class: "btn secondary small", href: "#/companies" }, t("companies.savedBadge")));
    } catch (error) {
      button.disabled = false;
      results.prepend(message(error.message, true));
    }
  }

  let request = 0;
  let focusAfterLoad = false;
  async function load() {
    const mine = ++request;
    results.setAttribute("aria-busy", "true");
    let data;
    try { data = await api(`/api/search?${toQuery(f)}`); }
    catch (error) {
      if (mine !== request || error.name === "AbortError") return;     // a newer search, or the page was left
      results.replaceChildren(message(error.message, true, load));
      results.setAttribute("aria-busy", "false");
      return;
    }
    if (mine !== request) return;             // a newer search has started
    results.setAttribute("aria-busy", "false");
    defaultFields = data.filters.field_default ? data.filters.field : [];
    syncControls();
    for (const el of more.querySelectorAll("[data-field-count]")) el.textContent = ` ${data.facets.field[el.dataset.fieldCount] || 0}`;
    const facet = { no_finnish: data.facets.no_finnish, summer: data.facets.summer, internship: data.facets.level.internship,
      thesis: data.facets.level.thesis, entry: data.facets.level.entry, remote: data.facets.mode.remote };
    toggleButtons.forEach(b => {
      const n = facet[b.dataset.toggle] || 0;
      b.querySelector(".toggle-count").textContent = b.getAttribute("aria-pressed") === "true" ? "" : ` ${n}`;
    });
    count.textContent = t("discover.count", { count: data.total }) +
      (data.pages > 1 ? ` · ${t("discover.pageOf", { page: data.page, pages: data.pages })}` : "");
    const c = data.latest_check;
    if (c) checkStatus.textContent = t("discover.updated", { when: dateTime(c.finished_at) });
    const pager = data.pages > 1 ? h("nav", { class: "row pager", "aria-label": t("discover.pages") },
      h("button", { type: "button", class: "secondary small", disabled: data.page <= 1,
        onclick: () => { apply({ page: data.page - 1 }, true); focusAfterLoad = true; } }, t("discover.previous")),
      h("span", { class: "muted small" }, t("discover.pageOf", { page: data.page, pages: data.pages })),
      h("button", { type: "button", class: "secondary small", disabled: data.page >= data.pages,
        onclick: () => { apply({ page: data.page + 1 }, true); focusAfterLoad = true; } }, t("discover.next"))) : "";
    results.replaceChildren(...(data.jobs.length
      ? [h("h2", { class: "visually-hidden" }, t("discover.results")), h("div", { class: "job-list" }, data.jobs.map(j => jobCard(j, save, savedCompanies, saveCompany))), pager]
      : [h("div", { class: "empty-state" }, h("p", { class: "empty-title" }, t("discover.empty")),
          h("p", null, f.no_finnish ? t("discover.empty.noFinnish") : t("discover.empty.other")))]));
    translation.apply();
    if (focusAfterLoad) {        // after Next/Previous: the button is gone, so move to the new page's count
      focusAfterLoad = false;
      count.tabIndex = -1;
      count.focus();
      count.scrollIntoView({ block: "start" });
    }
  }

  // Saved searches: save the current one; each can email new jobs after every job check (twice a day)
  const savedFeedback = h("div", { "aria-live": "polite" });
  const savedList = h("ul", { class: "saved-searches" });
  const savedSummary = h("summary", null, t("discover.saved"));
  const saved = h("details", { class: "discover-more" }, savedSummary, savedList);
  const saveBtn = h("button", { type: "button", class: "secondary small", onclick: async () => {
    saveBtn.disabled = true;
    try {
      const r = await api("/api/searches", { method: "POST", body: { query: toQuery({ ...f, page: 1 }) } });
      drawSaved(r.searches);
      saved.open = true;
      savedFeedback.replaceChildren(message(t("discover.saved.done")));
    } catch (error) { savedFeedback.replaceChildren(message(error.message, true)); }
    finally { saveBtn.disabled = false; }
  } }, t("discover.saveSearch"));
  function drawSaved(searches) {
    savedSummary.textContent = t("discover.saved.count", { count: searches.length });
    savedList.replaceChildren(...(searches.length ? searches.map(s => h("li", { class: "saved-search" },
      h("a", { href: `#/jobs${s.query ? `?${s.query}` : ""}` }, s.name),
      h("label", { class: "check small" }, h("input", { type: "checkbox", checked: !!s.alerts, onchange: async e => {
        try { drawSaved((await api(`/api/searches/${s.id}`, { method: "POST", body: { alerts: e.target.checked } })).searches); }
        catch (error) { e.target.checked = !e.target.checked; savedFeedback.replaceChildren(message(error.message, true)); }
      } }), " ", t("discover.saved.email")),
      h("button", { type: "button", class: "link small", "aria-label": t("discover.saved.deleteLabel", { name: s.name }), onclick: async () => {
        try { drawSaved((await api(`/api/searches/${s.id}/delete`, { method: "POST", body: {} })).searches); }
        catch (error) { savedFeedback.replaceChildren(message(error.message, true)); }
      } }, t("common.delete"))))
      : [h("li", { class: "muted small" }, t("discover.saved.none"))]));
  }
  api("/api/searches").then(r => drawSaved(r.searches)).catch(() => drawSaved([]));

  // Administrators can start a job check now (the timer runs one twice a day)
  const checkBtn = state.user.is_admin ? h("button", { type: "button", class: "secondary small", onclick: async () => {
    try { await api("/api/scrape", { method: "POST" }); pollCheck(); }
    catch (error) { checkStatus.textContent = error.message; }
  } }, t("admin.check")) : null;
  async function pollCheck() {
    const s = await api("/api/scrape");
    checkBtn.disabled = s.running;
    if (s.running) {
      checkStatus.textContent = t("admin.check.running", { message: s.message, done: s.done, total: s.total });
      setTimeout(pollCheck, 3000);
    } else if (s.result) {
      checkStatus.textContent = t("admin.check.finished", { found: s.result.found, new: s.result.new });
      load();
    }
  }

  const summerView = f.type.length === 1 && f.type[0] === "summer";
  main.append(
    h("div", { class: "page-head" },
      h("div", null, summerView ? h("h1", null, t("discover.title.summer.1"), h("span", { class: "serif" }, t("discover.title.summer.2")))
        : h("h1", null, t("discover.title.1"), h("span", { class: "serif" }, t("discover.title.2"))),
        h("p", { class: "muted" }, t("discover.lede"))),
      h("div", { class: "page-head-side" }, checkStatus, checkBtn || "")),
    searchForm,
    h("div", { class: "row chip-row discover-toggles", role: "group", "aria-label": t("discover.quick") }, ...toggleButtons, clearQuick),
    more, saved, h("div", { class: "row discover-count" }, count, saveBtn), savedFeedback,
    translation.element, results);
  await savedCompaniesReady;
  await load();
}

register({ id: "jobs", render: (main, query) => renderDiscover(main, query) });
