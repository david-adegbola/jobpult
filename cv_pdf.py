"""Members' CVs as PDFs, in the default Jobpult layout (cv-templates/default/jobdesk-cv.sty).

render_tex(cv)            the LaTeX for a CV: every value the member wrote is escaped, so no input can run LaTeX
build(cv, user_id)        the PDF bytes, from the cache when the CV hasn't changed, otherwise compiled
remove_cached(user_id, cv_id=None)   delete stored PDFs (one CV's, or all of a member's)
download_name(cv)         "Firstname_Lastname_CV.pdf"

Compiling (compile_pdf) is locked down: pdflatex with shell escape off, kpathsea set to read and write only
inside its own temporary folder (openin_any=p, openout_any=p), limits on memory, CPU time, file size and open
files, a wall-clock timeout that kills the whole process group, and one compile at a time (the server is small).
The temporary folder is removed afterwards. Sections the member left empty are left out, headings come in
English or Finnish, and the PDF keeps real, copyable text (Unicode maps for every glyph).
"""

import hashlib
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path

import config
from cv_latex import _experience_blocks, _paragraphs, _rows, download_name as clean_download_name  # the CV text format Jobpult already uses

TEMPLATE_DIR = Path(__file__).resolve().parent / "cv-templates" / "default"
STYLE_FILE = TEMPLATE_DIR / "jobdesk-cv.sty"
MAX_FIELD = 15_000          # characters in one section
MAX_TOTAL = 60_000          # characters in the whole CV
MAX_ROWS = 300              # lines in one section
COMPILE_SECONDS = 30
MEMORY_BYTES = 768 * 1024 * 1024
CPU_SECONDS = 25
OUTPUT_BYTES = 20 * 1024 * 1024
_compile_lock = threading.Semaphore(1)

HEADINGS = {
    "en": {"summary": "Summary", "education": "Education", "skills": "Skills", "languages": "Languages",
           "experience": "Work experience", "projects": "Projects", "certifications": "Certifications and cards",
           "hobbies": "Interests", "references": "References", "location": "Location", "phone": "Phone",
           "email": "Email", "links": "Links"},
    "fi": {"summary": "Profiili", "education": "Koulutus", "skills": "Taidot", "languages": "Kielitaito",
           "experience": "Työkokemus", "projects": "Projektit", "certifications": "Pätevyydet ja kortit",
           "hobbies": "Harrastukset", "references": "Suosittelijat", "location": "Paikkakunta", "phone": "Puhelin",
           "email": "Sähköposti", "links": "Linkit"},
}
SECTION_ORDER = ("summary", "education", "skills", "languages", "experience", "projects", "certifications", "hobbies", "references")
TEXT_FIELDS = ("full_name", "target_role", "location", "phone", "email", "links") + SECTION_ORDER


class PdfBuildError(Exception):
    """The CV could not be compiled."""


# ---------------------------------------------------------------- escaping

_SPECIAL = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&", "#": r"\#", "^": r"\textasciicircum{}",
    "_": r"\_", "%": r"\%", "~": r"\textasciitilde{}", '"': r"\textquotedbl{}", "|": r"\textbar{}",
    "<": r"\textless{}", ">": r"\textgreater{}", "[": "{[}", "]": "{]}",
}


def _printable(character):
    """Characters the CV font can print: Latin (with ä, ö, å and the rest of Latin-1 and Latin Extended-A),
    dashes, quotes, the euro sign and the bullet. Anything else would stop LaTeX, so it becomes "?"."""
    code = ord(character)
    return (0x20 <= code <= 0x7E or 0xA0 <= code <= 0x17F or 0x2010 <= code <= 0x2026 or code in (0x20AC, 0x2022)
            or character in "\n\t")


def tex(value):
    """Plain text from a member, made safe to put into LaTeX: every special character is written out, so
    nothing a member types can be a command (\\input, \\write18, catcode changes ...)."""
    text = unicodedata.normalize("NFC", str(value or ""))
    out = []
    for character in text:
        if character in "\t":
            out.append(" ")
        elif not _printable(character):
            out.append("?")
        else:
            out.append(_SPECIAL.get(character, character))
    return "".join(out)


