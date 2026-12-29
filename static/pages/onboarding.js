// Card-based onboarding (#/onboarding): 6 animated steps with Pult companion poses.
// Persists progress in users.preferences_json.onboarding so members can resume where they left off.
import { api, getState, h, message, mountNav, register } from "../core.js";
import { lang, t } from "../i18n.js";
import { label } from "../labels.js";
import { compactToggles } from "../prefs-ui.js";

const TOTAL_STEPS = 6;
const FINNISH_LEVELS = ["none", "basic", "intermediate", "fluent"];
const GOAL_TYPES = [
  { kind: "type", value: "summer" },
  { kind: "level", value: "internship" },
  { kind: "level", value: "thesis" },
  { kind: "level", value: "trainee" },
  { kind: "level", value: "entry" },
  { kind: "type", value: "part_time" },
  { kind: "type", value: "full_time" },
];
const WORK_MODES = ["onsite", "hybrid", "remote"];

const POSES = [
  "/static/brand/pult-hello.svg",
  "/static/brand/pult-thinking.svg",
  "/static/brand/pult-sorting.svg",
  "/static/brand/pult-sorting.svg",
  "/static/brand/pult-cv.svg",
  "/static/brand/pult-yay.svg",
];

function goalsToQuery(goals, finnishLevel) {
  const p = new URLSearchParams();
  if (goals.levels?.length) p.set("level", goals.levels.join(","));
  if (goals.types?.length) p.set("type", goals.types.join(","));
  if (goals.modes?.length) p.set("mode", goals.modes.join(","));
  if (goals.region) p.set("region", goals.region);
  if (goals.no_finnish || finnishLevel === "none" || finnishLevel === "basic") p.set("no_finnish", "1");
  return p.toString();
}

