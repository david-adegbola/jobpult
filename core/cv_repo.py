"""Read-only GitHub CV repository sync and multi-format CV parser (.tex, .md, .json).

Uses only Python's standard library (urllib.request) with least-privilege read access (Contents: read-only).
Never writes to GitHub and never logs repository tokens.
"""

import base64
import json
import re
from urllib import error, request

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,120}$")


class RepoSyncError(Exception):
    """A safe, user-facing repository sync error (never contains credentials)."""


def validate_repo(repo, branch="main"):
    repo = (repo or "").strip().removesuffix(".git")
    if repo.startswith("https://github.com/"):
        repo = repo.removeprefix("https://github.com/").strip("/")
    branch = (branch or "main").strip()
    if not REPO_RE.match(repo):
        raise RepoSyncError("Enter the repository as owner/name (for example david-adegbola/cv).")
    if not BRANCH_RE.match(branch) or ".." in branch:
        raise RepoSyncError("Enter a valid branch name (for example main).")
    return repo, branch


def _default_fetch_json(url, token=""):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Jobpult/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = request.Request(url, headers=headers)
    try:
        with request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as err:
        if err.code == 401:
            raise RepoSyncError("GitHub authentication failed. Check your read-only token.") from None
        if err.code == 403:
            raise RepoSyncError("GitHub access was denied or rate-limited. Check repository permissions.") from None
        if err.code == 404:
            raise RepoSyncError("Repository or branch not found on GitHub (private repos require a token).") from None
        raise RepoSyncError(f"GitHub returned HTTP {err.code}.") from None
    except Exception:
        raise RepoSyncError("Could not reach GitHub right now. Try again later.") from None


# ---------------------------------------------------------------- LaTeX, Markdown & JSON CV parsers

def _extract_brace(text, start):
    """Extract balanced {...} starting at index `start` (where text[start] == '{'). Returns (inner, next_idx)."""
    if start >= len(text) or text[start] != "{":
        return "", start
    depth = 0
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    return text[start + 1:], len(text)


def _clean_latex(text, lang="en"):
    """Convert LaTeX inline markup into clean plain text while preserving factual content."""
    s = re.sub(r"(?<!\\)%[^\n]*", "", text)
    # \href{url}{label} -> label (or url if label empty)
    s = re.sub(r"\\href\{([^}]*)\}\{([^}]*)\}", lambda m: m.group(2).strip() or m.group(1).strip(), s)
    # \job{Role}{Employer} -> Role — Employer
    s = re.sub(r"\\job\{([^}]*)\}\{([^}]*)\}", lambda m: f"{m.group(1).strip()} — {m.group(2).strip()}", s)
    # Unwrap common formatting macros
    for _ in range(3):
        s = re.sub(r"\\(?:textbf|textit|textsc|emph|texttt|underline|Large|Huge|small|normalsize)\{([^{}]*)\}", r"\1", s)
    # Known cv-style labels
    cvt_map = {
        "location": "Location", "phone": "Phone", "email": "Email", "summary": "Summary",
        "education": "Education", "skills": "Skills", "experience": "Experience",
        "projects": "Projects", "cards": "Certifications", "languages": "Languages",
        "hobbies": "Hobbies", "references": "References",
        "refsavailable": "Suosittelijat pyydettäessä." if lang == "fi" else "References available upon request.",
    }
    s = re.sub(r"\\cvt\{([^}]*)\}", lambda m: cvt_map.get(m.group(1).strip().lower(), m.group(1).strip()), s)
    s = re.sub(r"\\fa[A-Za-z]+\{\}?", "", s)
    s = s.replace(r"\par", "\n").replace(r"\\", "\n")
    s = re.sub(r"\\&", "&", s)
    s = re.sub(r"\\%", "%", s)
    s = re.sub(r"\\_", "_", s)
    s = re.sub(r"\\#", "#", s)
    s = re.sub(r"\\\$", "$", s)
    s = s.replace("--", "–")
    s = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s)
    s = s.replace("{", "").replace("}", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in s.splitlines()]
    return "\n".join(line for line in lines if line)


