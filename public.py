"""Public pages: open jobs anyone can browse without an account, written as plain HTML on the server so
search engines can read them.

    /jobs                         every open public job, with ?q= &page= (searches are noindex)
    /jobs/summer  /jobs/no-finnish  /jobs/remote
    /jobs/field/<id>  /jobs/level/<level>  /jobs/type/<type>  /jobs/town/<town>  /jobs/region/<region>
    and combinations in that order: /jobs/field/it/level/internship/town/tampere
    /job/<id>-<title>             one job, with schema.org JobPosting data
    /sitemap.xml  /robots.txt

What is public (is_public): open shared listings from the sources in sources.json (unless a source says
"public_pages": false; Työmarkkinatori's terms are being checked) and approved employer ads. Never: a
member's own saved jobs, jobs members shared, the administrator's own job types, closed listings, or any
contact detail. Ad text from feeds is shown as a short excerpt with a link to the original ad; an
employer's own ad is shown in full.

Every page sends X-Robots-Tag: pages with jobs are "index, follow"; empty pages, keyword searches and
closed jobs are "noindex, follow". Everything else on the site stays "noindex, nofollow" (server.py).
Standard library only; every value is escaped.
"""

import json
import re
import unicodedata
from datetime import date, datetime
from html import escape
from urllib.parse import urlencode, urlsplit

import config
import db
import mailer
import scraper

# The tiny <head> script that applies the stored theme and language before the first paint. It lives in
# static/index.html; the public pages use the same text, so the three copies can't drift apart.
FIRST_PAINT_SCRIPT = re.search(r"<script>/\* first-paint prefs \*/.*?</script>",
                               (config.APP / "static" / "index.html").read_text(encoding="utf-8")).group(0)
import search
from core import jobmeta
from core import places as core_places

PAGE_SIZE = 20
EXCERPT_CHARS = 600
PUBLIC_EXTRA_SOURCES = {"Employer", "Demo"}       # not in sources.json; Demo only exists in development data
CANONICAL_ORIGIN = "https://jobpult.duckdns.org"
OG_IMAGE_PATH = "/static/brand/og-image.png"
OG_IMAGE_WIDTH = 1200
OG_IMAGE_HEIGHT = 630
INDEX = "index, follow"
NOINDEX = "noindex, follow"


def privacy_complete():
    """True when the privacy notice names who is responsible, how to reach them and where the data is."""
    return bool(config.PRIVACY_CONTROLLER and config.PRIVACY_CONTACT and config.HOSTING)


def indexable():
    """What a page that may be indexed says: index only when JOBDESK_PUBLIC_INDEXING is on (default off) and
    the privacy notice is complete."""
    return INDEX if config.PUBLIC_INDEXING and privacy_complete() else "noindex, nofollow"


def _seo_origin():
    """Use the configured HTTPS host, but never publish local or example URLs in SEO metadata."""
    parsed = urlsplit(config.PUBLIC_URL)
    hostname = (parsed.hostname or "").lower()
    if (parsed.scheme == "https" and hostname and hostname not in {"localhost", "127.0.0.1", "::1", "example.com"}
            and not hostname.endswith((".example", ".test"))):
        return f"https://{parsed.netloc}"
    return CANONICAL_ORIGIN


def _meta_description(description):
    description = " ".join((description or "").split())
    if not description:
        description = "Find jobs, internships, summer jobs and thesis positions in Finland with Jobpult."
    if len(description) < 120:
        description += " Explore role details and application guidance for students and graduates in Finland."
    if len(description) > 160:
        description = description[:157].rsplit(" ", 1)[0].rstrip(" .,:;") + "..."
    return description


LEVEL_NOUN = {"thesis": "Thesis positions", "internship": "Internships", "trainee": "Trainee programmes",
              "entry": "Entry-level jobs", "experienced": "Jobs for experienced people"}
TYPE_NOUN = {"summer": "Summer jobs", "part_time": "Part-time jobs", "full_time": "Full-time jobs",
             "fixed_term": "Fixed-term jobs", "permanent": "Permanent jobs", "apprenticeship": "Apprenticeships",
             "gig": "Gig work"}
LABEL = {
    "level": {"thesis": "Thesis", "internship": "Internship", "trainee": "Trainee programme", "entry": "Entry level",
              "experienced": "Experienced"},
    "type": {"summer": "Summer job", "full_time": "Full-time", "part_time": "Part-time", "fixed_term": "Fixed-term",
             "permanent": "Permanent", "apprenticeship": "Apprenticeship", "gig": "Gig work"},
    "mode": {"onsite": "On site", "hybrid": "Hybrid", "remote": "Remote"},
    "permit": {"citizenship": "Finnish citizenship required", "security_clearance": "Security clearance",
               "eu_eea": "EU/EEA right to work", "right_to_work": "Needs the right to work in Finland",
               "sponsorship": "Visa or permit support offered"},
    "finnish": {"required": "Finnish required", "preferred": "Finnish an advantage", "not_needed": "Finnish not needed",
                "unclear": "Finnish not mentioned"},
    "period": {"hour": "/ hour", "month": "/ month", "year": "/ year"},
}
# schema.org JobPosting employmentType
SCHEMA_TYPE = {"full_time": "FULL_TIME", "part_time": "PART_TIME", "fixed_term": "TEMPORARY", "summer": "TEMPORARY",
               "gig": "PER_DIEM", "permanent": "FULL_TIME"}
SCHEMA_PERIOD = {"hour": "HOUR", "month": "MONTH", "year": "YEAR"}


# ---------------------------------------------------------------- slugs and visibility

def slugify(text):
    text = (text or "").lower().replace("ä", "a").replace("ö", "o").replace("å", "a")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


