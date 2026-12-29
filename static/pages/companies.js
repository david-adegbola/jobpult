// Saved Companies (#/companies): proactive job-search bookmarks for employers you want to follow
// even when they currently have no open vacancies. Kept strictly separate from saved jobs.
import { api, h, message, register, showFormError } from "../core.js";
import { fullDate, parseDay, t } from "../i18n.js";

const STATUSES = ["Interested", "Monitoring", "Ready to Apply", "Applied"];

// Which box each server error is about, for showFormError. One message covers both links, so it points at
// whichever link isn't a web address (the server adds a missing https:// itself, so check it the same way).
function companyFields(name, careers, website, date, notes) {
  const isLink = v => { try { return !/\s/.test(v) && !!new URL(/^https?:\/\//i.test(v) ? v : `https://${v}`).hostname.includes("."); } catch { return false; } };
  const badLink = () => [careers, website].find(i => i.value.trim() && !isLink(i.value.trim())) || careers;
  return { "company.name": name, "company.duplicate": name, "company.url": badLink, "company.date": date, "company.notes": notes };
}

function statusKey(s) {
  return `companies.status.${s}`;
}

function statusClass(s) {
  if (s === "Ready to Apply") return "tag strength";
  if (s === "Applied") return "tag ai";
  if (s === "Monitoring") return "tag warn";
  return "tag";
}

function formatDay(iso) {
  const d = parseDay(iso);
  return d ? fullDate(d) : iso;
}

register({
  id: "companies",
  async render(main) {
    const feedback = h("div", { "aria-live": "polite" });
    const listWrap = h("div", { class: "companies-list" });
    const countEl = h("p", { class: "muted small", role: "status" });

    let companies = [];
    let filterStatus = "";
    let filterQuery = "";
    let onlyDue = false;

    // ---- Add Company form (proactive bookmarking even with zero open vacancies)
    const addFeedback = h("div", { "aria-live": "polite" });
    const nameIn = h("input", { name: "name", required: true, maxlength: 160, placeholder: t("companies.add.namePlaceholder") });
    const websiteIn = h("input", { name: "website_url", type: "text", inputmode: "url", maxlength: 2000, placeholder: "https://company.fi" });
    const careersIn = h("input", { name: "careers_url", type: "text", inputmode: "url", maxlength: 2000, placeholder: "https://company.fi/careers" });
    const statusIn = h("select", { name: "status" },
      ...STATUSES.map(s => h("option", { value: s }, t(statusKey(s)))));
    const roleIn = h("input", { name: "target_role", maxlength: 160, placeholder: t("companies.add.rolePlaceholder") });
    const reminderDateIn = h("input", { name: "reminder_date", type: "date" });
    const reminderNoteIn = h("input", { name: "reminder_note", maxlength: 300, placeholder: t("companies.add.reminderNotePlaceholder") });
    const notesIn = h("textarea", { name: "notes", rows: 2, maxlength: 4000, placeholder: t("companies.add.notesPlaceholder") });

    const addForm = h("form", {
      class: "company-add-form",
      onsubmit: async e => {
        e.preventDefault();
        addFeedback.replaceChildren();
        const btn = addForm.querySelector("button[type=submit]");
        btn.disabled = true;
        try {
          const res = await api("/api/companies", {
            method: "POST",
            body: {
              name: nameIn.value.trim(),
              website_url: websiteIn.value.trim(),
              careers_url: careersIn.value.trim(),
              status: statusIn.value,
              target_role: roleIn.value.trim(),
              notes: notesIn.value.trim(),
              reminder_date: reminderDateIn.value.trim(),
              reminder_note: reminderNoteIn.value.trim(),
            },
          });
          addForm.reset();
          addFeedback.replaceChildren(message(res.created ? t("companies.added", { name: res.company.name }) : t("companies.alreadySaved", { name: res.company.name })));
          await load();
        } catch (err) {
          showFormError(addForm, addFeedback, err, companyFields(nameIn, careersIn, websiteIn, reminderDateIn, notesIn));
        } finally {
          btn.disabled = false;
        }
      },
    },
      h("div", { class: "company-form-grid" },
        h("label", { class: "field" }, t("companies.field.name"), nameIn),
        h("label", { class: "field" }, t("companies.field.status"), statusIn),
        h("label", { class: "field" }, t("companies.field.careersUrl"), careersIn),
        h("label", { class: "field" }, t("companies.field.websiteUrl"), websiteIn),
        h("label", { class: "field" }, t("companies.field.targetRole"), roleIn),
        h("label", { class: "field" }, t("companies.field.reminderDate"), reminderDateIn)),
      h("label", { class: "field" }, t("companies.field.reminderNote"), reminderNoteIn),
      h("label", { class: "field" }, t("companies.field.notes"), notesIn),
      h("div", { class: "row" },
        h("button", { type: "submit" }, t("companies.add.submit"))),
      addFeedback);

    const addCard = h("details", { class: "card company-add-card", open: true },
      h("summary", { class: "company-add-summary" }, t("companies.add.title")),
      addForm);

    // ---- Filters bar
    const searchIn = h("input", {
      type: "search",
      placeholder: t("companies.filter.search"),
      "aria-label": t("companies.filter.search"),
      oninput: () => { filterQuery = searchIn.value.trim().toLowerCase(); draw(); },
    });
    const statusFilter = h("select", {
      "aria-label": t("companies.field.status"),
      onchange: () => { filterStatus = statusFilter.value; draw(); },
    },
      h("option", { value: "" }, t("companies.filter.allStatuses")),
      ...STATUSES.map(s => h("option", { value: s }, t(statusKey(s)))));
    const dueBtn = h("button", {
      type: "button",
      class: "chip",
      "aria-pressed": "false",
      onclick: () => {
        onlyDue = !onlyDue;
        dueBtn.setAttribute("aria-pressed", onlyDue ? "true" : "false");
        draw();
      },
    }, t("companies.filter.due"));

    const filterBar = h("div", { class: "company-filters" }, searchIn, statusFilter, dueBtn);

    main.replaceChildren(
      h("header", { class: "page-head" },
        h("div", null,
          h("h1", null, t("companies.title.1"), h("span", { class: "serif" }, t("companies.title.2"))),
          h("p", { class: "muted" }, t("companies.lede"))),
        h("div", { class: "page-head-side" },
          h("a", { class: "btn secondary small", href: "/api/calendar.ics" }, t("companies.calendar")))),
      feedback,
      addCard,
      filterBar,
      countEl,
      listWrap);

    function companyCard(c) {
      const cardMsg = h("div", { "aria-live": "polite" });
      const quickStatus = h("select", {
        class: "company-status-select",
        "aria-label": t("companies.statusLabel", { name: c.name }),
        onchange: async () => {
          quickStatus.disabled = true;
          try {
            const res = await api(`/api/companies/${c.id}`, { method: "POST", body: { status: quickStatus.value } });
            companies = companies.map(item => (item.id === c.id ? res.company : item));
            draw();
          } catch (err) {
            cardMsg.replaceChildren(message(err.message, true));
            quickStatus.value = c.status;
          } finally {
            quickStatus.disabled = false;
          }
        },
      }, ...STATUSES.map(s => h("option", { value: s, selected: c.status === s }, t(statusKey(s)))));

      // Inline edit drawer
      const eName = h("input", { value: c.name, required: true, maxlength: 160 });
      const eCareers = h("input", { type: "text", inputmode: "url", value: c.careers_url || "", maxlength: 2000, placeholder: "https://company.fi/careers" });
      const eWebsite = h("input", { type: "text", inputmode: "url", value: c.website_url || "", maxlength: 2000, placeholder: "https://company.fi" });
      const eRole = h("input", { value: c.target_role || "", maxlength: 160 });
      const eDate = h("input", { type: "date", value: c.reminder_date || "" });
      const eRemNote = h("input", { value: c.reminder_note || "", maxlength: 300 });
      const eNotes = h("textarea", { rows: 2, maxlength: 4000, value: c.notes || "" });

      const editForm = h("form", {
        class: "company-edit-form",
        onsubmit: async e => {
          e.preventDefault();
          cardMsg.replaceChildren();
          const btn = editForm.querySelector("button[type=submit]");
          btn.disabled = true;
          try {
            const res = await api(`/api/companies/${c.id}`, {
              method: "POST",
              body: {
                name: eName.value.trim(),
                careers_url: eCareers.value.trim(),
                website_url: eWebsite.value.trim(),
                target_role: eRole.value.trim(),
                reminder_date: eDate.value.trim(),
                reminder_note: eRemNote.value.trim(),
                notes: eNotes.value.trim(),
              },
            });
            companies = companies.map(item => (item.id === c.id ? res.company : item));
            draw();
          } catch (err) {
            showFormError(editForm, cardMsg, err, companyFields(eName, eCareers, eWebsite, eDate, eNotes));
          } finally {
            btn.disabled = false;
          }
        },
      },
        h("div", { class: "company-form-grid" },
          h("label", { class: "field" }, t("companies.field.name"), eName),
          h("label", { class: "field" }, t("companies.field.targetRole"), eRole),
          h("label", { class: "field" }, t("companies.field.careersUrl"), eCareers),
          h("label", { class: "field" }, t("companies.field.websiteUrl"), eWebsite),
          h("label", { class: "field" }, t("companies.field.reminderDate"), eDate),
          h("label", { class: "field" }, t("companies.field.reminderNote"), eRemNote)),
        h("label", { class: "field" }, t("companies.field.notes"), eNotes),
        h("div", { class: "row" },
          h("button", { type: "submit", class: "small" }, t("common.save")),
          h("button", {
            type: "button",
            class: "secondary danger small",
            onclick: async () => {
              if (!window.confirm(t("companies.deleteConfirm", { name: c.name }))) return;
              try {
                await api(`/api/companies/${c.id}/delete`, { method: "POST", body: {} });
                companies = companies.filter(item => item.id !== c.id);
                draw();
              } catch (err) {
                cardMsg.replaceChildren(message(err.message, true));
              }
            },
          }, t("common.delete"))));

      const links = h("div", { class: "row company-links" },
        c.careers_url ? h("a", { class: "btn small", href: c.careers_url, target: "_blank", rel: "noopener" }, t("companies.openCareers")) : "",
        c.website_url ? h("a", { class: "btn secondary small", href: c.website_url, target: "_blank", rel: "noopener" }, t("companies.openWebsite")) : "",
        c.open_jobs_count > 0 ? h("a", { class: "btn secondary small", href: `#/jobs?q=${encodeURIComponent(c.name)}` },
          t("companies.openVacancies", { count: c.open_jobs_count })) : "");

      return h("article", { class: "card company-card" + (c.reminder_due ? " is-due" : "") },
        h("div", { class: "company-card-head" },
          h("div", { class: "company-card-title" },
            h("h2", null, c.name),
            h("div", { class: "row company-badges" },
              h("span", { class: statusClass(c.status) }, t(statusKey(c.status))),
              c.target_role ? h("span", { class: "tag" }, c.target_role) : "",
              c.reminder_date ? h("span", { class: c.reminder_due ? "tag bad" : "tag warn" },
                c.reminder_due
                  ? t("companies.reminderDue", { date: formatDay(c.reminder_date) })
                  : t("companies.reminderOn", { date: formatDay(c.reminder_date) })) : "")),
          h("div", { class: "company-card-controls" }, quickStatus)),
        c.reminder_note ? h("p", { class: "small company-reminder-note" }, h("strong", null, t("companies.field.reminderNote"), ": "), c.reminder_note) : "",
        c.notes ? h("p", { class: "company-notes" }, c.notes) : "",
        links,
        cardMsg,
        h("details", { class: "company-edit-details" },
          h("summary", null, t("companies.edit")),
          editForm));
    }

    function draw() {
      const visible = companies.filter(c => {
        if (filterStatus && c.status !== filterStatus) return false;
        if (onlyDue && !c.reminder_due) return false;
        if (filterQuery) {
          const hay = `${c.name} ${c.target_role} ${c.notes} ${c.reminder_note}`.toLowerCase();
          if (!hay.includes(filterQuery)) return false;
        }
        return true;
      });
      countEl.textContent = t("companies.count", { shown: visible.length, total: companies.length });
      if (!companies.length) {
        listWrap.replaceChildren(h("div", { class: "empty-state" },
          h("p", { class: "empty-title" }, t("companies.empty.title")),
          h("p", null, t("companies.empty.text"))));
        return;
      }
      if (!visible.length) {
        listWrap.replaceChildren(h("div", { class: "empty-state" },
          h("p", { class: "empty-title" }, t("companies.empty.filtered"))));
        return;
      }
      listWrap.replaceChildren(...visible.map(companyCard));
    }

    async function load() {
      try {
        const res = await api("/api/companies", { fresh: true });
        companies = res.companies || [];
        if (companies.length) addCard.open = false;
        draw();
      } catch (err) {
        feedback.replaceChildren(message(err.message, true));
      }
    }

    await load();
  },
});