register({
  id: "onboarding",
  hidden: true,
  async render(main) {
    const [state, { cvs }] = await Promise.all([getState(true), api("/api/cvs")]);
    const ob = state.onboarding || {};
    let step = Math.max(0, Math.min(TOTAL_STEPS - 1, Number(ob.step) || 0));
    let dir = "next";
    let finnish = state.finnish_level || "none";
    let selectedFields = Array.isArray(state.preferences?.fields) && state.preferences.fields.length
      ? [...state.preferences.fields]
      : [];
    const savedGoals = ob.goals || {};
    let goals = {
      levels: Array.isArray(savedGoals.levels) ? [...savedGoals.levels] : [],
      types: Array.isArray(savedGoals.types) ? [...savedGoals.types] : [],
      modes: Array.isArray(savedGoals.modes) ? [...savedGoals.modes] : [],
      region: typeof savedGoals.region === "string" ? savedGoals.region : "",
      no_finnish: Boolean(savedGoals.no_finnish),
    };
    let saveSearch = true;
    let searchSaved = false;
    let cvCount = cvs.length;
    let cvCreated = false;
    let cvDraft = { role: "", skills: "", language: lang() };

    const fieldName = f => (lang() === "fi" ? f.label_fi : f.label_en);
    const regionName = r => (r.en === r.fi ? r.en : lang() === "fi" ? r.fi : `${r.en} (${r.fi})`);
    const firstName = String(state.user?.name || "").trim().split(/\s+/)[0];

    const shell = h("div", { class: "ob-shell" });
    const progressFill = h("div", { class: "ob-progress-fill" });
    const progressLabel = h("span", { class: "muted small ob-step-label" });
    const topBar = h("header", { class: "ob-top" },
      h("span", { class: "brand ob-brand" },
        h("img", { src: "/static/brand/jobpult-mark.svg", width: 32, height: 32, alt: "" }),
        h("span", null, "jobpult")),
      h("div", { class: "ob-top-right" }, progressLabel, compactToggles()));
    const progressBar = h("div", { class: "ob-progress", role: "progressbar", "aria-valuemin": "1", "aria-valuemax": String(TOTAL_STEPS) },
      progressFill);
    const stage = h("div", { class: "ob-stage" });
    const feedback = h("div", { "aria-live": "polite" });

    shell.append(topBar, progressBar, stage);
    main.replaceChildren(shell);

    function setProgress() {
      const pct = Math.round(((step + 1) / TOTAL_STEPS) * 100);
      progressFill.style.width = `${pct}%`;
      progressBar.setAttribute("aria-valuenow", String(step + 1));
      progressLabel.textContent = t("ob.stepOf", { step: step + 1, total: TOTAL_STEPS });
    }

    async function saveProgress(payload) {
      await api("/api/account/onboarding", { method: "POST", body: payload });
      await getState(true);
    }

    function go(nextStep, direction = "next") {
      dir = direction;
      step = Math.max(0, Math.min(TOTAL_STEPS - 1, nextStep));
      feedback.replaceChildren();
      draw();
      stage.querySelector("h1")?.focus();
    }

    function pultCompanion(poseIdx, celebrate = false) {
      return h("div", { class: `ob-pult${celebrate ? " is-yay" : ""}`, "aria-hidden": "true" },
        h("img", { src: POSES[poseIdx], width: 140, height: 140, alt: "" }));
    }

    function navFooter({ back = true, skipLabel = null, onSkip = null, nextLabel = t("ob.next"), onNext, nextClass = "" }) {
      const actions = h("div", { class: "ob-actions" });
      if (back) {
        actions.append(h("button", { type: "button", class: "secondary", onclick: () => go(step - 1, "prev") }, t("ob.back")));
      }
      const right = h("div", { class: "ob-actions-right" });
      if (skipLabel && onSkip) {
        right.append(h("button", { type: "button", class: "link ob-skip", onclick: onSkip }, skipLabel));
      }
      if (onNext) {
        right.append(h("button", { type: "button", class: nextClass, onclick: onNext }, nextLabel));
      }
      actions.append(right);
      return actions;
    }

    function stepWelcome() {
      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(0),
        h("p", { class: "eyebrow" }, firstName ? t("ob.welcome.hi", { name: firstName }) : t("ob.welcome.eyebrow")),
        h("h1", { tabindex: "-1" }, t("ob.welcome.title.1"), h("span", { class: "serif" }, t("ob.welcome.title.2"))),
        h("p", { class: "muted ob-lede" }, t("ob.welcome.text")),
        feedback,
        navFooter({
          back: false,
          nextLabel: t("ob.welcome.cta"),
          onNext: async e => {
            e.target.disabled = true;
            try {
              await saveProgress({ step: 1 });
              go(1, "next");
            } catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
          },
        }));
    }

    function stepFinnish() {
      const grid = h("div", { class: "ob-choices", role: "radiogroup", "aria-labelledby": "ob-heading" });
      function drawChoices() {
        grid.replaceChildren(...FINNISH_LEVELS.map((lvl, idx) => {
          const active = finnish === lvl;
          const btn = h("button", {
            type: "button",
            role: "radio",
            "aria-checked": String(active),
            class: `ob-choice${active ? " is-selected" : ""}`,
            style: `--i:${idx}`,
            onclick: () => { finnish = lvl; drawChoices(); },
          },
            h("strong", null, t(`account.level.${lvl}`)),
            h("span", { class: "muted small" }, t(`ob.finnish.${lvl}.hint`)));
          return btn;
        }));
      }
      drawChoices();
      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(1),
        h("h1", { id: "ob-heading", tabindex: "-1" }, t("ob.finnish.title")),
        h("p", { class: "muted ob-lede" }, t("ob.finnish.text")),
        grid,
        feedback,
        navFooter({
          onNext: async e => {
            e.target.disabled = true;
            try {
              await saveProgress({ finnish_level: finnish, step: 2 });
              go(2, "next");
            } catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
          },
        }));
    }

    function stepFields() {
      const countEl = h("span", { class: "muted small" });
      const picker = h("div", { class: "field-picker ob-field-picker" });
      const updateCount = () => {
        countEl.textContent = t("account.fields.count", { selected: selectedFields.length, total: state.fields.length });
      };
      const syncCheckboxes = () => {
        for (const inp of picker.querySelectorAll("input[type=checkbox]")) inp.checked = selectedFields.includes(inp.value);
        updateCount();
      };
      picker.append(...state.fields.map((field, idx) => h("label", { class: "field-pill ob-stagger", style: `--i:${Math.min(idx, 10)}` },
        h("input", {
          type: "checkbox",
          value: field.id,
          checked: selectedFields.includes(field.id),
          onchange: e => {
            if (e.target.checked) { if (!selectedFields.includes(field.id)) selectedFields.push(field.id); }
            else selectedFields = selectedFields.filter(id => id !== field.id);
            updateCount();
          },
        }),
        h("span", null, fieldName(field)))));
      updateCount();
      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(2),
        h("h1", { tabindex: "-1" }, t("ob.fields.title")),
        h("p", { class: "muted ob-lede" }, t("ob.fields.text")),
        h("div", { class: "fields-picker-bar" },
          countEl,
          h("span", { class: "fields-picker-actions" },
            h("button", { type: "button", class: "link small", onclick: () => { selectedFields = state.fields.map(f => f.id); syncCheckboxes(); } }, t("account.fields.selectAll")),
            " · ",
            h("button", { type: "button", class: "link small", onclick: () => { selectedFields = []; syncCheckboxes(); } }, t("account.fields.clear")))),
        picker,
        feedback,
        navFooter({
          onNext: async e => {
            if (!selectedFields.length) {
              feedback.replaceChildren(message(t("errors.fields.one"), true));
              return;
            }
            e.target.disabled = true;
            try {
              await saveProgress({ fields: selectedFields, finnish_level: finnish, step: 3 });
              go(3, "next");
            } catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
          },
        }));
    }

    function stepGoals() {
      const typeRow = h("div", { class: "ob-chip-grid" });
      const modeRow = h("div", { class: "ob-chip-grid" });

      function drawGoalChips() {
        typeRow.replaceChildren(...GOAL_TYPES.map((item, idx) => {
          const list = item.kind === "type" ? goals.types : goals.levels;
          const on = list.includes(item.value);
          return h("button", {
            type: "button",
            class: "chip ob-stagger",
            "aria-pressed": String(on),
            style: `--i:${idx}`,
            onclick: () => {
              if (on) {
                if (item.kind === "type") goals.types = goals.types.filter(x => x !== item.value);
                else goals.levels = goals.levels.filter(x => x !== item.value);
              } else {
                list.push(item.value);
              }
              drawGoalChips();
            },
          }, label(item.kind === "type" ? "employment" : "level", item.value));
        }));
        modeRow.replaceChildren(...WORK_MODES.map((m, idx) => {
          const on = goals.modes.includes(m);
          return h("button", {
            type: "button",
            class: "chip ob-stagger",
            "aria-pressed": String(on),
            style: `--i:${idx}`,
            onclick: () => {
              goals.modes = on ? goals.modes.filter(x => x !== m) : [...goals.modes, m];
              drawGoalChips();
            },
          }, label("mode", m));
        }));
      }
      drawGoalChips();

      const regionSelect = h("select", {
        onchange: e => { goals.region = e.target.value; },
      },
        h("option", { value: "", selected: !goals.region }, t("ob.goals.anyRegion")),
        ...state.regions.map(r => h("option", { value: r.code, selected: goals.region === r.code }, regionName(r))));

      const saveSearchCheck = h("input", {
        type: "checkbox",
        checked: saveSearch,
        onchange: e => { saveSearch = e.target.checked; },
      });

      const proceed = async (skip, btn) => {
        btn.disabled = true;
        try {
          goals.no_finnish = finnish === "none" || finnish === "basic";
          await saveProgress({ goals: skip ? {} : goals, step: 4 });
          if (!skip && saveSearch) {
            const q = goalsToQuery(goals, finnish);
            if (q) {
              try {
                await api("/api/searches", { method: "POST", body: { query: q, alerts: true } });
                searchSaved = true;
              } catch {}
            }
          }
          go(4, "next");
        } catch (err) { feedback.replaceChildren(message(err.message, true)); btn.disabled = false; }
      };

      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(3),
        h("h1", { tabindex: "-1" }, t("ob.goals.title")),
        h("p", { class: "muted ob-lede" }, t("ob.goals.text")),
        h("div", { class: "ob-group" }, h("span", { class: "ob-group-label" }, t("ob.goals.types")), typeRow),
        h("div", { class: "ob-group" }, h("span", { class: "ob-group-label" }, t("ob.goals.modes")), modeRow),
        h("label", { class: "field" }, t("ob.goals.region"), regionSelect),
        h("label", { class: "check ob-save-search" }, saveSearchCheck, " ", t("ob.goals.saveSearch")),
        feedback,
        navFooter({
          skipLabel: t("ob.skip"),
          onSkip: e => proceed(true, e.target),
          onNext: e => proceed(false, e.target),
        }));
    }

    function stepCv() {
      if (cvCount > 0) {
        return h("section", { class: `ob-card is-${dir}` },
          pultCompanion(4),
          h("h1", { tabindex: "-1" }, t("ob.cv.title")),
          h("p", { class: "msg" }, t("ob.cv.hasCv", { count: cvCount })),
          feedback,
          navFooter({
            onNext: async e => {
              e.target.disabled = true;
              try { await saveProgress({ step: 5 }); go(5, "next"); }
              catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
            },
          }));
      }

      const roleInput = h("input", {
        type: "text",
        value: cvDraft.role,
        placeholder: t("ob.cv.rolePlaceholder"),
        maxlength: 100,
        oninput: e => { cvDraft.role = e.target.value; },
      });
      const skillsInput = h("input", {
        type: "text",
        value: cvDraft.skills,
        placeholder: t("ob.cv.skillsPlaceholder"),
        maxlength: 400,
        oninput: e => { cvDraft.skills = e.target.value; },
      });
      const langSelect = h("select", { onchange: e => { cvDraft.language = e.target.value; } },
        h("option", { value: "en", selected: cvDraft.language === "en" }, t("lang.en")),
        h("option", { value: "fi", selected: cvDraft.language === "fi" }, t("lang.fi")));

      const skipCv = async e => {
        e.target.disabled = true;
        try { await saveProgress({ step: 5 }); go(5, "next"); }
        catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
      };

      const saveCv = async e => {
        const role = cvDraft.role.trim();
        const skills = cvDraft.skills.trim();
        if (!role && !skills) return skipCv(e);
        e.target.disabled = true;
        try {
          await api("/api/cvs", {
            method: "POST",
            body: {
              title: role || t("ob.cv.titleDefault"),
              language: cvDraft.language,
              content: {
                full_name: state.user?.name || "",
                email: state.user?.email || "",
                target_role: role,
                skills,
              },
            },
          });
          cvCount += 1;
          cvCreated = true;
          await saveProgress({ step: 5 });
          go(5, "next");
        } catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
      };

      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(4),
        h("h1", { tabindex: "-1" }, t("ob.cv.title")),
        h("p", { class: "muted ob-lede" }, t("ob.cv.text")),
        h("div", { class: "ob-cv-form" },
          h("label", { class: "field" }, t("ob.cv.role"), roleInput),
          h("label", { class: "field" }, t("ob.cv.skills"), skillsInput),
          h("label", { class: "field" }, t("ob.cv.language"), langSelect)),
        feedback,
        navFooter({
          skipLabel: t("ob.skip"),
          onSkip: skipCv,
          nextLabel: t("ob.cv.create"),
          onNext: saveCv,
        }));
    }

    function stepReady() {
      const names = state.fields.filter(f => selectedFields.includes(f.id)).map(fieldName);
      const summaryChips = [
        h("span", { class: "setting-chip is-lang" }, t("account.finnishShort", { level: t(`account.level.${finnish}`) })),
        names.length === state.fields.length
          ? h("span", { class: "setting-chip" }, t("account.fields.all", { count: names.length }))
          : h("span", { class: "setting-chip" }, names.slice(0, 2).join(", ") + (names.length > 2 ? ` ${t("account.fields.more", { count: names.length - 2 })}` : "")),
        h("span", { class: "setting-chip" }, cvCreated || cvCount > 0 ? t("ob.ready.cvSaved") : t("ob.ready.cvSkipped")),
      ];
      if (searchSaved) summaryChips.push(h("span", { class: "setting-chip is-lang" }, t("ob.ready.searchSaved")));

      const features = [
        { key: "discover", tone: "butter" },
        { key: "shortlist", tone: "lilac" },
        { key: "prepare", tone: "green" },
      ];

      const finish = (dest) => async e => {
        e.target.disabled = true;
        try {
          await saveProgress({ fields: selectedFields, finnish_level: finnish, complete: true });
          await mountNav();
          location.hash = dest;
        } catch (err) { feedback.replaceChildren(message(err.message, true)); e.target.disabled = false; }
      };

      const discoverQuery = goalsToQuery(goals, finnish);
      const discoverDest = discoverQuery ? `#/jobs?${discoverQuery}` : "#/jobs";

      return h("section", { class: `ob-card is-${dir}` },
        pultCompanion(5, true),
        h("h1", { tabindex: "-1" }, t("ob.ready.title.1"), h("span", { class: "serif" }, t("ob.ready.title.2"))),
        h("p", { class: "muted ob-lede" }, t("ob.ready.text")),
        h("div", { class: "setting-summary ob-summary" }, ...summaryChips),
        h("div", { class: "ob-features" }, ...features.map((feat, idx) =>
          h("div", { class: `ob-feature tone-${feat.tone} ob-stagger`, style: `--i:${idx}` },
            h("strong", null, t(`ob.ready.feat.${feat.key}.title`)),
            h("span", { class: "small" }, t(`ob.ready.feat.${feat.key}.text`))))),
        feedback,
        h("div", { class: "ob-actions" },
          h("button", { type: "button", class: "secondary", onclick: () => go(step - 1, "prev") }, t("ob.back")),
          h("div", { class: "ob-actions-right" },
            h("button", { type: "button", class: "secondary", onclick: finish("#/home") }, t("ob.ready.home")),
            h("button", { type: "button", onclick: finish(discoverDest) }, t("ob.ready.browse")))));
    }

    const BUILDERS = [stepWelcome, stepFinnish, stepFields, stepGoals, stepCv, stepReady];
    function draw() {
      setProgress();
      stage.replaceChildren(BUILDERS[step]());
    }
    draw();
  },
});