def _find_cvlines(section_text):
    """Parse \\cvline[opt]{label}{value} pairs inside a LaTeX section."""
    pairs = []
    pos = 0
    while True:
        m = re.search(r"\\cvline(?:\[[^\]]*\])?\s*\{", section_text[pos:])
        if not m:
            break
        i = pos + m.end() - 1
        label, i = _extract_brace(section_text, i)
        while i < len(section_text) and section_text[i].isspace():
            i += 1
        val, i = _extract_brace(section_text, i)
        pairs.append((label.strip(), val.strip()))
        pos = i
    return pairs


def _find_cventries(section_text):
    """Parse \\begin{cventry}{dates}{header} ... \\end{cventry} blocks."""
    entries = []
    pos = 0
    while True:
        m = re.search(r"\\begin\{cventry\}\s*\{", section_text[pos:])
        if not m:
            break
        i = pos + m.end() - 1
        dates, i = _extract_brace(section_text, i)
        while i < len(section_text) and section_text[i].isspace():
            i += 1
        header, i = _extract_brace(section_text, i)
        end_m = re.search(r"\\end\{cventry\}", section_text[i:])
        if not end_m:
            break
        body = section_text[i:i + end_m.start()]
        tags = ""
        tm = re.search(r"\\sotagrow\{([^}]*)\}", body)
        if tm:
            tags = tm.group(1).strip()
            body = body[:tm.start()] + body[tm.end():]
        lines = [f"{_clean_latex(dates)} — {_clean_latex(header)}"]
        cleaned_body = _clean_latex(body)
        if cleaned_body:
            lines.extend(cleaned_body.splitlines())
        if tags:
            lines.append(f"Tags: {tags}")
        entries.append("\n".join(lines))
        pos = i + end_m.end()
    return entries


def _detect_cv_language(path, text):
    low = path.lower()
    if low.endswith("-fi.tex") or low.endswith("_fi.tex") or low.endswith("-fi.md"):
        return "fi"
    if low.endswith("-en.tex") or low.endswith("_en.tex") or low.endswith("-en.md"):
        return "en"
    if re.search(r"\b(työkokemus|koulutus|taidot|suomi)\b", text, re.I):
        return "fi"
    return "en"