def _url(value):
    """A web address for \\href, or None when it isn't a plain http(s) address."""
    value = (value or "").strip()
    if not re.fullmatch(r"https?://[A-Za-z0-9._~:/?@!$&'()*+,;=%-]+", value):
        return None
    return re.sub(r"([%#\\])", lambda m: "%" + format(ord(m.group(1)), "02X"), value)


EMAIL = re.compile(r"[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
DATED = re.compile(r"^(?P<label>[^:]*\d[^:]*):\s+(?P<text>.+)$")          # "2024–2026: BSc ..." (label has a digit)
LABELLED = re.compile(r"^(?P<label>[^:]{1,40}):\s+(?P<text>.+)$")          # "Programming: Python, SQL"


# ---------------------------------------------------------------- sections

def _check_size(content):
    total = 0
    for field in TEXT_FIELDS:
        value = content.get(field, "")
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError("Every CV field must be text.")
        if len(value) > MAX_FIELD:
            raise ValueError(f"One section is longer than {MAX_FIELD:,} characters; shorten it.")
        if len(value.splitlines()) > MAX_ROWS:
            raise ValueError(f"One section has more than {MAX_ROWS} lines; shorten it.")
        total += len(value)
    if total > MAX_TOTAL:
        raise ValueError(f"The CV is longer than {MAX_TOTAL:,} characters; shorten it.")


def _rows_block(lines, labelled):
    rows = []
    for line in lines:
        m = (DATED if labelled == "dated" else LABELLED).match(line)
        if m:
            rows.append(rf"\cvrow{{{tex(m['label'].strip())}}}{{{tex(m['text'].strip())}}}")
        else:
            rows.append(rf"\cvrow{{}}{{{tex(line)}}}")
    return [r"\begin{cvrows}", *rows, r"\end{cvrows}"] if rows else []


def _languages(value):
    """'English (fluent); Finnish (B1)' or one per line, 'Finnish: B1' -> rows of language and level."""
    items = [part.strip() for line in _rows(value) for part in line.split(";") if part.strip()]
    rows = []
    for item in items:
        m = re.match(r"^(?P<lang>[^(:]+?)\s*(?:\((?P<a>[^)]*)\)|:\s*(?P<b>.+))$", item)
        if m:
            rows.append(rf"\cvrow{{{tex(m['lang'])}}}{{{tex((m['a'] or m['b'] or '').strip())}}}")
        else:
            rows.append(rf"\cvrow{{}}{{{tex(item)}}}")
    return [r"\begin{cvrows}", *rows, r"\end{cvrows}"] if rows else []


NOW_WORDS = {"present", "now", "today", "nyt", "nykyään", "nykyhetki", "jatkuu", "ongoing"}


def _is_date(part):
    part = part.strip().casefold()
    return bool(re.search(r"\d", part)) or part in NOW_WORDS


def _entry_heading(heading):
    """'May 2025 — present — Analyst — Esimerkki Oy', 'May 2025--Aug 2025 — Analyst — Esimerkki Oy',
    '2024: Volunteer — Food Bank' or 'Analyst | Esimerkki' -> (dates, role, employer)."""
    date = ""
    m = re.match(r"^(?P<date>[^:—–|]*\d[^:—–|]*):\s+(?P<rest>.+)$", heading)
    if m:
        date, heading = m["date"].strip(), m["rest"].strip()
    parts = [p.strip() for p in re.split(r" — | – | \| ", heading) if p.strip()]
    dates = []
    while parts and len(dates) < 2 and len(parts) > 1 and _is_date(parts[0]):
        dates.append(parts.pop(0))
    if dates:
        date = " – ".join(dates)
    role = parts[0] if parts else heading
    employer = " — ".join(parts[1:])
    return date, role, employer


def _entries(value):
    """Experience and projects: 'dates — role — employer' then lines of detail, and 'Tags: a, b'."""
    blocks = _experience_blocks(value)
    out = [r"\begin{cvrows}"]
    for idx, lines in enumerate(blocks):
        date, role, employer = _entry_heading(lines[0])
        title = rf"\cvjob{{{tex(role)}}}{{{tex(employer)}}}"
        details, tags = [], []
        for line in lines[1:]:
            label, colon, rest = line.partition(":")
            if colon and label.strip().casefold() in ("tags", "tagit"):
                tags += [t.strip() for t in rest.split(",") if t.strip()]
            else:
                details.append(tex(line))
        body = title + (r"\par\nobreak " + r"\par ".join(details) if details else "")
        if tags:
            body += r"\cvtags{" + "".join(rf"\cvtag{{{tex(t)}}}" for t in tags) + "}"
        gap = r"\cventrygap" if idx < len(blocks) - 1 else ""
        out.append(rf"\cvrow{{{tex(date)}}}{{{body}}}{gap}")
    out.append(r"\end{cvrows}")
    return out if len(out) > 2 else []


def _paragraph_block(value):
    paragraphs = _paragraphs(value)
    return [r"\par\medskip ".join(tex(p) for p in paragraphs) + r"\par"] if paragraphs else []


def _references(value):
    lines = _rows(value)
    if any(LABELLED.match(line) for line in lines):
        return _rows_block(lines, "labelled")
    return _paragraph_block(value)


def render_tex(cv, photo_filename=None):
    content = cv.get("content") or {}
    language = cv.get("language")
    if language not in HEADINGS:
        raise ValueError("Choose Finnish or English before building this CV.")
    _check_size(content)
    name = (content.get("full_name") or "").strip()
    if not name:
        raise ValueError("Add your name before building this CV.")
    words = HEADINGS[language]
    role = (content.get("target_role") or "").strip()
    lines = [r"\documentclass[11pt,a4paper]{article}",
             rf"\usepackage[{language}]{{jobdesk-cv}}",
             rf"\hypersetup{{pdftitle={{{tex(name)} CV}},pdfauthor={{{tex(name)}}}}}"]
    if photo_filename and re.fullmatch(r"photo\.(?:jpg|png)", photo_filename):
        lines.append(rf"\cvphoto{{{photo_filename}}}")
    lines += [r"\begin{document}", rf"\cvname{{{tex(name)}}}{{{tex(role)}}}"]

    contact = []
    for field in ("location", "phone"):
        value = (content.get(field) or "").strip()
        if value:
            contact.append(rf"\cvrow{{{words[field]}}}{{{tex(value)}}}")
    email = (content.get("email") or "").strip()
    if email:
        shown = tex(email)
        contact.append(rf"\cvrow{{{words['email']}}}{{" + (rf"\href{{mailto:{email}}}{{{shown}}}" if EMAIL.fullmatch(email) else shown) + "}")
    links = []
    for link in _rows(content.get("links") or ""):
        label, sep, address = link.partition(": ")
        url = _url(address if sep else link)
        text = tex(label.strip() if sep else link)
        links.append(rf"\href{{{url}}}{{{text}}}" if url else tex(link))
    if links:                                       # all links on one row
        contact.append(rf"\cvrow{{{words['links']}}}{{" + r" \,---\, ".join(links) + "}")
    if contact:
        lines += [r"\begin{cvrows}", *contact, r"\end{cvrows}"]

    builders = {
        "summary": lambda v: _paragraph_block(v),
        "education": lambda v: _rows_block(_rows(v), "dated"),
        "skills": lambda v: _rows_block(_rows(v), "labelled"),
        "languages": _languages,
        "experience": _entries,
        "projects": _entries,
        "certifications": lambda v: _rows_block([p.strip() for line in _rows(v) for p in line.split(";") if p.strip()], "dated"),
        "hobbies": lambda v: _paragraph_block(v),
        "references": _references,
    }
    for section in SECTION_ORDER:
        value = content.get(section) or ""
        body = builders[section](value) if value.strip() else []
        if body:                                   # an empty section gets no heading
            lines += [rf"\cvsection{{{words[section]}}}", *body]
    lines.append(r"\end{document}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- cover letters

LETTER_FIELDS = ("name", "job_title", "location", "phone", "email", "date", "recipient", "subject", "greeting", "closing")


def render_letter_tex(letter):
    """A cover letter in the same layout: header, date, recipient, subject, greeting, paragraphs, closing and
    signature. Same escaping and limits as CVs."""
    language = letter.get("language")
    if language not in HEADINGS:
        raise ValueError("Choose Finnish or English for this letter.")
    for field in LETTER_FIELDS:
        value = letter.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError("Every letter field must be text.")
    paragraphs = [p.strip() for p in letter.get("paragraphs") or [] if isinstance(p, str) and p.strip()]
    if sum(len(p) for p in paragraphs) + sum(len(letter.get(f) or "") for f in LETTER_FIELDS) > MAX_TOTAL:
        raise ValueError(f"The letter is longer than {MAX_TOTAL:,} characters; shorten it.")
    name = (letter.get("name") or "").strip()
    if not name:
        raise ValueError("Add your name before building this letter.")
    email = (letter.get("email") or "").strip()
    shown_email = (rf"\href{{mailto:{email}}}{{{tex(email)}}}" if EMAIL.fullmatch(email) else tex(email)) if email else ""
    contacts = r" \,·\, ".join(x for x in (tex((letter.get("location") or "").strip()), tex((letter.get("phone") or "").strip()),
                                           shown_email) if x)
    recipient = r"\\".join(tex(line) for line in _rows(letter.get("recipient") or ""))
    lines = [r"\documentclass[11pt,a4paper]{article}", rf"\usepackage[{language}]{{jobdesk-cv}}",
             rf"\hypersetup{{pdftitle={{{tex(letter.get('subject') or name)}}},pdfauthor={{{tex(name)}}}}}",
             r"\begin{document}",
             rf"\cvletterhead{{{tex(name)}}}{{{tex((letter.get('job_title') or '').strip())}}}{{{contacts}}}"]
    if (letter.get("date") or "").strip():
        lines.append(tex(letter["date"].strip()) + r"\par\medskip")
    if recipient:
        lines.append(recipient + r"\par\medskip")
    if (letter.get("subject") or "").strip():
        lines.append(rf"\textbf{{{tex(letter['subject'].strip())}}}\par\medskip")
    if (letter.get("greeting") or "").strip():
        lines.append(tex(letter["greeting"].strip()) + r"\par\vspace{0.5em}")
    lines.append(r"\cvletterpara ".join(tex(p) for p in paragraphs) + r"\par\vspace{1em}")
    if (letter.get("closing") or "").strip():
        lines.append(tex(letter["closing"].strip()) + r"\par\vspace{2.2em}")
    lines.append(tex(name) + r"\par")
    lines.append(r"\end{document}")
    return "\n".join(lines) + "\n"


def build_letter(letter, pdflatex=None):
    return compile_pdf(render_letter_tex(letter), pdflatex)


# ---------------------------------------------------------------- profile photos (EXIF-stripped, off by default)

MAX_PHOTO_BYTES = 2 * 1024 * 1024
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_STRIP_CHUNKS = {b"eXIf", b"tEXt", b"iTXt", b"zTXt", b"tIME", b"pHYs"}


def strip_image_metadata(raw):
    """Validate a JPEG or PNG image and strip EXIF/GPS/text metadata using stdlib only.
    Returns (cleaned_bytes, extension) where extension is 'jpg' or 'png'."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("Upload a JPEG or PNG photo (up to 2 MB).")
    if len(raw) > MAX_PHOTO_BYTES:
        raise ValueError("Photo is too large. Upload a JPEG or PNG up to 2 MB.")
    data = bytes(raw)
    if data.startswith(b"\xff\xd8"):
        # Strip APP1..APP15 (EXIF, XMP, IPTC, ICC) and COM segments; keep APP0 (JFIF) and image data
        out = bytearray(b"\xff\xd8")
        i = 2
        n = len(data)
        while i < n:
            if data[i] != 0xFF:
                raise ValueError("Could not read this photo. Upload a valid JPEG or PNG image.")
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker == 0xD9:  # EOI
                out.extend(b"\xff\xd9")
                break
            if marker == 0xDA:  # SOS: rest of stream is entropy-coded scan until EOI
                out.extend(b"\xff\xda")
                out.extend(data[i:])
                break
            if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # standalone markers
                out.extend(bytes([0xFF, marker]))
                continue
            if i + 2 > n:
                raise ValueError("Could not read this photo. Upload a valid JPEG or PNG image.")
            seg_len = struct.unpack(">H", data[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                raise ValueError("Could not read this photo. Upload a valid JPEG or PNG image.")
            if not (0xE1 <= marker <= 0xEF or marker == 0xFE):
                out.extend(bytes([0xFF, marker]))
                out.extend(data[i:i + seg_len])
            i += seg_len
        return bytes(out), "jpg"
    if data.startswith(_PNG_SIG):
        out = bytearray(_PNG_SIG)
        i = len(_PNG_SIG)
        n = len(data)
        saw_ihdr = saw_iend = False
        while i + 12 <= n:
            length = struct.unpack(">I", data[i:i + 4])[0]
            ctype = data[i + 4:i + 8]
            end = i + 12 + length
            if end > n:
                raise ValueError("Could not read this photo. Upload a valid JPEG or PNG image.")
            if ctype == b"IHDR":
                saw_ihdr = True
            if ctype not in _PNG_STRIP_CHUNKS:
                out.extend(data[i:end])
            i = end
            if ctype == b"IEND":
                saw_iend = True
                break
        if not (saw_ihdr and saw_iend):
            raise ValueError("Could not read this photo. Upload a valid JPEG or PNG image.")
        return bytes(out), "png"
    raise ValueError("Only JPEG and PNG photos are supported.")


def _photo_dir():
    import db
    return Path(db.DATA_DIR) / "cv-photos"


def photo_path(user_id):
    folder = _photo_dir()
    for ext in ("jpg", "png"):
        candidate = folder / f"{int(user_id)}.{ext}"
        if candidate.is_file():
            return candidate
    return None


def has_photo(user_id):
    return photo_path(user_id) is not None


def save_photo(user_id, raw):
    cleaned, ext = strip_image_metadata(raw)
    folder = _photo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    remove_photo(user_id)
    target = folder / f"{int(user_id)}.{ext}"
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(cleaned)
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    remove_cached(user_id)
    return target


def remove_photo(user_id):
    folder = _photo_dir()
    removed = False
    for ext in ("jpg", "png"):
        p = folder / f"{int(user_id)}.{ext}"
        if p.exists():
            p.unlink(missing_ok=True)
            removed = True
    if removed:
        remove_cached(user_id)
    return removed


# ---------------------------------------------------------------- compiling

_PAGE_RE = re.compile(r"Output written on cv\.pdf \((\d+) page")
_OVERFULL_RE = re.compile(r"Overfull \\[hv]box[^\n]*")


def _parse_latex_log(log_text):
    pages_match = _PAGE_RE.search(log_text or "")
    pages = int(pages_match.group(1)) if pages_match else 1
    overfull = _OVERFULL_RE.findall(log_text or "")
    warnings = []
    if pages > 1:
        warnings.append(f"This CV is {pages} pages long (target is 1 page).")
    if overfull:
        warnings.append(f"{len(overfull)} line(s) overflow the margin (Overfull box).")
    return {"pages": pages, "overfull_boxes": len(overfull), "warnings": warnings}


def _limits():
    """Runs in the child before pdflatex starts: its own process group, and hard resource limits."""
    import resource
    os.setsid()
    for limit, value in ((resource.RLIMIT_AS, MEMORY_BYTES), (resource.RLIMIT_CPU, CPU_SECONDS),
                         (resource.RLIMIT_FSIZE, OUTPUT_BYTES), (resource.RLIMIT_NOFILE, 256),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            pass


def compile_pdf_with_info(tex_source, pdflatex=None, photo_file=None):
    executable = pdflatex or shutil.which("pdflatex")
    if not executable:
        raise FileNotFoundError("pdflatex is not installed.")
    with _compile_lock, tempfile.TemporaryDirectory(prefix="jobpult-cv-") as directory:
        workdir = Path(directory)
        (workdir / "cv.tex").write_text(tex_source, encoding="utf-8")
        shutil.copyfile(STYLE_FILE, workdir / "jobdesk-cv.sty")
        if photo_file and Path(photo_file).is_file():
            ext = Path(photo_file).suffix.lower().lstrip(".")
            if ext in ("jpg", "png"):
                shutil.copyfile(photo_file, workdir / f"photo.{ext}")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(workdir), "TEXMFOUTPUT": str(workdir),
               "TEXMFVAR": str(workdir / "texmf-var"), "openin_any": "p", "openout_any": "p", "shell_escape": "f",
               "LANG": "C.UTF-8"}
        last_output = ""
        for _ in range(2):          # twice: the page count in the footer comes from the first run
            try:
                process = subprocess.Popen(
                    [executable, "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "cv.tex"],
                    cwd=workdir, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    preexec_fn=_limits)
            except OSError as error:
                raise PdfBuildError("The LaTeX compiler could not be started.") from error
            try:
                out_bytes, _ = process.communicate(timeout=COMPILE_SECONDS)
            except subprocess.TimeoutExpired as error:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise PdfBuildError("Building the CV took too long. Shorten it and try again.") from error
            last_output = (out_bytes or b"").decode("utf-8", errors="replace")
            if process.returncode:
                raise PdfBuildError("The CV could not be built. Check for very long words or unusual characters.")
        pdf = (workdir / "cv.pdf").read_bytes() if (workdir / "cv.pdf").exists() else b""
        if not pdf.startswith(b"%PDF-"):
            raise PdfBuildError("LaTeX finished without a PDF.")
        log_text = (workdir / "cv.log").read_text(encoding="utf-8", errors="replace") if (workdir / "cv.log").exists() else last_output
        return pdf, _parse_latex_log(log_text)


def compile_pdf(tex_source, pdflatex=None, photo_file=None):
    pdf, _ = compile_pdf_with_info(tex_source, pdflatex=pdflatex, photo_file=photo_file)
    return pdf


def merge_pdfs(pdfs, pdfunite=None):
    """Combine multiple PDFs (e.g. FI + EN) into one submission PDF using poppler's pdfunite."""
    pdfs = [p for p in pdfs if p]
    if not pdfs:
        raise PdfBuildError("LaTeX finished without a PDF.")
    if len(pdfs) == 1:
        return pdfs[0]
    executable = pdfunite or shutil.which("pdfunite")
    if not executable:
        raise FileNotFoundError("pdfunite is not installed.")
    with _compile_lock, tempfile.TemporaryDirectory(prefix="jobpult-merge-") as directory:
        workdir = Path(directory)
        inputs = []
        for idx, data in enumerate(pdfs):
            path = workdir / f"part-{idx}.pdf"
            path.write_bytes(data)
            inputs.append(str(path))
        output = workdir / "combined.pdf"
        try:
            process = subprocess.Popen(
                [executable, *inputs, str(output)],
                cwd=workdir, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                preexec_fn=_limits)
        except OSError as error:
            raise PdfBuildError("The PDF combiner could not be started.") from error
        try:
            process.communicate(timeout=COMPILE_SECONDS)
        except subprocess.TimeoutExpired as error:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise PdfBuildError("Combining the PDFs took too long.") from error
        if process.returncode or not output.exists():
            raise PdfBuildError("The combined PDF could not be built.")
        merged = output.read_bytes()
        if not merged.startswith(b"%PDF-"):
            raise PdfBuildError("The combined PDF could not be built.")
        return merged


# ---------------------------------------------------------------- cache

def _cache_dir(user_id):
    import db               # the PDFs live next to the database (and follow it in tests)
    return Path(db.DATA_DIR) / "cv-pdfs" / str(int(user_id))


def cache_key(tex_source, photo_file=None):
    style = STYLE_FILE.read_bytes()
    photo_bytes = Path(photo_file).read_bytes() if (photo_file and Path(photo_file).is_file()) else b""
    return hashlib.sha256(tex_source.encode("utf-8") + b"\0" + style + b"\0" + photo_bytes).hexdigest()[:24]


def build_with_info(cv, user_id, pdflatex=None):
    """The CV's PDF and layout diagnostics, cached until the CV, style, or photo changes."""
    pfile = photo_path(user_id) if cv.get("show_photo") else None
    pname = f"photo.{pfile.suffix.lower().lstrip('.')}" if pfile else None
    source = render_tex(cv, photo_filename=pname)
    folder = _cache_dir(user_id)
    key = cache_key(source, photo_file=pfile)
    path = folder / f"{int(cv['id'])}-{key}.pdf"
    meta_path = path.with_suffix(".json")
    if path.exists() and meta_path.exists():
        try:
            return path.read_bytes(), json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    pdf, info = compile_pdf_with_info(source, pdflatex=pdflatex, photo_file=pfile)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    for old in folder.glob(f"{int(cv['id'])}-*"):
        old.unlink(missing_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(pdf)
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    meta_tmp = meta_path.with_suffix(".json.tmp")
    meta_tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    os.chmod(meta_tmp, 0o600)
    meta_tmp.replace(meta_path)
    return pdf, info


def build(cv, user_id, pdflatex=None):
    """The CV's PDF, compiled only when the CV (or the layout/photo) changed since the last time."""
    pfile = photo_path(user_id) if cv.get("show_photo") else None
    pname = f"photo.{pfile.suffix.lower().lstrip('.')}" if pfile else None
    source = render_tex(cv, photo_filename=pname)
    folder = _cache_dir(user_id)
    key = cache_key(source, photo_file=pfile)
    path = folder / f"{int(cv['id'])}-{key}.pdf"
    if path.exists():
        return path.read_bytes()
    pdf = compile_pdf(source, pdflatex) if pfile is None else compile_pdf_with_info(source, pdflatex=pdflatex, photo_file=pfile)[0]
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    for old in folder.glob(f"{int(cv['id'])}-*"):
        old.unlink(missing_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(pdf)
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    return pdf


def combined_download_name(cv, lang_suffix=False):
    """Clean ATS-friendly filename for combined/role exports: 'Aino-Makela-CV-Analyst.pdf'."""
    content = cv.get("content") or {}
    name = content.get("full_name") or "CV"
    role = content.get("target_role") or cv.get("title") or ""
    parts = [name, "CV"] + ([role] if role else []) + ([cv["language"].upper()] if lang_suffix and cv.get("language") else [])
    return clean_download_name(*parts)


def build_combined(cv, twin_cv, user_id, language_order=None, pdflatex=None, pdfunite=None):
    """Build a combined bilingual PDF (main language first) or single-language PDF if unpaired.
    Returns (pdf_bytes, filename)."""
    order = language_order or cv.get("language_order") or "single"
    ordered = [cv]
    if twin_cv and twin_cv.get("language") != cv.get("language") and order in ("fi-first", "en-first"):
        first_lang = "fi" if order == "fi-first" else "en"
        ordered = [cv, twin_cv] if cv.get("language") == first_lang else [twin_cv, cv]
    pdfs = [build(item, user_id, pdflatex=pdflatex) for item in ordered]
    combined = merge_pdfs(pdfs, pdfunite=pdfunite) if len(pdfs) > 1 else pdfs[0]
    en_cv = next((c for c in ordered if c.get("language") == "en"), ordered[0])
    return combined, combined_download_name(en_cv)


def cached_files(user_id):
    folder = _cache_dir(user_id)
    return sorted(folder.glob("*.pdf")) if folder.exists() else []


def remove_cached(user_id, cv_id=None):
    folder = _cache_dir(user_id)
    if not folder.exists():
        return 0
    removed = 0
    for path in folder.glob(f"{int(cv_id)}-*" if cv_id is not None else "*"):
        path.unlink(missing_ok=True)
        removed += 1
    if cv_id is None:
        shutil.rmtree(folder, ignore_errors=True)
    return removed


def download_name(cv):
    """'Aino Mäkelä' -> 'Aino_Makela_CV.pdf' (letters only, so every system and ATS accepts it)."""
    name = (cv.get("content") or {}).get("full_name") or "CV"
    ascii_name = unicodedata.normalize("NFKD", name.replace("ß", "ss")).encode("ascii", "ignore").decode()
    parts = re.findall(r"[A-Za-z0-9]+", ascii_name)[:4]
    return ("_".join(parts) or "My") + "_CV.pdf"
