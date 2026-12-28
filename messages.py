"""Stable codes for the messages the server shows members, and the server's own words in English and Finnish.

Error responses carry {"error": English text, "code": "auth.link_invalid", "vars": {...}}: the pages show the
code's text from static/i18n/<language>.js (errors.<code>) and fall back to the English. identify() finds the code
for an English message, so the places that raise errors keep their plain English (one source of truth); a message
that isn't in the catalogue is sent with code "unknown" and shown in English. tests/test_i18n.py checks that every
code has a translation in both dictionaries.

Emails and calendar files are written on the server, in the member's saved language: text(lang, key, **vars).
"""

import re

# (code, English template). {name} marks a value that changes; the pages put it into the translation.
CATALOGUE = [
    # request shape
    ("body.object", "The request body must be a JSON object."),
    ("body.what", "Send what to change."),
    ("unknown", ""),
    # signing in and the account
    ("auth.email_needed", "Enter your email address."),
    ("auth.email_invalid", "Enter a valid email address (and a name of up to 100 characters)."),
    ("auth.link_rate", "Too many sign-in emails requested. Try again in an hour."),
    ("auth.email_failed", "The sign-in email couldn't be sent right now. Try again in a few minutes."),
    ("auth.link_invalid", "This link is invalid, expired or already used. Ask for a new one."),
    ("auth.no_authenticator", "This administrator account has no authenticator set up. Create the administrator again with scripts/create_admin.py."),
    ("auth.code_needed", "Enter the six-digit code from your authenticator app."),
    ("auth.code_expired", "This sign-in has expired. Ask for a new link."),
    ("auth.code_attempts", "Too many wrong codes. Ask for a new link."),
    ("auth.code_wrong", "That code didn't work. Check the time on your phone and enter the newest code."),
    ("auth.invite_invalid", "That invitation is invalid, expired or already used."),
    ("auth.invite_disabled", "Invitation code sign-in is disabled; use the sign-in link."),
    ("auth.name_needed", "Enter your name to create an account."),
    ("auth.account_exists", "An account with that email already exists."),
    ("account.closed", "This account is closed."),
    ("account.confirm_email", "Type your email address exactly to confirm."),
    ("account.system", "The system account owns the shared listings and can't be deleted."),
    ("account.last_admin", "This is the only administrator account. Create another administrator before deleting it."),
    ("account.finnish_level", "Choose your Finnish level."),
    ("prefs.language", "Choose English or Finnish."),
    ("prefs.theme", "Choose System, Light or Dark."),
    ("choice.on_off", "Choose on or off."),
    ("fields.one", "Choose at least one field."),
    ("fields.one_and_level", "Choose at least one field and your Finnish level."),
    ("onboarding.body", "Send onboarding progress to save."),
    ("onboarding.step", "Invalid onboarding step."),
    ("onboarding.goals", "Invalid job preferences."),
    ("onboarding.incomplete", "Choose your fields and Finnish level before finishing setup."),
    ("admin.required", "Administrator access is required."),
    ("admin.refresh", "Administrator access is required to refresh shared job listings."),
    ("admin.decision", "Choose approve or reject (and a note of up to 500 characters)."),
    ("admin.invitations", "Create 1–500 codes, valid for 1–120 days."),
    ("cvrepo.body", "Send the repository details."),
    ("cvrepo.token_text", "GitHub token must be text."),
    ("cvrepo.connect_first", "Connect a GitHub CV repository first."),
    ("cvrepo.sync_first", "Sync your CV repository first."),
    ("cvrepo.no_rec", "No CV recommendation for this job yet."),
    ("cvrepo.bad_repo", "Enter the repository as owner/name (for example david-adegbola/cv)."),
    ("cvrepo.bad_branch", "Enter a valid branch name (for example main)."),
    ("cvrepo.auth_failed", "GitHub authentication failed. Check your read-only token."),
    ("cvrepo.forbidden", "GitHub access was denied or rate-limited. Check repository permissions."),
    ("cvrepo.not_found", "Repository or branch not found on GitHub (private repos require a token)."),
    ("cvrepo.http_error", "GitHub returned HTTP {code}."),
    ("cvrepo.network", "Could not reach GitHub right now. Try again later."),
    # jobs and links
    ("job.not_found", "No such job."),
    ("job.not_in_fields", "This job is not in your fields."),
    ("job.no_link", "This job has no link to read."),
    ("job.details_text", "Job details must be text."),
    ("job.title_needed", "A job title of 1–200 characters is needed."),
    ("job.fields_long", "The link, company or location is too long."),
    ("job.share_fields", "Only {fields} opportunities can be shared here. You can still save it for yourself, or choose more fields under Profile."),
    ("link.public_url", "Use a public job link beginning with http:// or https://."),
    ("link.not_public", "That address isn't a public web page."),
    ("link.http_needed", "Reading an ad requires a public HTTP or HTTPS address."),
    ("link.read_failed", "Couldn't read the ad page."),
    ("link.rate", "You've read {limit} links in the last hour. Paste the details instead, or try again later."),
    ("public.no_jobs_type", "No jobs of this type are listed now."),
    ("feedback.invalid", "Invalid feedback."),
    ("feedback.vote", "Choose right or wrong (and, if wrong, what the ad really says)."),
    # saved searches
    ("search.missing", "Send the search to save."),
    ("search.name", "Give the search a name of up to 120 characters."),
    ("search.name_alerts", "The name must be 1–120 characters and alerts yes or no."),
    ("search.duplicate", "You've already saved this search."),
    ("search.limit", "You can save up to {limit} searches. Delete one first."),
    # saved companies
    ("company.not_found", "Saved company not found."),
    ("company.name", "Enter the company name (up to 160 characters)."),
    ("company.status", "Choose a valid company status."),
    ("company.url", "Company links must begin with http:// or https://."),
    ("company.date", "Enter a valid reminder date (YYYY-MM-DD)."),
    ("company.notes", "Company notes or fields are too long."),
    ("company.duplicate", "You have already saved a company with that name."),
    # tracker and applications
    ("application.not_found", "No such application."),
    ("application.status", "Choose an application status."),
    ("application.object", "Application updates must be an object."),
    ("tracker.settings_object", "Send the settings as an object."),
    ("tracker.sort", "sort is deadline, added or match."),
    ("tracker.density", "density is comfortable or compact."),
    ("tracker.hide_closed", "hide_closed must be true or false."),
    ("tracker.stages", "{key} must list stages."),
    # CVs
    ("cv.not_found", "CV not found."),
    ("cv.choose", "Choose one of your CVs."),
    ("cv.choose_own", "Choose one of your own CVs."),
    ("cv.choose_job", "Choose one of your CVs (and optionally a job)."),
    ("cv.add_first", "Add a CV under My CVs first."),
    ("cv.object", "CV details must be an object."),
    ("cv.title", "Give this CV a title (up to 100 characters)."),
    ("cv.language", "Choose Finnish or English."),
    ("cv.unknown_field", "CV content contains an unknown field."),
    ("cv.field_long", "{field} must be text of at most 20,000 characters."),
    ("cv.name", "Add your name to the CV."),
    ("cv.empty", "This CV is empty. Add your experience and skills first."),
    ("cv.no_content", "This CV has no content to draft from yet."),
    ("cv.import_missing", "Choose a PDF or DOCX file to upload."),
    ("cv.import_type", "Only PDF and DOCX files are supported."),
    ("cv.import_size", "File is too large. Upload a PDF or DOCX up to 5 MB."),
    ("cv.import_corrupt", "Could not read this file. Upload a valid PDF or DOCX document."),
    ("cv.import_no_text", "No readable text was found in this file. Scanned image PDFs aren't supported — try a text-based PDF or DOCX."),
    ("cv.pair_order", "Choose single, fi-first or en-first."),
    ("cv.pair_same", "Choose a different CV in the other language."),
    ("cv.pair_other_lang", "Choose a CV in the other language to pair with this one."),
    ("cv.facts_invalid", "Master facts must be text (and at most 50 not-held items)."),
    ("cv.photo_missing", "Upload a JPEG or PNG photo (up to 2 MB)."),
    ("cv.photo_size", "Photo is too large. Upload a JPEG or PNG up to 2 MB."),
    ("cv.photo_corrupt", "Could not read this photo. Upload a valid JPEG or PNG image."),
    ("cv.photo_type", "Only JPEG and PNG photos are supported."),
    ("pdf.fields_text", "Every CV field must be text."),
    ("pdf.section_long", "One section is longer than {limit} characters; shorten it."),
    ("pdf.section_rows", "One section has more than {limit} lines; shorten it."),
    ("pdf.cv_long", "The CV is longer than {limit} characters; shorten it."),
    ("pdf.cv_language", "Choose Finnish or English before building this CV."),
    ("pdf.cv_name", "Add your name before building this CV."),
    ("pdf.letter_language", "Choose Finnish or English for this letter."),
    ("pdf.letter_text", "Every letter field must be text."),
    ("pdf.letter_long", "The letter is longer than {limit} characters; shorten it."),
    ("pdf.letter_name", "Add your name before building this letter."),
    ("pdf.no_latex", "Formatted PDF building is not available on this server. Install the Jobpult LaTeX packages and try again."),
    ("pdf.unavailable", "PDF building isn't available on this server. Download the text version instead."),
    ("pdf.start", "The LaTeX compiler could not be started."),
    ("pdf.slow", "Building the CV took too long. Shorten it and try again."),
    ("pdf.failed", "The CV could not be built. Check for very long words or unusual characters."),
    ("pdf.empty", "LaTeX finished without a PDF."),
    ("pdf.combine_start", "The PDF combiner could not be started."),
    ("pdf.combine_slow", "Combining the PDFs took too long."),
    ("pdf.combine_failed", "The combined PDF could not be built."),
    # documents, drafting and AI
    ("doc.not_found", "Document not found."),
    ("prepare.edited", "You've edited these documents. Writing them again replaces your edits: confirm to go on."),
    ("prepare.no_text", "This job has too little text to write for. Add the ad's description on the Jobs page."),
    ("prepare.no_text_short", "This job has too little text to write for. Add the ad's description first."),
    ("prepare.languages", "Choose English, Finnish or both."),
    ("prepare.details_long", "Practical details must be text of up to {limit} characters."),
    ("prepare.name", "Add your name to the CV first: the letter is signed with it."),
    ("prepare.recipient_text", "The recipient details must be text."),
    ("prepare.recipient_long", "A recipient detail is too long."),
    ("prepare.recipient_email", "Write the recipient's email address as name@example.fi (several: separate with commas)."),
    ("prepare.part_long", "Each part must be text of up to {limit} characters."),
    ("prepare.paragraphs", "Give the letter as up to 10 paragraphs."),
    ("language.en_fi", "Choose English (en) or Finnish (fi)."),
    ("draft.input", "The question and ad must be text and the word limit a whole number."),
    ("draft.question", "Give the application question (up to {limit} characters)."),
    ("draft.ad_long", "The ad is longer than {limit} characters."),
    ("draft.ad_long_paste", "The ad is longer than {limit} characters; paste only the ad itself."),
    ("draft.word_limit", "The word limit must be a whole number from 10 to {limit}."),
    ("draft.ai_off", "AI drafting sends facts from your CV to an AI service, so it is off until you turn it on under Account → AI with your CV."),
    ("draft.ai_failed", "The AI service couldn't draft an answer: {error}"),
    ("fit.no_text", "This job has too little text to evaluate. Add the ad's description first."),
    ("fit.needs_cv", "Add a CV under My CVs, and this job can be compared with it."),
    ("fit.needs_text", "This job has too little text to compare with your CV. Use “read full ad”, or add the description."),
    ("ai.daily", "You've used today's {limit} AI checks. Try again tomorrow."),
    ("shortlist.daily", "You've checked {limit} ads with the AI today, the pilot's daily limit. Try again tomorrow."),
    ("shortlist.text", "Ads, CSV and links must be text."),
    ("shortlist.links_cut", "Only the first {limit} links were read."),
    ("shortlist.ads_cut", "Only the first {limit} ads were checked."),
    ("shortlist.empty", "Paste at least one ad."),
    ("skills.limit", "Give up to 30 skills, each up to 100 characters."),
    ("llm.off", "The LLM is off (JOBDESK_LLM_MODE is not live, or ANTHROPIC_API_KEY is missing). The Jobs page shows the keyword rule meanwhile."),
    # the employer form
    ("employer.rate", "Too many ads sent in the last hour. Try again later."),
    ("employer.decided", "This ad has already been decided."),
    ("employer.description_long", "The public job description must be 20,000 characters or fewer."),
    ("employer.form", "Fill in the form."),
    ("employer.email", "Enter a valid email address."),
    ("employer.fields", "Choose at least one career field."),
    ("employer.description", "Describe the job in at least 80 characters."),
    ("employer.apply", "Give a web address (https://…) or an email address for applications."),
    ("employer.deadline", "Give the deadline as a date."),
    ("employer.deadline_far", "The deadline must be within the next 12 months."),
    ("employer.start", "Give the start date as a date, or choose 'as soon as possible'."),
    ("employer.period", "Say whether the pay is per hour, month or year."),
    ("employer.pay_order", "The highest pay can't be lower than the lowest."),
    ("employer.consent", "Confirm that you may publish this ad and that it follows the law on equal treatment."),
    ("employer.thanks", "Thank you. We'll review the ad and email you when it is published."),
    ("form.text", "{name} must be text."),
    ("form.enter", "Enter {name}."),
    ("form.too_long", "{name} can be at most {limit} characters."),
    ("form.choose", "Choose {name} from the list."),
    ("form.choose_most", "Choose at most {most} {name}."),
    ("form.number", "{name} must be a number from {low} to {high}."),
    ("form.yes_no", "{name} must be yes or no."),
    # sign-in confirmations (sent as "message" with a code, not as errors)
    ("auth.sent", "If that address can receive email, a sign-in link is on its way. It works once, for 15 minutes."),
    ("auth.sent_new", "If that address can receive email, a sign-in link is on its way. It works once, for 15 minutes. New here? Choose “Create an account” and add your name."),
    ("auth.sent_invite", "If that address can receive email, a sign-in link is on its way. It works once, for 15 minutes. New here? Choose “Create an account” and add your name and invitation code."),
]
TEMPLATES = dict(CATALOGUE)