class Slugs:
    def __init__(self):
        places = core_places.load()
        self.town = {slugify(m["fi"]): m["code"] for m in places.municipalities}
        self.town_slug = {code: slug for slug, code in self.town.items()}
        self.region = {slugify(r["en"]): r["code"] for r in places.regions}
        self.region_slug = {code: slug for slug, code in self.region.items()}
        self.field = {f["id"].replace("_", "-"): f["id"] for f in scraper.TAXONOMY.fields}
        self.level = {code: code for code in jobmeta.LEVELS}
        self.type = {code.replace("_", "-"): code for code in jobmeta.EMPLOYMENT_TYPES}


_slugs = None


def slugs():
    global _slugs
    if _slugs is None:
        _slugs = Slugs()
    return _slugs


def is_public(job, include_closed=False):
    """True for a shared listing anyone may see (see the module docstring). include_closed: also closed
    ones (a job page then says the ad has closed)."""
    if job.get("private") or job.get("user_id") != 1:
        return False
    if job.get("listing_status") == "expired" and not include_closed:
        return False
    if job.get("source") in PUBLIC_EXTRA_SOURCES:
        return True
    source = scraper.SOURCE_BY_NAME.get(job.get("source") or "")
    # Only sources that are switched on (their terms checked) and don't opt out of public pages
    return bool(source) and scraper._enabled(source) and source.get("public_pages", True) is True


def public_jobs():
    return [job for job in db.list_jobs(1) if is_public(job)]


def finnish_free(job):
    return jobmeta.finnish_not_required(job)


def job_path(job):
    return f"/job/{job['id']}-{slugify(job.get('title'))[:60] or 'job'}"


# ---------------------------------------------------------------- landing paths <-> filters

def filters_for_path(path):
    """The search filters for a /jobs/... path, or None when the path names something that doesn't exist."""
    f = search.parse_filters("")
    f["field"] = []
    parts = [p for p in path.split("/")[2:] if p]
    s = slugs()
    i = 0
    while i < len(parts):
        part = parts[i]
        if part == "summer":
            f["type"] = sorted(set(f["type"]) | {"summer"})
        elif part == "no-finnish":
            f["no_finnish"] = True
        elif part == "remote":
            f["mode"] = ["remote"]
        elif part in ("field", "level", "type", "town", "region") and i + 1 < len(parts):
            value = getattr(s, part).get(parts[i + 1])
            if not value:
                return None
            key = {"town": "municipality"}.get(part, part)
            if key in ("field", "level", "type"):
                f[key] = sorted(set(f[key]) | {value})
            else:
                f[key] = value
            i += 1
        else:
            return None
        i += 1
    return f


def path_for(f):
    """The canonical landing path for filters (field, level, type, place, then the flags)."""
    s = slugs()
    parts = ["/jobs"]
    for value in f.get("field") or []:
        parts += ["field", value.replace("_", "-")]
    for value in f.get("level") or []:
        parts += ["level", value]
    for value in f.get("type") or []:
        if value != "summer":
            parts += ["type", value.replace("_", "-")]
    if f.get("municipality"):
        parts += ["town", s.town_slug[f["municipality"]]]
    elif f.get("region"):
        parts += ["region", s.region_slug[f["region"]]]
    if "summer" in (f.get("type") or []):
        parts.append("summer")
    if f.get("mode") == ["remote"]:
        parts.append("remote")
    if f.get("no_finnish"):
        parts.append("no-finnish")
    return "/".join(parts)


def describe(f):
    """(h1, title, one-sentence description) for a landing page."""
    places = core_places.load()
    noun = "Jobs"
    if f["level"]:
        noun = LEVEL_NOUN[f["level"][0]]
    elif f["type"]:
        noun = TYPE_NOUN[f["type"][0]]
    if f["mode"] == ["remote"]:
        noun = f"Remote {noun[0].lower()}{noun[1:]}"
    place = places.name(f["municipality"]) if f["municipality"] else (
        places.name(f["region"], "en") if f["region"] else "Finland")
    field = scraper.TAXONOMY.name(f["field"][0]) if f["field"] else ""
    h1 = f"{field}: {noun[0].lower()}{noun[1:]} in {place}" if field else f"{noun} in {place}"
    if f["no_finnish"]:
        h1 += " where Finnish isn't required"
    title = f"{h1} · Jobpult"
    description = (f"Open {noun.lower()} in {place}" + (f" in {field.lower()}" if field else "")
                   + (", where Finnish isn't required" if f["no_finnish"] else "")
                   + ", for students, graduates and early-career people. Updated twice a day; every ad links to the original.")
    return h1, title, description


# ---------------------------------------------------------------- HTML

def _date(iso):
    try:
        d = date.fromisoformat((iso or "")[:10])
    except ValueError:
        return ""
    return f"{d.day}.{d.month}.{d.year}"


def _salary(job):
    if job.get("salary_min") is None:
        return ""
    fmt = lambda n: f"{n:,.2f}".rstrip("0").rstrip(".").replace(",", " ")
    low, high = job["salary_min"], job.get("salary_max") or job["salary_min"]
    amount = f"€{fmt(low)}" + (f"–{fmt(high)}" if high != low else "")
    return f"{amount} {LABEL['period'].get(job.get('salary_period'), '')}".strip()


def _tags(job):
    tags = db.tags_of(job)
    out = [LABEL["type"][t] for t in tags["employment_types"] if t == "summer"]
    out += [LABEL["level"][t] for t in tags["levels"]]
    out += [LABEL["type"][t] for t in tags["employment_types"] if t != "summer"]
    if job.get("work_mode"):
        out.append(LABEL["mode"][job["work_mode"]])
    level = job.get("lang_fi") or "unclear"
    out.append("No Finnish mentioned (English ad)" if level == "unclear" and finnish_free(job) else LABEL["finnish"][level])
    if _salary(job):
        out.append(_salary(job))
    return out