def parse_tex_cv(text, path=""):
    """Parse a Jobpult / cv-style.sty LaTeX CV into Jobpult's structured CV dict."""
    lang = _detect_cv_language(path, text)
    content = {k: "" for k in (
        "full_name", "email", "phone", "location", "target_role", "summary",
        "education", "experience", "skills", "projects", "certifications",
        "languages", "hobbies", "references", "links",
    )}
    # Target role
    rm = re.search(r"\\cvrole\{([^}]*)\}", text)
    if rm:
        content["target_role"] = _clean_latex(rm.group(1))
    # Full name
    nm = re.search(r"\\Huge\s*\\textsc\{([^}]*)\}", text)
    if nm:
        content["full_name"] = _clean_latex(nm.group(1))
    # Header contact lines
    hm = re.search(r"\\begin\{cvheader\}(.*?)\\end\{cvheader\}", text, re.S)
    if hm:
        for raw_label, raw_val in _find_cvlines(hm.group(1)):
            lbl = _clean_latex(raw_label).rstrip(":").lower()
            val = _clean_latex(raw_val)
            if "location" in lbl or "sijainti" in lbl:
                content["location"] = val
            elif "phone" in lbl or "puhelin" in lbl:
                content["phone"] = val
            elif "email" in lbl or "sähköposti" in lbl:
                content["email"] = val
            elif "link" in lbl:
                hrefs = re.findall(r"\\href\{([^}]*)\}\{([^}]*)\}", raw_val)
                if hrefs:
                    val = "\n".join(
                        f"{_clean_latex(text)}: {url.strip()}" if _clean_latex(text) else url.strip()
                        for url, text in hrefs
                    )
                content["links"] = (content["links"] + "\n" if content["links"] else "") + val

    # Split into \section{...} blocks
    sec_matches = list(re.finditer(r"\\section\*?\{", text))
    sections = []
    for idx, m in enumerate(sec_matches):
        heading, after = _extract_brace(text, m.end() - 1)
        end = sec_matches[idx + 1].start() if idx + 1 < len(sec_matches) else len(text)
        body = text[after:end].split(r"\end{document}")[0]
        sections.append((_clean_latex(heading).lower(), body))

    skill_rows, cert_rows, lang_rows = [], [], []
    for heading, body in sections:
        if any(k in heading for k in ("summary", "profiili", "esittely", "yhteenveto")):
            tab = re.search(r"\\begin\{tabular\}\{[^}]*\}(.*?)\\end\{tabular\}", body, re.S)
            raw = tab.group(1) if tab else body
            paras = [_clean_latex(p) for p in re.split(r"(?:\\\\|\n)\s*(?:\\\\|\n)+", raw) if _clean_latex(p)]
            content["summary"] = "\n\n".join(paras)
        elif any(k in heading for k in ("education", "koulutus")):
            pairs = _find_cvlines(body)
            content["education"] = "\n".join(f"{_clean_latex(k).rstrip(':')}: {_clean_latex(v)}" for k, v in pairs) or _clean_latex(body)
        elif any(k in heading for k in ("skill", "taid", "osaam")):
            for raw_k, raw_v in _find_cvlines(body):
                k_clean = _clean_latex(raw_k).rstrip(":")
                v_clean = _clean_latex(raw_v)
                k_low = k_clean.lower()
                if any(w in k_low for w in ("card", "cert", "kort", "lupa", "pätevy")):
                    cert_rows.append(v_clean)
                elif any(w in k_low for w in ("lang", "kiel")):
                    lang_rows.append(v_clean)
                else:
                    skill_rows.append(f"{k_clean}: {v_clean}" if k_clean else v_clean)
        elif any(k in heading for k in ("experience", "kokemus", "työ")):
            entries = _find_cventries(body)
            content["experience"] = "\n\n".join(entries) if entries else _clean_latex(body)
        elif any(k in heading for k in ("project", "projekti")):
            entries = _find_cventries(body)
            content["projects"] = "\n\n".join(entries) if entries else _clean_latex(body)
        elif any(k in heading for k in ("hobb", "harrast")):
            content["hobbies"] = _clean_latex(body)
        elif any(k in heading for k in ("reference", "suosit")):
            pairs = _find_cvlines(body)
            if pairs:
                content["references"] = "\n".join(
                    f"{_clean_latex(k, lang).rstrip(':')}: {_clean_latex(v, lang)}" if _clean_latex(k, lang) else _clean_latex(v, lang)
                    for k, v in pairs
                )
            else:
                content["references"] = _clean_latex(body, lang)

    content["skills"] = "\n".join(skill_rows)
    content["certifications"] = "\n".join(cert_rows)
    content["languages"] = "\n".join(lang_rows)
    role_slug = path.split("/")[-2] if "/" in path else "cv"
    title = f"{content['target_role'] or role_slug.replace('-', ' ').title()} ({lang.upper()})"
    return {"title": title, "language": lang, "content": content}


def parse_markdown_cv(text, path=""):
    """Fallback parser for Markdown CVs (# Name, ## Section headings)."""
    content = {k: "" for k in (
        "full_name", "email", "phone", "location", "target_role", "summary",
        "education", "experience", "skills", "projects", "certifications",
        "languages", "hobbies", "references", "links",
    )}
    current = "summary"
    buckets = {}
    for line in text.splitlines():
        if line.startswith("# "):
            content["full_name"] = line[2:].strip()
        elif line.startswith("## "):
            h = line[3:].strip().lower()
            for field in ("summary", "education", "experience", "skills", "projects", "certifications", "languages", "hobbies", "references", "links"):
                if field in h:
                    current = field
                    break
        else:
            buckets.setdefault(current, []).append(line)
    for k, lines in buckets.items():
        content[k] = "\n".join(lines).strip()
    lang = _detect_cv_language(path, text)
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0] if path else "CV"
    return {"title": f"{content['target_role'] or stem} ({lang.upper()})", "language": lang, "content": content}


