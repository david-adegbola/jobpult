// Home: the member's own desk. A short brief written from their data (no AI), colour blocks for what to
// notice (deadlines, progress, preparing documents, skills), a paste-a-link bar, jobs picked from their
// fit and match scores, and the dates coming up. Everything comes from existing APIs; nothing is stored here.
import { api, h, register } from "../core.js";
import { finnishLabel } from "../finnish.js";
import { fitLabel, fitRing, fitScore } from "../fit.js";
import { daysUntil, longDate, monthShort, parseDay, t, whenText } from "../i18n.js";

const BEFORE_APPLYING = new Set(["Saved", "Shortlisted"]);     // a job's deadline matters only until you apply

const when = (days, iso) => whenText(days, iso);
const score = fitScore;       // a CV comparison's rating counts like a score, so picks sort sensibly
const firstName = user => String(user?.name || "").trim().split(/\s+/)[0] || "";
const where = job => [job.company, job.location].filter(Boolean).join(" · ");

function brief(data) {
  const { mine, picks, cvs, applications } = data;
  const lines = [];
  if (!cvs.length) lines.push([t("dash.brief.noCv"), "#/cvs", t("dash.brief.noCv.link")]);
  const next = mine.filter(j => BEFORE_APPLYING.has(j.status) && j.days_left != null && j.days_left >= 0)
    .sort((a, b) => a.days_left - b.days_left)[0];
  if (next) lines.push([t(next.company ? "dash.brief.closesAt" : "dash.brief.closes",
    { title: next.title, company: next.company, when: when(next.days_left, next.deadline) }), `#/prepare?job=${next.id}`, t("dash.brief.prepare")]);
  const followUp = applications.find(a => a.follow_up || a.overdue);
  if (followUp) lines.push([followUp.overdue
    ? t("dash.brief.overdue", { title: followUp.title, step: followUp.next_action || t("dash.nextStep") })
    : `${followUp.title}: ${followUp.follow_up}`, "#/tracker", t("dash.brief.tracker")]);
  const unchecked = mine.filter(j => (j.status === "Saved" || j.status === "Shortlisted") && !j.fit).length;
  if (unchecked && lines.length < 3) lines.push([t("dash.brief.unchecked", { count: unchecked }), "#/myjobs", t("dash.brief.check")]);
  if (picks[0] && lines.length < 3) {
    const best = picks[0];
    lines.push([best.fit && !best.fit.stale
      ? t("dash.brief.bestFit", { title: best.title, rating: fitLabel(best.fit.suitability).toLowerCase() })
      : t("dash.brief.closest", { title: best.title, score: best.match?.score || 0 }), null, null]);
  }
  if (!lines.length) lines.push([t("dash.brief.quiet"), null, null]);
  return lines.slice(0, 3);
}

function blocks(data) {
  const { mine } = data;
  const soon = mine.filter(j => BEFORE_APPLYING.has(j.status) && j.days_left != null && j.days_left >= 0 && j.days_left <= 7)
    .sort((a, b) => a.days_left - b.days_left);
  const count = s => mine.filter(j => s.includes(j.status)).length;
  const bars = [["saved", count(["Saved", "Shortlisted"])], ["applied", count(["Applied"])], ["interview", count(["Interview"])]];
  const top = Math.max(1, ...bars.map(b => b[1]));
  const barText = (key, n) => t(`dash.bar.${key}`, { count: n });
  return h("div", { class: "dash-blocks" },
    h("a", { class: "dash-block coral", href: "#/tracker" },
      h("span", { class: "dash-label" }, t("dash.deadlines")),
      h("span", { class: "dash-number" }, String(soon.length)),
      h("span", null, soon[0] ? t("dash.deadlines.next", { name: soon[0].company || soon[0].title, when: when(soon[0].days_left, soon[0].deadline) })
        : t("dash.deadlines.none"))),
    h("a", { class: "dash-block butter", href: "#/tracker" },
      h("span", { class: "dash-label" }, t("dash.progress")),
      h("span", { class: "dash-bars", role: "img", "aria-label": bars.map(([key, n]) => barText(key, n)).join(", ") },
        bars.map(([key, n]) => h("span", { class: `dash-bar ${key}` },
          h("span", { class: "dash-bar-fill", style: `height: ${Math.max(6, Math.round(72 * n / top))}px` }),
          h("span", null, barText(key, n)))))),
    h("a", { class: "dash-block green", href: "#/prepare" },
      h("span", { class: "dash-label" }, t("dash.tailor")),
      h("span", null, t("dash.tailor.text")),
      h("span", { class: "dash-go" }, t("dash.tailor.go"))),
    h("a", { class: "dash-block lilac", href: "#/study" },
      h("span", { class: "dash-label" }, t("dash.study")),
      h("span", null, t("dash.study.text")),
      h("span", { class: "dash-go lilac" }, t("dash.study.go"))));
}