def _place(job):
    places = core_places.load()
    return places.name(job.get("municipality_code") or "") or job.get("location") or (
        "Remote" if job.get("work_mode") == "remote" else "")


def _lang(job):
    """A lang attribute for text in the ad's own language (screen readers pronounce Finnish as Finnish)."""
    language = job.get("ad_language") or ""
    return f' lang="{language}"' if language in ("fi", "sv") else ""


def card(job):
    meta = " · ".join(escape(x) for x in [job.get("company") or "", _place(job),
                                           f"closes {_date(job['deadline'])}" if job.get("deadline") else ""] if x)
    tags = "".join(f'<span class="tag">{escape(t)}</span>' for t in _tags(job))
    return (f'<article class="job-card public-card"><div class="job-main">'
            f'<h3><a href="{job_path(job)}"{_lang(job)}>{escape(job["title"])}</a></h3>'
            f'<p class="job-meta muted">{meta}</p><p class="job-tags">{tags}</p></div></article>')


def layout(title, description, body, canonical, robots=INDEX, extra_head="", og_type="website",
           og_image=OG_IMAGE_PATH, og_image_alt="Jobpult — Jobs, internships and summer jobs in Finland",
           og_image_width=OG_IMAGE_WIDTH, og_image_height=OG_IMAGE_HEIGHT):
    origin = _seo_origin()
    url = origin + canonical
    if og_image.startswith("https://"):
        image = og_image
    elif og_image.startswith("/"):
        image = origin + og_image
    else:
        image = ""
    image_path = image.split("?", 1)[0].lower()
    if not image or not image_path.endswith((".png", ".jpg", ".jpeg")):
        raise ValueError("Social preview images must use an absolute HTTPS or root-relative PNG/JPEG path.")
    image_type = "image/png" if image_path.endswith(".png") else "image/jpeg"
    image_dims = ""
    if og_image_width and og_image_height:
        image_dims = (f'\n  <meta property="og:image:width" content="{int(og_image_width)}">'
                      f'\n  <meta property="og:image:height" content="{int(og_image_height)}">')
    description = _meta_description(description)
    creator = getattr(config, "TWITTER_CREATOR", "")
    twitter_creator = f'\n  <meta name="twitter:creator" content="{escape(creator)}">' if creator else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{escape(title)}</title>
  <meta name="description" content="{escape(description)}">
  <meta name="robots" content="{robots}">
  <link rel="canonical" href="{escape(url)}">
  <meta property="og:type" content="{escape(og_type)}">
  <meta property="og:locale" content="en_US">
  <meta property="og:title" content="{escape(title)}">
  <meta property="og:description" content="{escape(description)}">
  <meta property="og:url" content="{escape(url)}">
  <meta property="og:image" content="{escape(image)}">
  <meta property="og:image:type" content="{image_type}">{image_dims}
  <meta property="og:image:alt" content="{escape(og_image_alt)}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{escape(title)}">
  <meta name="twitter:description" content="{escape(description)}">
  <meta name="twitter:image" content="{escape(image)}">
  <meta name="twitter:image:alt" content="{escape(og_image_alt)}">{twitter_creator}
  <meta name="theme-color" content="#FBF7EF" media="(prefers-color-scheme: light)">
  <meta name="theme-color" content="#12110D" media="(prefers-color-scheme: dark)">
  {FIRST_PAINT_SCRIPT}
  <meta property="og:site_name" content="Jobpult">
  <link rel="icon" href="/apple-touch-icon.png" type="image/png" sizes="180x180">
  <link rel="icon" href="/favicon.ico" sizes="16x16 32x32 48x48">
  <link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <link rel="manifest" href="/static/manifest.webmanifest">
  <link rel="stylesheet" href="/static/fonts/fonts.css">
  <link rel="stylesheet" href="/static/style.css">{extra_head}
</head>
<body class="public-page">
  <a class="skip-link" href="#page" data-i18n="shell.skip">Skip to content</a>
  <header class="top">
    <a class="brand" href="/jobs" aria-label="Jobpult: find jobs" data-i18n-label="public.home">
      <img src="/static/brand/jobpult-mark.svg" width="36" height="36" alt="">
      <span>jobpult</span>
    </a>
    <nav class="public-nav" aria-label="Main" data-i18n-label="public.nav">
      <a href="/jobs" data-i18n="public.nav.jobs">Find jobs</a><a href="/jobs/summer" data-i18n="public.nav.summer">Summer jobs</a>
      <a href="/jobs/no-finnish" data-i18n="public.nav.noFinnish">Finnish not required</a>
      <a href="/employers.html" data-i18n="public.nav.employers">For employers</a>
    </nav>
    <div class="top-actions"><a class="btn secondary small" href="/#/jobs" data-i18n="public.signIn">Sign in</a></div>
  </header>
  <main id="page" tabindex="-1" class="public-main">
{body}
  </main>
  <footer class="public-footer muted small">
    <p data-i18n="public.footer">Jobpult lists open jobs, internships, summer jobs and thesis positions in Finland from public job feeds
      (Valtiolle, Kuntarekry and others) and from employers. Every ad links to the original; apply there.</p>
    <p><a href="/jobs" data-i18n="public.footer.all">All jobs</a> · <a href="/employers.html" data-i18n="auth.postJob">Post a job</a> ·
      <a href="/privacy" data-i18n="auth.privacy">Privacy</a> · <a href="/#/jobs" data-i18n="public.footer.signIn">Sign in to save jobs and track applications</a></p>
  </footer>
  <script type="module" src="/static/public-prefs.js"></script>