def parse_json_cv(text, path=""):
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("JSON CV must be an object.")
    raw = data.get("content") if isinstance(data.get("content"), dict) else data
    content = {k: str(raw.get(k, "") or "") for k in (
        "full_name", "email", "phone", "location", "target_role", "summary",
        "education", "experience", "skills", "projects", "certifications",
        "languages", "hobbies", "references", "links",
    )}
    lang = data.get("language") if data.get("language") in ("en", "fi") else _detect_cv_language(path, text)
    title = str(data.get("title") or content["target_role"] or path or "CV")
    return {"title": title, "language": lang, "content": content}


def is_cv_file(path):
    """Recognise CV files in a repository (e.g. roles/*/cv-*.tex, cvs/*.md, cvs/*.json)."""
    low = path.lower()
    if low.startswith("shared/") or low.startswith("site/") or low.startswith("tests/") or low.startswith("."):
        return False
    name = low.rsplit("/", 1)[-1]
    if re.match(r"^cv([-_][a-z]{2})?\.(tex|md|json)$", name):
        return True
    if low.startswith("cvs/") and low.endswith((".tex", ".md", ".json")):
        return True
    return False


def sync_repository(user_id, repo, branch="main", token="", fetcher=None, store=None):
    """Read and index all CVs and supporting docs (facts.json, CV-RULES.md) from a GitHub repo.
    Never modifies the remote repository. Returns a summary dict."""
    repo, branch = validate_repo(repo, branch)
    fetch = fetcher or _default_fetch_json
    try:
        tree_data = fetch(f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1", token)
    except RepoSyncError as err:
        if store is not None:
            store.update_cv_repo_sync(user_id, error=str(err))
        raise

    commit_sha = str(tree_data.get("sha") or "")
    blobs = [item for item in (tree_data.get("tree") or []) if item.get("type") == "blob" and item.get("path")]
    cv_paths = sorted(item["path"] for item in blobs if is_cv_file(item["path"]))

    def _read_blob(path):
        data = fetch(f"https://api.github.com/repos/{repo}/contents/{path}?ref={branch}", token)
        if data.get("encoding") == "base64" and data.get("content"):
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        return str(data.get("content") or "")

    supporting = {}
    for item in blobs:
        p = item["path"]
        if p == "facts.json":
            try:
                supporting["facts"] = json.loads(_read_blob(p))
            except Exception:
                pass
        elif p == "CV-RULES.md":
            try:
                supporting["rules_excerpt"] = _read_blob(p)[:6000]
            except Exception:
                pass

    indexed, updated, skipped = 0, 0, []
    for path in cv_paths:
        try:
            raw = _read_blob(path)
            if path.lower().endswith(".tex"):
                parsed = parse_tex_cv(raw, path)
            elif path.lower().endswith(".json"):
                parsed = parse_json_cv(raw, path)
            else:
                parsed = parse_markdown_cv(raw, path)
            if store is not None:
                _cv_id, changed = store.upsert_synced_cv(
                    user_id, path, parsed["title"], parsed["language"], parsed["content"], commit_sha=commit_sha,
                )
            else:
                changed = False
            indexed += 1
            if changed:
                updated += 1
        except Exception as err:
            skipped.append({"path": path, "error": str(err)[:160]})

    if store is not None:
        store.update_cv_repo_sync(user_id, commit_sha=commit_sha, error="", supporting=supporting)
    return {
        "repo": repo,
        "branch": branch,
        "commit": commit_sha,
        "indexed": indexed,
        "updated": updated,
        "skipped": skipped,
        "has_facts": "facts" in supporting,
        "has_rules": "rules_excerpt" in supporting,
    }
