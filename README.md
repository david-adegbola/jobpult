# Jobpult

*Your future, one desk at a time.*

Jobpult (formerly JobDesk until November 2026) is a zero-dependency web application for students, graduates, and early-career job seekers across Finland — built around one question international students keep asking: **can I apply to this ad without fluent Finnish?**

Members search open jobs, internships, summer jobs, and thesis positions across 18 career fields, see whether Finnish is required, preferred, or not needed (with the exact sentence from the ad), rank ads against their CV, draft grounded application answers and cover letters, and track applications in one calm workspace.

---

## Key Features

- **Discover & Saved Searches:** Server-side full-text search (SQLite FTS5 with diacritic folding and cross-language role matching, e.g. *"nurse"* finds *Sairaanhoitaja*), one-click **Finnish not required** and **Summer jobs** toggles, URL-persisted filters, and saved searches with email digests after each job check.
- **Finnish Requirement Checker:** Tags each listing as required, advantage, or not needed, quoting the exact source sentence (verified against the ad text), with member accuracy feedback (*"Was this right?"*).
- **Card-Based Onboarding (`#/onboarding`):** Guided 6-step setup with Pult mascot poses (Finnish level, career fields, job-search goals, optional starter CV, and saved search).
- **Shortlist & CV Fit:** Bulk-paste ads/links or shortlist saved jobs for background CV comparison (strengths, gaps, hard blockers, and fit rating).
- **Prepare & Draft an Answer:** Generates tailored CVs, cover letters, and application emails grounded strictly in CV facts — every sentence cites CV fact IDs and unsupported claims are flagged and highlighted.
- **Application Tracker:** Stack-and-rail board with focused stage grids, keyboard-accessible moves, follow-up reminders, and `.ics` calendar export.
- **My CV & What to Study:** Multi-CV editor (EN/FI) with locked-down server-side LaTeX PDF compilation (`cv-templates/default/jobdesk-cv.sty`), plus a skill-gap view showing what skills ads request that your CVs don't yet cover.
- **Bilingual UI & Themes:** Full **English and Finnish** interface (`static/i18n/en.js`, `static/i18n/fi.js`), **System / Light / Dark** themes via CSS `light-dark()`, and on-device ad translation via the browser Translator API.
- **Public SEO Pages & Employer Portal:** Server-rendered `/jobs`, `/jobs/summer`, `/jobs/no-finnish`, `/job/<id>-<slug>` with `schema.org/JobPosting` markup, `/privacy` generated from live server settings, and `/employers.html` for admin-moderated job postings.
- **Ethical Data Sourcing:** Reads only feeds published for reuse (Valtiolle, Kuntarekry, Metsälehti, Metsähallitus) plus an optional Työmarkkinatori API adapter (`core/importers.py`). Respects `robots.txt` on every automatic request; never scrapes job boards.

---

## Technology Stack & Architecture

| Layer | Technology |
|---|---|
| **Backend** | Python 3.11+ standard library only (`http.server.ThreadingHTTPServer`), zero third-party Python packages |
| **Database** | SQLite with numbered migrations (`PRAGMA user_version`), automatic pre-migration backups, FTS5 search |
| **Frontend** | Vanilla HTML, CSS (`light-dark()` tokens), and ES modules (no build step, no bundler, no npm runtime dependencies) |
| **PDF Generation** | Locked-down `pdflatex` compilation using Jobpult's clean-room MIT template (`cv-templates/default/`) |
| **AI (Optional)** | Claude via Anthropic or OpenRouter (`JOBDESK_LLM_MODE=live`); defaults to **mock mode** (keyword rules, zero cost, no API key needed) |
| **Auth** | Passwordless single-use emailed magic links (SHA-256 hashed, 15-min expiry); separate admin accounts require TOTP (RFC 6238) |
| **Deployment** | Ubuntu 24.04 (Oracle Cloud Always Free), Caddy (HTTPS + security headers), systemd service and timers |

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full module map, request lifecycle, database schema, and data flow.

---

## Prerequisites

- **Python 3.11+** (standard library only; no `pip install` needed)
- **Node.js 22+** (optional, for running frontend JS unit tests in `tests/js/`)
- **TeX Live (`pdflatex`)** (optional, required only for compiling CV and cover letter PDFs)
- **Isolated container runtime** (Docker or VM) — per [AGENTS.md](AGENTS.md), code execution, tests, and browser checks should run in an isolated container rather than directly on a personal host machine.