</body>
</html>
"""


_NOT_FOUND = {
    # kind: (page title, eyebrow, headline, lede), each with its i18n key suffix
    "page": ("Page not found · Jobpult", "Page not found", "This page isn’t hiring.",
             "The address may be mistyped, or the page has moved. Every open job is still here."),
    "job": ("Job not found · Jobpult", "Job not found", "This job has left the board.",
            "The employer may have filled it or taken the ad down. Similar jobs are probably still open."),
}


def not_found(kind="page"):
    """(404, html, robots) for an unknown public address ("page") or a job that is no longer listed ("job")."""
    title, eyebrow, headline, lede = _NOT_FOUND[kind]
    links = (("/jobs", "public.nav.jobs", "Find jobs"), ("/jobs/summer", "public.nav.summer", "Summer jobs"),
             ("/jobs/no-finnish", "public.nav.noFinnish", "Finnish not required"),
             ("/employers.html", "public.nav.employers", "For employers"))
    items = "".join(f'<li><a href="{href}" data-i18n="{key}">{text}</a></li>' for href, key, text in links)
    body = f"""<section class="not-found" aria-labelledby="not-found-title">
  <div class="not-found-copy">
    <p class="not-found-code"><span class="not-found-badge">404</span><span data-i18n="notFound.{kind}.eyebrow">{eyebrow}</span></p>
    <h1 id="not-found-title" data-i18n="notFound.{kind}.title">{headline}</h1>
    <p class="lede" data-i18n="notFound.{kind}.lede">{lede}</p>
    <form class="not-found-search" role="search" action="/jobs" method="get">
      <input type="search" name="q" aria-label="Search jobs" data-i18n-label="discover.search.label"
             placeholder="Job title, skill or employer, in English or Finnish">
      <button type="submit" data-i18n="discover.search.button">Search</button>
    </form>
    <nav aria-label="Popular pages" data-i18n-label="notFound.links"><ul class="not-found-links">{items}</ul></nav>
  </div>
  <div class="not-found-art" aria-hidden="true">
    <span class="not-found-digits">404</span>
    <img src="/static/brand/pult-thinking.svg" width="200" height="200" alt="">
  </div>