def _pattern(template):
    parts = re.split(r"\{(\w+)\}", template)
    regex = "".join(re.escape(part) if i % 2 == 0 else f"(?P<{part}>.+?)" for i, part in enumerate(parts))
    return re.compile(f"^{regex}$", re.S)


def _ends(template):
    """The fixed text before the first {value} and after the last one: a cheap test before the full pattern."""
    parts = re.split(r"\{\w+\}", template)
    return parts[0], parts[-1]


_EXACT = {template: code for code, template in CATALOGUE if template and "{" not in template}
_PATTERNS = [(code, _ends(template), _pattern(template)) for code, template in CATALOGUE if "{" in template]


def _value(text):
    """Numbers come back as numbers, so each language formats them its own way ("20,000" / "20 000")."""
    plain = text.replace(",", "")
    return int(plain) if plain.isdigit() else text


def identify(message):
    """(code, vars) for an English message; ("unknown", {}) when it isn't in the catalogue."""
    message = (message or "").strip()
    if message in _EXACT:
        return _EXACT[message], {}
    for code, (start, end), pattern in _PATTERNS:
        if not (message.startswith(start) and message.endswith(end)):
            continue
        m = pattern.match(message)
        if m:
            return code, {k: _value(v) for k, v in m.groupdict().items()}
    return "unknown", {}