---

## Quick Start (Development Container)

1. **Copy environment configuration (optional):**
   ```bash
   cp .env.example .env
   ```
   Defaults run in **mock AI mode** with `JOBDESK_EMAIL_BACKEND=log` (sign-in links print to the server log).

2. **Create a local administrator account (optional):**
   ```bash
   python3 scripts/create_admin.py
   ```

3. **Seed fictional demo jobs (optional):**
   ```bash
   JOBDESK_DATA=/tmp/jobdesk-demo python3 scripts/seed_demo.py
   ```
   Use `--remove` to delete seeded demo jobs.

4. **Start the server:**
   ```bash
   python3 server.py --no-browser
   ```
   Serves at `http://127.0.0.1:8765`.

---

## Environment Variables

Jobpult reads environment variables only (it does not auto-load `.env`). See [`.env.example`](.env.example) and [`config.py`](config.py) for all options:

| Variable | Default | Purpose |
|---|---|---|
| `JOBDESK_DATA` | `./data` | Directory for `jobdesk.db` and cached PDFs |
| `JOBDESK_HOST` / `JOBDESK_PORT` | `127.0.0.1` / `8765` | Listen address and port |
| `JOBDESK_SECURE_COOKIE` | `0` | Set `1` behind HTTPS (Caddy) |
| `JOBDESK_PUBLIC_URL` | `http://localhost:8765` | Base URL used in emailed sign-in links and alerts |
| `JOBDESK_OPEN_SIGNUP` | `1` | `1` open signup; `0` invitation codes only |
| `JOBDESK_EMAIL_BACKEND` | `log` | `log` (dev console), `smtp`, or `memory` (tests) |
| `JOBDESK_LLM_MODE` | `mock` | `mock` (offline rules) or `live` (requires `ANTHROPIC_API_KEY` or `OPENROUTER_API_KEY`) |
| `JOBDESK_LLM_MODEL` | `claude-haiku-5-5` | Model used in `live` mode |
| `JOBDESK_AI_DAILY_LIMIT` | `200` | Daily AI shortlist checks per member |
| `JOBDESK_PUBLIC_INDEXING` | `0` | Set `1` only after privacy controller details (`JOBDESK_PRIVACY_CONTROLLER`, `JOBDESK_PRIVACY_CONTACT`, `JOBDESK_HOSTING`) are set |
| `JOBDESK_TWITTER_CREATOR` | *(empty)* | Optional X/Twitter creator handle for public-page cards |
| `JOBDESK_TMT_API_URL` / `JOBDESK_TMT_API_KEY` | *(empty)* | Työmarkkinatori search API credentials |
| `JOBDESK_ENABLE_SOURCES` | *(empty)* | Comma-separated opt-in sources with written site permission |

---

## Testing & Verification

Run all tests inside an isolated, offline container (see [AGENTS.md](AGENTS.md)):

```bash
# Python unit, DB, migration, and HTTP API tests (300+ tests)
python3 -m unittest discover -s tests -v

# Frontend JS tests (i18n parity, router navigation, tracker model)
node --test tests/js/*.test.mjs

# Report quoted English strings outside static/i18n/ dictionaries
python3 scripts/check_untranslated.py

# Offline Firefox browser checks (360px overflow, WCAG AA contrast, live i18n/theme switching)
# Requires the jobdesk-shots:local image; see header of scripts/check_i18n_browser.mjs
```

---

## Production Deployment (Oracle Cloud / Ubuntu 24.04)

1. Provision an Ubuntu 24.04 VM and open TCP ports `80` and `443`.
2. Initial install from a committed checkout:
   ```bash
   deploy/deploy.sh ubuntu@<server-ip> --setup
   ```
3. Add private environment variables (`JOBDESK_PUBLIC_URL`, SMTP, privacy controller details, optional LLM key) to `/srv/jobdesk/private.env` on the server (readable only by user `jobdesk`).
4. Create the production administrator (sets up TOTP):
   ```bash
   ssh -t ubuntu@<ip> 'sudo -u jobdesk env JOBDESK_DATA=/srv/jobdesk/data python3 /srv/jobdesk/app/scripts/create_admin.py'
   ```