</section>"""
    return 404, layout(title, lede, body, "/jobs", NOINDEX), NOINDEX


def _website_json_ld():
    origin = _seo_origin()
    return json.dumps({
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": f"{origin}/#organization",
                "name": "Jobpult",
                "url": f"{origin}/jobs",
                "logo": f"{origin}/static/brand/icon-512.png",
                "sameAs": ["https://github.com/david-adegbola/jobpult"],
            },
            {
                "@type": "WebSite",
                "@id": f"{origin}/#website",
                "name": "Jobpult",
                "url": f"{origin}/jobs",
                "description": "Find jobs, internships, summer jobs and thesis positions in Finland.",
                "inLanguage": "en",
                "publisher": {"@id": f"{origin}/#organization"},
                "potentialAction": {
                    "@type": "SearchAction",
                    "target": {
                        "@type": "EntryPoint",
                        "urlTemplate": f"{origin}/jobs?q={{search_term_string}}",
                    },
                    "query-input": "required name=search_term_string",
                },
                "sameAs": ["https://github.com/david-adegbola/jobpult"],
            },
            {
                "@type": "SoftwareApplication",
                "name": "Jobpult",
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Web",
                "url": f"{origin}/jobs",
                "description": "Job search, CV preparation and application tracking for students and graduates in Finland.",
                "publisher": {"@id": f"{origin}/#organization"},
                "sameAs": ["https://github.com/david-adegbola/jobpult"],
            },
        ],
    }, ensure_ascii=False).replace("<", "\\u003c")


def _breadcrumb_json_ld(items):
    origin = _seo_origin()
    return json.dumps({
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": index,
                "name": name,
                "item": origin + href,
            }
            for index, (name, href) in enumerate(items, start=1)
        ],
    }, ensure_ascii=False).replace("<", "\\u003c")


def _ad_slot(name):
    """A reserved place for an advert (AdSense is not switched on; JOBDESK_AD_SLOTS=1 shows the space)."""
    return f'<aside class="ad-slot" data-ad-slot="{name}" aria-label="Advertisement"></aside>' if config.AD_SLOTS else ""


def _links(title, items):
    if not items:
        return ""
    lis = "".join(f'<li><a href="{escape(href)}">{escape(text)}</a> <span class="muted">{n}</span></li>'
                  for text, href, n in items)
    return f'<section class="public-links"><h2>{escape(title)}</h2><ul>{lis}</ul></section>'


def landing(path, query=""):
    """(status, html, robots) for /jobs and its landing paths; status 404 when the path is unknown."""
    f = filters_for_path(path)
    if f is None:
        return not_found("page")
    asked = search.parse_filters(query)
    f["q"], f["page"], f["sort"] = asked["q"], asked["page"], asked["sort"]
    results, facets = search.run(public_jobs(), f, finnish_free)
    shown, page, pages = search.page_of(results, f["page"], PAGE_SIZE)
    h1, title, description = describe(f)
    canonical = path_for(f) + (f"?page={page}" if page > 1 else "")
    robots = indexable() if results and page == 1 and not f["q"] and f["sort"] == "newest" else NOINDEX
    places = core_places.load()

    # Our own words about what is listed (not only the ads themselves)
    total = len(results)
    towns = sorted(facets["municipality"].items(), key=lambda kv: -kv[1])
    summary = [f"{total} open {('ad' if total == 1 else 'ads')}."]
    if towns:
        summary.append("Most are in " + ", ".join(places.name(c) for c, _ in towns[:3]) + ".")
    if total and not f["no_finnish"]:
        summary.append(f"{facets['no_finnish']} of them can be applied to without Finnish.")
    if facets["summer"] and "summer" not in f["type"]:
        summary.append(f"{facets['summer']} are summer jobs.")

    def nearby(values, make):
        items = []
        for value, n in sorted(values.items(), key=lambda kv: -kv[1]):
            g = dict(f, page=1, q="")
            g = make(g, value)
            if g is not None and path_for(g) != path_for(f):
                items.append((value, path_for(g), n))
        return items[:10]

    town_links = [(places.name(c), p, n) for c, p, n in nearby(
        facets["municipality"], lambda g, c: {**g, "municipality": c, "region": ""})]
    field_links = [(scraper.TAXONOMY.name(x), p, n) for x, p, n in nearby(facets["field"], lambda g, x: {**g, "field": [x]})]
    level_links = [(LEVEL_NOUN[x], p, n) for x, p, n in nearby(facets["level"], lambda g, x: {**g, "level": [x]})]
    quick = []
    if "summer" not in f["type"] and facets["summer"]:
        quick.append(("Summer jobs", path_for({**f, "type": sorted(set(f["type"]) | {"summer"})}), facets["summer"]))
    if not f["no_finnish"] and facets["no_finnish"]:
        quick.append(("Finnish not required", path_for({**f, "no_finnish": True}), facets["no_finnish"]))

    search_form = (f'<form class="discover-search" role="search" action="{escape(path_for(f))}" method="get">'
                   f'<input type="search" name="q" value="{escape(f["q"])}" aria-label="Search these jobs" '
                   f'placeholder="Job title, skill or employer, in English or Finnish">'
                   f'<button type="submit">Search</button></form>')
    cards = [card(job) for job in shown]
    if len(cards) > 5:
        cards.insert(5, _ad_slot("results"))
    listing = ('<h2 class="visually-hidden">Open jobs</h2><div class="job-list">' + "".join(cards) + "</div>") if shown else (
        '<div class="empty-state"><p class="empty-title">No open ads here right now</p>'
        '<p><a href="/jobs">See all open jobs</a>, or sign in to get new ads as they come.</p></div>')
    pager = ""
    if pages > 1:
        def page_link(n):
            params = {k: v for k, v in (("q", f["q"]), ("page", n if n > 1 else "")) if v}
            return escape(path_for(f) + (f"?{urlencode(params)}" if params else ""))
        prev_link = f'<a class="btn secondary small" rel="prev" href="{page_link(page - 1)}">Previous</a>' if page > 1 else ""
        next_link = f'<a class="btn secondary small" rel="next" href="{page_link(page + 1)}">Next</a>' if page < pages else ""
        pager = f'<nav class="row pager" aria-label="Pages">{prev_link}<span class="muted small">Page {page} of {pages}</span>{next_link}</nav>'
    body = (f'<p class="eyebrow">Open jobs in Finland</p><h1>{escape(h1)}</h1>'
            f'<p class="muted lede">{escape(" ".join(summary))}</p>{search_form}'
            + (f'<p class="row chip-row">' + "".join(
                f'<a class="chip" href="{escape(href)}">{escape(text)} <span class="toggle-count">{n}</span></a>'
                for text, href, n in quick) + "</p>" if quick else "")
            + listing + pager
            + '<div class="public-related">'
            + _links("By town", town_links) + _links("By field", field_links) + _links("By level", level_links)
            + "</div>")
    structured = ""
    if robots == INDEX:
        if path == "/jobs":
            structured = f'\n  <script type="application/ld+json">{_website_json_ld()}</script>'
        else:
            structured = f'\n  <script type="application/ld+json">{_breadcrumb_json_ld([("Jobs", "/jobs"), (h1, path_for(f))])}</script>'
    return 200, layout(title, description, body, canonical, robots, structured), robots


def _json_ld(job):
    places = core_places.load()
    tags = db.tags_of(job)
    data = {
        "@context": "https://schema.org/", "@type": "JobPosting",
        "title": job["title"],
        "description": escape(_description(job)[0]).replace("\n", "<br>"),
        "datePosted": (job.get("posted") or job.get("first_seen") or "")[:10],
        "hiringOrganization": {"@type": "Organization", "name": job.get("company") or "Not named in the ad"},
        "directApply": False,
    }
    if job.get("deadline"):
        data["validThrough"] = f"{job['deadline'][:10]}T23:59:59+02:00"
    types = list(dict.fromkeys(SCHEMA_TYPE[t] for t in tags["employment_types"] if t in SCHEMA_TYPE))
    if "internship" in tags["levels"] or "thesis" in tags["levels"]:
        types.insert(0, "INTERN")
    if types:
        data["employmentType"] = types if len(types) > 1 else types[0]
    if job.get("municipality_code"):
        data["jobLocation"] = {"@type": "Place", "address": {
            "@type": "PostalAddress", "addressLocality": places.name(job["municipality_code"]),
            "addressRegion": places.name(job.get("region_code") or "", "fi"), "addressCountry": "FI"}}
    if job.get("work_mode") == "remote":
        data["jobLocationType"] = "TELECOMMUTE"
        data["applicantLocationRequirements"] = {"@type": "Country", "name": "Finland"}
    if job.get("salary_min") is not None and job.get("salary_period") in SCHEMA_PERIOD:
        value = {"@type": "QuantitativeValue", "unitText": SCHEMA_PERIOD[job["salary_period"]]}
        if job.get("salary_max") and job["salary_max"] != job["salary_min"]:
            value.update(minValue=job["salary_min"], maxValue=job["salary_max"])
        else:
            value["value"] = job["salary_min"]
        data["baseSalary"] = {"@type": "MonetaryAmount", "currency": "EUR", "value": value}
    # "</" can't appear inside a script element; JSON allows the escaped form
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def _description(job):
    """(text shown, is_excerpt). Feed ads are excerpted (the original is one click away); employer ads are theirs."""
    text = (job.get("ad_text") or "").strip()
    if job.get("source") in PUBLIC_EXTRA_SOURCES or len(text) <= EXCERPT_CHARS:
        return text, False
    cut = text[:EXCERPT_CHARS].rsplit(" ", 1)[0]
    return cut + " …", True


def job_page(job_id):
    """(status, html, robots) for /job/<id>-<slug>."""
    job = db.get_job(job_id)
    if not job or not is_public(job, include_closed=True):
        return not_found("job")
    closed = job.get("listing_status") == "expired"
    places = core_places.load()
    tags = db.tags_of(job)
    text, excerpt = _description(job)
    source = scraper.SOURCE_BY_NAME.get(job.get("source") or "") or {}
    attribution = source.get("attribution", "")
    rows = [("Employer", job.get("company") or ""), ("Where", _place(job) + (
                f", {places.name(job.get('region_code') or '', 'en')}" if job.get("region_code") else "")),
            ("Apply by", _date(job.get("deadline"))),
            ("Starts", "As soon as possible" if job.get("start_date") == "asap" else _date(job.get("start_date"))),
            ("Pay", _salary(job)), ("Collective agreement", job.get("tes") or ""),
            ("Finnish", LABEL["finnish"][job.get("lang_fi") or "unclear"]),
            ("Work permit", ", ".join(LABEL["permit"][p] for p in tags["permits"])),
            ("Study credits", f"{job['internship_credits']} op / ECTS" if job.get("internship_credits") else ""),
            ("For students", "Can be done alongside studies" if job.get("combinable_with_studies") else "")]
    details = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in rows if v)
    apply = (f'<a class="btn" href="{escape(job["url"])}" rel="noopener nofollow" target="_blank">Open the original ad</a>'
             if job.get("url") else "")
    crumbs = []
    for fid in (scraper.stored_fields(job) or [])[:1]:
        crumbs.append((scraper.TAXONOMY.name(fid), path_for({"field": [fid]})))
    if job.get("municipality_code"):
        crumbs.append((places.name(job["municipality_code"]), path_for({"municipality": job["municipality_code"]})))
    crumb_html = " › ".join(f'<a href="{escape(h)}">{escape(t)}</a>' for t, h in [("Jobs", "/jobs")] + crumbs)
    paragraphs = "".join(f"<p>{escape(p)}</p>" for p in text.split("\n") if p.strip())
    body = (f'<nav class="muted small" aria-label="Breadcrumb">{crumb_html}</nav>'
            + ('<p class="msg err" role="status">This ad has closed. <a href="/jobs">See open jobs</a>.</p>' if closed else "")
            + f'<h1{_lang(job)}>{escape(job["title"])}</h1>'
            f'<p class="job-tags">{"".join(f"<span class=tag>{escape(t)}</span>" for t in _tags(job))}</p>'
            f'<div class="public-job"><dl class="public-details">{details}</dl>'
            f'<div class="row">{apply}<a class="btn secondary" href="/#/jobs">Sign in to save it</a></div></div>'
            f'<section class="public-ad"><h2>About the job</h2><div{_lang(job)}>'
            f'{paragraphs or "<p class=muted>The ad text is on the original page.</p>"}</div>'
            + (f'<p class="muted small">This is the start of the ad. Read all of it, and apply, on the original page.</p>' if excerpt else "")
            + f'</section>{_ad_slot("job")}'
            f'<p class="muted small">From {escape("the employer" if job.get("source") == "Employer" else job.get("source") or "")}'
            + (f' {escape(attribution)}' if attribution else "") + "</p>")
    robots = NOINDEX if closed else indexable()
    head = ""
    if robots == INDEX:
        breadcrumb_items = [("Jobs", "/jobs")] + crumbs + [(job["title"], job_path(job))]
        head = (f'\n  <script type="application/ld+json">{_json_ld(job)}</script>'
                f'\n  <script type="application/ld+json">{_breadcrumb_json_ld(breadcrumb_items)}</script>')
    description = (f"{job['title']} at {job.get('company') or 'an employer'} in {_place(job) or 'Finland'}. "
                   f"{', '.join(_tags(job)[:3])}. Read the requirements and apply through the original listing.")
    return 200, layout(f"{job['title']} · {job.get('company') or 'Jobpult'}", description, body, job_path(job),
                       robots, head, og_type="article",
                       og_image_alt=f"Jobpult opportunity: {job['title']}"), robots


# ---------------------------------------------------------------- privacy notice

def _missing(text):
    return f'<mark class="privacy-missing">{escape(text)}</mark>'


def privacy_page():
    """(status, html, robots) for /privacy. Written from what this server actually does (its settings), so it
    stays true when email, AI or adverts are switched on. Who is responsible comes from private settings."""
    from core import llm
    ai_live = llm.settings_from_env().live
    email_on = mailer.backend() == "smtp"
    controller = escape(config.PRIVACY_CONTROLLER) if config.PRIVACY_CONTROLLER else _missing("[who runs Jobpult: name, Y-tunnus]")
    contact = (f'<a href="mailto:{escape(config.PRIVACY_CONTACT)}">{escape(config.PRIVACY_CONTACT)}</a>'
               if config.PRIVACY_CONTACT else _missing("[email address for privacy questions]"))
    hosting = escape(config.HOSTING) if config.HOSTING else _missing("[hosting provider and region]")
    mail_provider = escape(config.EMAIL_PROVIDER) if config.EMAIL_PROVIDER else "an email delivery service"
    rows = lambda items: "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in items)
    table = lambda head, items: (f'<div class="table-scroll"><table class="privacy-table"><thead><tr>'
                                 + "".join(f"<th scope=col>{h}</th>" for h in head) + f"</tr></thead><tbody>{rows(items)}</tbody></table></div>")
    members = [
        ("Name and email address", "Your account, and signing in with a one-time link (no password is stored)", "Until you delete the account"),
        ("Your fields, Finnish level and AI setting", "Showing the right jobs and ordering your shortlist", "Until you change or delete them"),
        ("CVs, comparisons of jobs with your CV, tracked applications, documents you prepare", "The tools you use", "Until you delete them or the account"),
        ("PDFs of your CVs, made on this server when you preview or download one (never sent anywhere else, no public link)",
         "So the same CV isn't built twice", "Until the CV changes, or you delete it or the account"),
        ("Saved searches", "Searching again, and emailing you new jobs if you turned that on", "Until you delete them or the account"),
        ("“Was this right?” answers about the Finnish tag (the level shown, your answer, the quoted sentence)",
         "Measuring how accurate the Finnish check is", "Until you delete the account"),
        ("Jobs you save (only you see them) and jobs you share (all members, without your name)", "Collecting and comparing opportunities", "Saved: with the account. Shared: they stay, without your name"),
        ("A session cookie (jobdesk_session)", "Keeping you signed in; strictly necessary", "14 days, or until you sign out"),
    ]
    leaves = []
    if email_on:
        leaves.append(("Sign-in links and job alerts", "Your email address and the message", mail_provider))
    if ai_live:
        leaves.append(("Checking what an ad says about Finnish", "The text of the job ad only", "Anthropic's Claude API (directly or through OpenRouter)"))
        leaves.append(("Drafting text and comparing a job with your CV, only if you turned on “AI with your CV”",
                        "The job ad and facts from your CV; never your name, email, phone, location or links",
                        "Anthropic's Claude API (directly or through OpenRouter)"))
    leaves_html = (table(("When", "What", "To whom"), leaves) if leaves
                   else "<p>Nothing: no email or AI service is used on this server at the moment.</p>")
    body = f"""<p class="eyebrow">Privacy</p><h1>How Jobpult handles your data</h1>