# ---------------------------------------------------------------- the server's own words (emails, calendar)

TEXT = {
    "en": {
        "signin.subject": "Your Jobpult sign-in link",
        "signin.subject_new": "Create your Jobpult account",
        "signin.body": "Hi,\n\nOpen this link to {action}:\n\n{url}\n\nThe link works once and expires in 15 minutes. "
                       "If you didn't ask for it, you can ignore this email: nothing happens until the link is opened.\n\nJobpult",
        "signin.action": "sign in to Jobpult",
        "signin.action_new": "create your Jobpult account",
        "alert.subject_one": "1 new job for your saved searches",
        "alert.subject_other": "{count} new jobs for your saved searches",
        "alert.intro": "New jobs for your saved searches on Jobpult:",
        "alert.greeting": "Hello {name},",
        "alert.greeting_plain": "Hello,",
        "alert.search": "{name}: {count} new",
        "alert.closes": "closes {date}",
        "alert.more": "… and {count} more",
        "alert.all": "All of them: {url}",
        "alert.footer": "You get this email because \"Email me new jobs\" is on for these searches. Turn it off, or delete "
                        "a search, under Discover → Saved searches: {url}",
        "ics.deadline": "Deadline: {name}",
        "ics.interview": "Interview: {name}",
        "ics.company": "Check careers page: {name}",
        "ics.status": "Status: {status}. CV: {cv}",
        "ics.contact": "Contact: {contact}",
        "status.Saved": "Saved", "status.Shortlisted": "Shortlisted", "status.Applied": "Applied",
        "status.Interview": "Interview", "status.Offer": "Offer", "status.Rejected": "Not this time",
        "status.Not a fit": "Not a fit",
    },
    "fi": {
        "signin.subject": "Jobpultin kirjautumislinkki",
        "signin.subject_new": "Luo Jobpult-tili",
        "signin.body": "Hei,\n\nAvaa tämä linkki, niin voit {action}:\n\n{url}\n\nLinkki toimii kerran ja vanhenee 15 minuutissa. "
                       "Jos et pyytänyt sitä, voit jättää viestin huomiotta: mitään ei tapahdu, ellei linkkiä avata.\n\nJobpult",
        "signin.action": "kirjautua Jobpultiin",
        "signin.action_new": "luoda Jobpult-tilin",
        "alert.subject_one": "1 uusi työpaikka tallennettuihin hakuihisi",
        "alert.subject_other": "{count} uutta työpaikkaa tallennettuihin hakuihisi",
        "alert.intro": "Uusia työpaikkoja tallennettuihin hakuihisi Jobpultissa:",
        "alert.greeting": "Hei {name},",
        "alert.greeting_plain": "Hei,",
        "alert.search": "{name}: {count} uutta",
        "alert.closes": "haku päättyy {date}",
        "alert.more": "… ja {count} muuta",
        "alert.all": "Kaikki: {url}",
        "alert.footer": "Saat tämän viestin, koska ”Lähetä uudet työpaikat sähköpostiin” on päällä näissä hauissa. "
                        "Voit poistaa sen tai haun kohdassa Työpaikat → Tallennetut haut: {url}",
        "ics.deadline": "Haku päättyy: {name}",
        "ics.interview": "Haastattelu: {name}",
        "ics.company": "Tarkista urasivu: {name}",
        "ics.status": "Tila: {status}. CV: {cv}",
        "ics.contact": "Yhteyshenkilö: {contact}",
        "status.Saved": "Tallennettu", "status.Shortlisted": "Valittu", "status.Applied": "Haettu",
        "status.Interview": "Haastattelu", "status.Offer": "Tarjous", "status.Rejected": "Ei tällä kertaa",
        "status.Not a fit": "Ei sovi",
    },
}


def text(lang, key, **values):
    words = TEXT.get(lang if lang in TEXT else "en")
    template = words.get(key, TEXT["en"].get(key, key))
    return template.format(**values) if values else template


def language_of(user=None, requested=None):
    """The language for a member's email or file: their saved choice, else what the page asked for, else English."""
    import db
    saved = db.display_preferences(user["id"])["language"] if user and user.get("id") else None
    for lang in (saved, requested):
        if lang in TEXT:
            return lang
    return "en"