5. Subsequent deploys (only committed `HEAD` files are archived and sent):
   ```bash
   deploy/deploy.sh ubuntu@<server-ip>
   ```

### Public search indexing and link previews

The public job pages, employer form, and privacy notice use the HTTPS canonical host `https://129-151-219-49.sslip.io`.
On the production server, set `JOBDESK_PUBLIC_URL=https://129-151-219-49.sslip.io` and enable
`JOBDESK_PUBLIC_INDEXING=1` only after the privacy controller, contact, and hosting details are complete.
The signed-in workspace remains `noindex`. The server generates `robots.txt` and `sitemap.xml` from currently
indexable pages and live public job listings.

The default social preview image is `static/brand/og-image.png` (1200×630 PNG); page-specific PNG/JPEG
overrides are supported via `public.layout()`.

After enabling indexing, verify `https://129-151-219-49.sslip.io/robots.txt`, `/sitemap.xml`, and the canonical,
Open Graph, X card, and PNG icon/image URLs over HTTPS, including the preview image dimensions. Submit the sitemap in Google Search Console and Bing
Webmaster Tools. Refresh a representative public URL in LinkedIn Post Inspector; X, Slack, and WhatsApp may also
cache previews, so re-share or refresh those URLs after changing preview metadata.

| Day-to-day task | Command |
|---|---|
| View live logs | `ssh ubuntu@<ip> journalctl -u jobdesk -n 50` |
| Download database backup | `deploy/backup.sh ubuntu@<ip>` → `data/backups/` |
| Run scheduled job check manually | `python3 server.py --check-jobs` |

See [`docs/PILOT-DEPLOYMENT.md`](docs/PILOT-DEPLOYMENT.md) for pilot checklists and [`docs/CHANGES-EXPLAINED.md`](docs/CHANGES-EXPLAINED.md) for a plain-English history of every major feature.

---

## Accessibility

Jobpult targets **WCAG 2.1 Level AA** across all user-facing flows: keyboard operation, visible focus rings, accessible names/labels, ≥ 4.5:1 text contrast in both light and dark modes, 320–360 px mobile reflow without horizontal overflow, and `prefers-reduced-motion` support. This is a development target rather than a formal third-party certification.

---

## Troubleshooting

- **Sign-in link doesn't arrive locally:** In development (`JOBDESK_EMAIL_BACKEND=log`), links are printed in the server terminal output rather than emailed.
- **Public pages return `noindex`:** Both `JOBDESK_PUBLIC_INDEXING=1` and the three privacy controller variables (`JOBDESK_PRIVACY_CONTROLLER`, `JOBDESK_PRIVACY_CONTACT`, `JOBDESK_HOSTING`) must be set.
- **PDF download fails in dev:** Ensure `pdflatex` and required TeX Live packages are installed inside your container (tests automatically skip PDF compilation tests when `pdflatex` is absent).
- **AI features return mock output:** Set `JOBDESK_LLM_MODE=live`, provide `ANTHROPIC_API_KEY` or `OPENROUTER_API_KEY`, and enable **AI with your CV** under Account → Settings.

---

## Renaming Leftovers

Several internal identifiers intentionally still use `jobdesk` to avoid breaking live server paths, sessions, and storage without a planned migration: `JOBDESK_*` environment variables, `data/jobdesk.db`, the `jobdesk_session` cookie, `jobdesk:*` `localStorage` keys, `@jobdesk.local` calendar UIDs, the `JobDesk/1.0` crawler User-Agent, `cv-templates/default/jobdesk-cv.sty`, and systemd/path names in `deploy/`.

---

## Contributing & Security

- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md).
- **Security:** See [SECURITY.md](SECURITY.md) and [AGENTS.md](AGENTS.md).
- **Licensing:** The clean-room CV LaTeX template in `cv-templates/default/` is MIT-licensed ([LICENSE](cv-templates/default/LICENSE)); self-hosted fonts in `static/fonts/` use the SIL Open Font License; Statistics Finland place names (`taxonomy/places.json`) are CC BY 4.0. No repository-wide open-source licence has been declared yet (all rights reserved until chosen).