function jobRow(job, reload) {
  const level = job.finnish?.level;
  const fin = level ? finnishLabel(level) : null;
  const words = [];     // matched CV words, skipping near-duplicates such as "assistant" and "assisted"
  for (const w of job.match?.words || []) if (words.length < 3 && !words.some(x => x.slice(0, 5) === w.slice(0, 5))) words.push(w);
  const actions = h("div", { class: "dash-actions" });
  if (!job.status) {
    actions.append(h("button", { type: "button", class: "secondary", onclick: async e => {
      e.target.disabled = true;
      try { await api(`/api/jobs/${job.id}/status`, { method: "POST", body: { status: "Saved" } }); reload(); }
      catch (err) { e.target.disabled = false; e.target.textContent = err.message; }
    } }, t("common.save")));
  } else {
    actions.append(h("span", { class: "tag status", "data-status": job.status }, t(`status.${job.status}`)));
  }
  actions.append(h("a", { class: "btn", href: `#/prepare?job=${job.id}` }, t("common.prepare")));
  return h("article", { class: "dash-job" },
    fitRing(job),
    h("div", { class: "dash-job-main" },
      h("h3", null, job.url ? h("a", { href: job.url, target: "_blank", rel: "noopener" }, job.title) : job.title),
      h("p", { class: "muted" }, [where(job), job.days_left != null && job.days_left >= 0
        ? t("dash.closes", { when: when(job.days_left, job.deadline) }) : ""].filter(Boolean).join(" · ")),
      h("p", { class: "dash-tags" },
        words.length ? h("span", { class: "tag strength" }, `✓ ${words.join(", ")}`) : "",
        fin && level !== "unclear" ? h("span", { class: fin[1] }, fin[0]) : "")),
    actions);
}

function dates(data) {
  const items = [];
  for (const j of data.mine) if (j.deadline && j.days_left != null && j.days_left >= 0 && BEFORE_APPLYING.has(j.status))
    items.push({ date: j.deadline, kind: "deadline", what: t("dash.dates.deadline", { name: j.company || j.title }), note: j.title });
  for (const a of data.applications) if (a.next_action_date && (daysUntil(a.next_action_date) ?? -1) >= 0)
    items.push({ date: a.next_action_date, kind: a.status === "Interview" ? "interview" : "step",
      what: a.next_action || (a.status === "Interview" ? t("status.Interview") : t("dash.nextStep")), note: [a.title, a.company].filter(Boolean).join(", ") });
  items.sort((a, b) => a.date.localeCompare(b.date));
  if (!items.length) return h("p", { class: "dash-empty" }, t("dash.dates.none"));
  return h("ol", { class: "dash-dates" }, items.slice(0, 5).map(i => {
    const d = parseDay(i.date);
    if (!d) return "";
    return h("li", { class: `dash-date ${i.kind}` },
      h("span", { class: "dash-tile", "aria-hidden": "true" }, h("span", null, monthShort(d)), h("strong", null, String(d.getDate()).padStart(2, "0"))),
      h("span", null, h("strong", null, i.what), h("span", { class: "muted" }, `${longDate(d)}${i.note ? ` · ${i.note}` : ""}`)));
  }));
}

register({
  id: "home",
  async render(main) {
    const [me, { jobs, open_total: openTotal }, { cvs }, apps] = await Promise.all([
      api("/api/auth/me"), api("/api/jobs?scope=home"), api("/api/cvs"), api("/api/applications").catch(() => ({ applications: [] }))]);
    const applications = apps.applications || [];
    const mine = jobs.filter(j => j.status);
    const picks = jobs.filter(j => j.status !== "Rejected" && !["Applied", "Interview", "Offer"].includes(j.status) && (j.days_left == null || j.days_left >= 0))
      .sort((a, b) => score(b) - score(a)).slice(0, 3);
    const data = { mine, picks, cvs, applications };
    const name = firstName(me.user);

    const hello = h("h1", { class: "dash-hello" }, t("dash.hello"), name ? [", ", h("span", { class: "serif" }, `${name}.`)] : ".");
    const brief_ = h("section", { class: "dash-brief", "aria-labelledby": "dash-brief-title" },
      h("div", null, h("p", { class: "dash-date-line" }, longDate(new Date())), hello),
      h("div", null, h("p", { class: "overline", id: "dash-brief-title" }, t("dash.brief")),
        h("ul", null, brief(data).map(([text, href, label]) => h("li", null, text, href ? [" ", h("a", { href }, label)] : "")))));

    const link = h("input", { type: "url", required: true, placeholder: t("jobs.add.placeholder"), "aria-label": t("jobs.add.linkLabel") });
    const quick = h("form", { class: "dash-quick", onsubmit: e => {
      e.preventDefault();
      location.hash = `#/myjobs?add=${encodeURIComponent(link.value.trim())}`;
    } }, link, h("button", { type: "submit" }, t("dash.addJob")));

    const reload = () => { main.replaceChildren(); this.render(main); };
    const picked = h("section", { class: "dash-picked", "aria-labelledby": "dash-picked-title" },
      h("div", { class: "dash-heading" }, h("h2", { id: "dash-picked-title" }, t("dash.picked")),
        h("a", { href: "#/jobs" }, t("dash.allJobs", { count: openTotal ?? jobs.length }))),
      picks.length ? picks.map(j => jobRow(j, reload))
        : h("p", { class: "dash-empty" }, t("dash.picked.none")));
    const coming = h("section", { class: "dash-coming", "aria-labelledby": "dash-coming-title" },
      h("div", { class: "dash-heading" }, h("h2", { id: "dash-coming-title" }, t("dash.coming"))), dates(data));

    main.append(h("div", { class: "dash" }, h("div", { class: "dash-top" }, brief_, blocks(data)), quick,
      h("div", { class: "dash-lower" }, picked, coming)));
  },
});