<p class="muted">Jobpult (formerly JobDesk)</p>
<p class="muted lede">This notice describes what this Jobpult server actually does, for visitors, members and employers.</p>
<h2>Who is responsible</h2>
<p>{controller}. Questions about your data: {contact}.</p>
<h2>Visitors to the job pages</h2>
<p>Browsing the public job pages sets <strong>no cookies</strong> and stores nothing about you. Fonts, styles and
scripts all come from this server, so no third party is contacted when you open a page. The server keeps no log of
visitors' network addresses; requests that fail are logged with the time and the page, to keep the service working.
To stop misuse, the sign-in and job-posting forms count requests per network address in memory for one hour.</p>
<p>There are <strong>no adverts</strong> and no analytics. If adverts are added later, they will be shown only after
you choose in a consent banner, and this notice will list the partners first.</p>
<h2>Members</h2>
{table(("What", "Why", "How long"), members)}
<p>Display preferences (such as list sorting or showing titles in English) are kept in your own browser only.
Legal basis: providing the service you signed up for (GDPR art. 6(1)(b)); using AI with your CV is based on your
consent (art. 6(1)(a)), which you withdraw by turning the switch off.</p>
<h2>Employers who post a job</h2>
<p>The ad you send is published only after an administrator approves it, and stays listed until its deadline (60 days
without one). Your contact name and email are <strong>never published</strong>, are seen only by administrators, are
used only to contact you about the ad, and are deleted 90 days after the ad has been approved or rejected.
Legal basis: your request to publish the ad, and our legitimate interest in checking ads (art. 6(1)(b) and (f)).</p>
<h2>Job ads from public feeds</h2>
<p>Ads from public job feeds (Valtiolle, Kuntarekry and others) are shown with their source and a link to the original.
Recruiters' names and phone numbers in them are never shown on the public pages.</p>
<h2>When data leaves the server</h2>
{leaves_html}
<h2>Where the data is</h2>
<p>{hosting}. A copy of the database is made every day and kept for 14 days.</p>
<h2>Your rights</h2>
<ul>
<li><strong>See and copy</strong> your data: Profile → Account → Download my data.</li>
<li><strong>Correct</strong> it: edit your CVs, applications and settings at any time.</li>
<li><strong>Delete</strong> it: Profile → Account → Delete my account removes everything above at once (ads you shared stay, without your name).</li>
<li>Employers and visitors: email {contact}.</li>
<li><strong>Complain</strong> to the Data Protection Ombudsman (<a href="https://tietosuoja.fi/en">tietosuoja.fi</a>).</li>
</ul>"""
    robots = indexable() if privacy_complete() else "noindex, nofollow"
    return 200, layout("Privacy · Jobpult",
                       "How Jobpult handles visitor, member and employer data, including retention, security and contact details.",
                       body, "/privacy", robots), robots


def employer_cv_page(token):
    """Unlisted, noindex employer page for one shared CV (or bilingual FI+EN pair).
    Shows only the member's name, target role, contact details, download buttons, and embedded PDF —
    never other CVs, jobs, or account details."""
    cv, twin = db.get_cv_by_share_token(token)
    if not cv:
        return not_found()
    en_cv = next((c for c in (cv, twin) if c and c.get("language") == "en"), cv)
    content = en_cv.get("content") or {}
    name = (content.get("full_name") or "").strip() or "CV"
    role = (content.get("target_role") or en_cv.get("title") or "").strip()
    contact_bits = []
    if (content.get("location") or "").strip():
        contact_bits.append(f'<span>{escape(content["location"].strip())}</span>')
    phone = (content.get("phone") or "").strip()
    if phone:
        contact_bits.append(f'<a href="tel:{escape(re.sub(r"[^+0-9]", "", phone))}">{escape(phone)}</a>')
    email = (content.get("email") or "").strip()
    if email:
        contact_bits.append(f'<a href="mailto:{escape(email)}">{escape(email)}</a>')
    contact_html = "".join(contact_bits)
    pdf_url = f"/r/{escape(token)}/cv.pdf"
    buttons = [f'<a class="btn" href="{pdf_url}?download=1">Download CV (PDF)</a>']
    if email:
        buttons.append(f'<a class="btn secondary" href="mailto:{escape(email)}">Email {escape(name.split()[0])}</a>')
    if twin and cv.get("language_order") in ("fi-first", "en-first"):
        langs = ("fi", "en") if cv.get("language_order") == "fi-first" else ("en", "fi")
        labels = {"fi": "Finnish PDF", "en": "English PDF"}
        for code in langs:
            buttons.append(f'<a class="btn secondary" href="{pdf_url}?lang={code}&amp;download=1">{labels[code]}</a>')
    title = f"{name} — {role} · CV" if role else f"{name} · CV"
    body = f"""<article class="cv-share-page">
  <header class="cv-share-head">
    <h1>{escape(name)}</h1>
    {f'<p class="cv-share-role">{escape(role)}</p>' if role else ''}
    {f'<p class="cv-share-contact">{contact_html}</p>' if contact_html else ''}
    <div class="cv-share-actions">{"".join(buttons)}</div>
  </header>
  <iframe class="cv-share-frame" src="{pdf_url}" title="{escape(title)}"></iframe>
  <p class="cv-share-mobile-note">On mobile, use <a href="{pdf_url}?download=1">Download CV (PDF)</a> to view every page.</p>
</article>"""
    robots = "noindex, nofollow"
    return 200, layout(title, f"CV for {name}", body, f"/r/{token}", robots), robots


# ---------------------------------------------------------------- crawlers

def sitemap_urls():
    """Landing pages with open ads (combinations need a few) and every open public job."""
    if indexable() != INDEX:
        return []
    jobs = public_jobs()
    base = _seo_origin()
    results, facets = search.run(jobs, {**search.parse_filters(""), "field": []}, finnish_free)
    today = date.today().isoformat()
    urls = []
    if results:
        urls.append(("/jobs", today))
    if privacy_complete():
        urls.append(("/privacy", today))
    urls.append(("/employers.html", today))
    if facets["summer"]:
        urls.append(("/jobs/summer", today))
    if facets["no_finnish"]:
        urls.append(("/jobs/no-finnish", today))
    for group, key, make in (("field", "field", lambda v: {"field": [v]}), ("level", "level", lambda v: {"level": [v]}),
                             ("municipality", "municipality", lambda v: {"municipality": v}),
                             ("region", "region", lambda v: {"region": v})):
        for value, n in facets[group].items():
            urls.append((path_for(make(value)), today))
    # field x town and summer x town when they hold a few ads
    pairs = {}
    for job in results:
        town = job.get("municipality_code")
        if not town:
            continue
        for fid in scraper.stored_fields(job) or []:
            pairs[("field", fid, town)] = pairs.get(("field", fid, town), 0) + 1
        if "summer" in db.tags_of(job)["employment_types"]:
            pairs[("summer", "", town)] = pairs.get(("summer", "", town), 0) + 1
    for (kind, fid, town), n in sorted(pairs.items()):
        if n >= 3:
            urls.append((path_for({"field": [fid], "municipality": town} if kind == "field"
                                  else {"type": ["summer"], "municipality": town}), today))
    urls += [(job_path(job), (job.get("last_seen") or today)[:10]) for job in results]
    return [(base + path, lastmod) for path, lastmod in dict.fromkeys(urls)]


def sitemap_xml():
    entries = "".join(f"<url><loc>{escape(loc)}</loc><lastmod>{lastmod}</lastmod></url>" for loc, lastmod in sitemap_urls())
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + entries + "</urlset>\n")


def is_social_preview_bot(user_agent):
    ua = (user_agent or "").lower()
    return any(bot.lower() in ua for bot in SOCIAL_PREVIEW_BOTS)


def render_static_seo_html(rel, raw_bytes, social_bot=False):
    """Apply live canonical origin, robots policy and optional Twitter creator to static HTML entry points."""
    body = raw_bytes.replace(CANONICAL_ORIGIN.encode("utf-8"), _seo_origin().encode("utf-8"))
    if social_bot:
        body = body.replace(b'<meta name="robots" content="noindex, nofollow">',
                            f'<meta name="robots" content="{INDEX}">'.encode("utf-8"))
    elif rel == "employers.html":
        body = body.replace(b'<meta name="robots" content="noindex, nofollow">',
                            f'<meta name="robots" content="{indexable()}">'.encode("utf-8"))
    creator = getattr(config, "TWITTER_CREATOR", "")
    if creator:
        tag = f'  <meta name="twitter:creator" content="{escape(creator)}">\n</head>'.encode("utf-8")
        body = body.replace(b"</head>", tag, 1)
    return body


SOCIAL_PREVIEW_BOTS = (
    "LinkedInBot",
    "Twitterbot",
    "facebookexternalhit",
    "Slackbot-LinkExpanding",
    "WhatsApp",
    "Discordbot",
)


def robots_txt():
    base = _seo_origin()
    # Social link unfurlers may read public pages and root OG tags while private/API routes stay blocked.
    social_block = (
        "".join(f"User-agent: {bot}\n" for bot in SOCIAL_PREVIEW_BOTS)
        + "Allow: /\nDisallow: /api/\nDisallow: /admin\nDisallow: /auth\nDisallow: /login\n\n"
    )
    if indexable() != INDEX:
        return f"{social_block}User-agent: *\nDisallow: /\n\nSitemap: {base}/sitemap.xml\n"
    return (f"{social_block}User-agent: *\nAllow: /$\nAllow: /jobs\nAllow: /job/\nAllow: /privacy\n"
            "Allow: /employers.html\nAllow: /static/\nAllow: /favicon.ico\nAllow: /apple-touch-icon.png\n"
            "Disallow: /api/\nDisallow: /admin\nDisallow: /auth\nDisallow: /login\nDisallow: /\n"
            f"\nSitemap: {base}/sitemap.xml\n")
