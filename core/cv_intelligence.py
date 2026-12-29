"""Intelligent multi-CV matching, selection, and grounded CV tailoring for Jobpult.

Given a saved job and all CVs indexed from the connected CV repository:
1. Analyses the job's requirements, skills, language, and hard blockers.
2. Evaluates every available CV on actual experience, skills, education, and project relevance (not just title).
3. Decides: use_existing | tailor_existing | create_new.
4. Produces a grounded tailored/new CV draft that preserves 100% factual accuracy, never fabricates claims,
   and flags genuine gaps clearly.
"""

import re

from core import blockers as core_blockers
from core import language as core_language
from core import text as core_text


def _rows(value):
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def _experience_blocks(value):
    blocks, current, blank_line = [], [], False
    for raw_line in (value or "").splitlines():
        line = raw_line.strip()
        if not line:
            blank_line = True
            continue
        is_dated_heading = any(
            sep in line and bool(re.search(r"\d", line.partition(sep)[0]))
            for sep in (": ", " — ", " – ")
        )
        if current and (blank_line or is_dated_heading):
            blocks.append(current.copy())
            current.clear()
        current.append(line)
        blank_line = False
    if current:
        blocks.append(current.copy())
    return blocks

STOP_WORDS = {
    "about", "after", "again", "against", "also", "always", "among", "another", "apply", "application",
    "because", "before", "being", "between", "both", "candidate", "company", "could", "during", "each",
    "either", "employer", "employment", "every", "experience", "finland", "from", "full", "have", "here",
    "hours", "include", "including", "into", "job", "join", "looking", "make", "more", "most", "must",
    "need", "needed", "offer", "open", "opportunity", "other", "our", "part", "people", "person", "place",
    "position", "read", "ready", "required", "requirement", "requirements", "role", "salary", "search",
    "send", "should", "skills", "some", "start", "strong", "student", "such", "tasks", "team", "that",
    "their", "them", "then", "there", "these", "they", "this", "time", "under", "very", "want", "week",
    "well", "what", "when", "where", "which", "while", "will", "with", "within", "work", "worker",
    "working", "year", "years", "your",
    # Finnish common filler words
    "aina", "alueella", "avoin", "edellytämme", "enemmän", "etsimme", "haemme", "hakemus", "haku",
    "hakuaika", "henkilö", "hyvä", "joka", "jonka", "jotka", "kaikki", "kanssa", "kautta", "kokemus",
    "koko", "koska", "kuin", "kuten", "lisätietoja", "mahdollisuus", "meillä", "meille", "meidän",
    "missä", "mitä", "mukaan", "myös", "niin", "noin", "nyt", "olemaan", "olemme", "olet", "olla",
    "oman", "omat", "osa", "osaaminen", "paikka", "palvelu", "palkka", "päivä", "sekä", "sillä",
    "sinua", "sinulla", "sinulle", "sinun", "sitä", "suomessa", "tarjoamme", "tehtävä", "tehtävään",
    "tehtävät", "tiimi", "toimii", "tule", "työ", "työaika", "työpaikka", "työsuhde", "työtä",
    "vaaditaan", "vain", "voimme", "voit", "vuoden", "vuotta", "yhdessä", "yritys",
}


def _tokens(text):
    words = core_text.tokens(text or "")
    return {w for w in words if len(w) >= 3 and w not in STOP_WORDS and not w.isdigit()}


def _cv_full_text(cv):
    c = cv.get("content") or {}
    return "\n".join(str(c.get(k) or "") for k in (
        "target_role", "summary", "education", "skills", "certifications",
        "languages", "experience", "projects", "hobbies",
    ))


def _score_cv_against_job(job, cv, job_tokens, job_lang):
    c = cv.get("content") or {}
    exp_tokens = _tokens((c.get("experience") or "") + "\n" + (c.get("projects") or ""))
    skill_tokens = _tokens((c.get("skills") or "") + "\n" + (c.get("certifications") or "") + "\n" + (c.get("education") or ""))
    role_tokens = _tokens((c.get("target_role") or "") + "\n" + (c.get("summary") or ""))
    all_cv_tokens = exp_tokens | skill_tokens | role_tokens

    if not job_tokens:
        return {"score": 0, "matched": [], "missing": [], "hard_gaps": [], "exp_hits": 0, "skill_hits": 0}

    exp_hits = sorted(job_tokens & exp_tokens)
    skill_hits = sorted(job_tokens & skill_tokens)
    all_hits = sorted(job_tokens & all_cv_tokens)
    missing = sorted(job_tokens - all_cv_tokens)

    # Weighted relevance: experience (45%), skills/education (35%), role/summary (10%), language fit (10%)
    denom = max(1, min(len(job_tokens), 24))
    exp_score = min(1.0, len(exp_hits) / max(1, denom * 0.45)) * 45
    skill_score = min(1.0, len(skill_hits) / max(1, denom * 0.35)) * 35
    role_score = min(1.0, len(job_tokens & role_tokens) / max(1, denom * 0.25)) * 10
    lang_score = 10 if (cv.get("language") == job_lang or not job_lang) else 4
    score = int(round(min(100, exp_score + skill_score + role_score + lang_score)))

    # Hard blockers (licences, cards, fluent Finnish, years of experience)
    ad_text = f"{job.get('title', '')}\n{job.get('ad_text', '')}"
    cv_text = _cv_full_text(cv)
    hard_gaps = [label for label in core_blockers.in_ad(ad_text) if not core_blockers.shown_in(label, [cv_text])]
    if hard_gaps:
        score = min(score, 74)          # hard gaps prevent "use_existing" auto-approval without review

    return {
        "score": score,
        "matched": all_hits[:18],
        "missing": missing[:14],
        "hard_gaps": hard_gaps,
        "exp_hits": len(exp_hits),
        "skill_hits": len(skill_hits),
    }


def _reorder_skills(skills_text, job_tokens):
    """Put skill rows that match job keywords first, keeping every fact intact."""
    rows = _rows(skills_text or "")
    if not rows:
        return skills_text or "", False
    scored = []
    for idx, row in enumerate(rows):
        low = row.lower()
        is_want = low.startswith("want to learn") or low.startswith("haluan oppia")
        hits = 0 if is_want else len(_tokens(row) & job_tokens)
        scored.append((1 if is_want else 0, -hits, idx, row))
    reordered = [r for _, _, _, r in sorted(scored)]
    return "\n".join(reordered), reordered != rows


def _reorder_experience(exp_text, job_tokens):
    """Emphasise the most job-relevant experience entries while preserving every factual detail."""
    blocks = _experience_blocks(exp_text or "")
    if len(blocks) <= 1:
        return exp_text or "", False
    scored = []
    for idx, block in enumerate(blocks):
        text = "\n".join(block)
        hits = len(_tokens(text) & job_tokens)
        scored.append((-hits, idx, text))
    # Keep chronological order if no block has >1 hit; otherwise bubble top-matching entries first
    if max(-s[0] for s in scored) >= 2:
        ordered = [t for _, _, t in sorted(scored)]
    else:
        ordered = [t for _, _, t in sorted(scored, key=lambda x: x[1])]
    original = ["\n".join(b) for b in blocks]
    return "\n\n".join(ordered), ordered != original


def _build_grounded_summary(base_summary, job, matched_skills, target_lang):
    """Prepend a factual, job-aligned opening sentence without inventing any claim."""
    role = (job.get("title") or "").strip()
    company = (job.get("company") or "").strip()
    top = ", ".join(matched_skills[:4])
    if target_lang == "fi":
        lead = f"Haen tehtävään {role}" + (f" ({company})" if company else "") + "."
        if top:
            lead += f" Osaamiseni ja kokemukseni vastaavat erityisesti näitä ilmoituksen osa-alueita: {top}."
    else:
        lead = f"Applying for {role}" + (f" at {company}" if company else "") + "."
        if top:
            lead += f" My verified background aligns directly with: {top}."
    clean_base = (base_summary or "").strip()
    if not clean_base:
        return lead
    if role and role.lower() in clean_base.lower():
        return clean_base
    return f"{lead}\n\n{clean_base}"


def _synthesize_new_cv(job, source_cvs, job_tokens, target_lang):
    """Build a new grounded CV combining the strongest verified sections across all connected CVs."""
    # Prefer contact/education/languages/certifications from the richest CV in target_lang (or first CV)
    same_lang = [cv for cv in source_cvs if cv.get("language") == target_lang]
    anchor = (same_lang or source_cvs)[0]
    ac = anchor.get("content") or {}

    # Pool unique skill rows and experience blocks across all same-language CVs (fallback: all CVs)
    pool = same_lang or source_cvs
    seen_skills, skill_rows = set(), []
    seen_exp, exp_blocks = set(), []
    for cv in pool:
        c = cv.get("content") or {}
        for row in _rows(c.get("skills") or ""):
            key = row.strip().lower()
            if key not in seen_skills:
                seen_skills.add(key)
                skill_rows.append(row)
        for block in _experience_blocks(c.get("experience") or ""):
            text = "\n".join(block)
            key = block[0].strip().lower()
            if key not in seen_exp:
                seen_exp.add(key)
                exp_blocks.append(text)

    skills_joined, _ = _reorder_skills("\n".join(skill_rows), job_tokens)
    exp_joined, _ = _reorder_experience("\n\n".join(exp_blocks), job_tokens)
    matched = sorted(job_tokens & _tokens(skills_joined + "\n" + exp_joined))

    content = {
        "full_name": ac.get("full_name", ""),
        "email": ac.get("email", ""),
        "phone": ac.get("phone", ""),
        "location": ac.get("location", ""),
        "links": ac.get("links", ""),
        "target_role": (job.get("title") or ac.get("target_role") or "").strip()[:120],
        "summary": _build_grounded_summary(ac.get("summary", ""), job, matched, target_lang),
        "education": ac.get("education", ""),
        "skills": skills_joined,
        "certifications": ac.get("certifications", ""),
        "languages": ac.get("languages", ""),
        "experience": exp_joined,
        "projects": ac.get("projects", ""),
        "hobbies": ac.get("hobbies", ""),
    }
    title = f"{(job.get('title') or 'New CV').strip()[:80]} — Tailored ({target_lang.upper()})"
    return {"title": title, "language": target_lang, "content": content}


def analyze_job_and_match(job, source_cvs, supporting=None):
    """Evaluate a job against all connected CVs, choose the best action, and prepare a grounded draft."""
    if not source_cvs:
        raise ValueError("Sync at least one CV from your repository before running CV analysis.")

    ad_text = f"{job.get('title', '')}\n{job.get('company', '')}\n{job.get('ad_text', '')}"
    job_tokens = _tokens(ad_text)
    detected_lang = core_language.detect(ad_text)
    target_lang = "fi" if detected_lang == "fi" else "en"

    rankings = []
    for cv in source_cvs:
        s = _score_cv_against_job(job, cv, job_tokens, target_lang)
        rankings.append({
            "cv_id": cv["id"],
            "title": cv["title"],
            "language": cv.get("language", "en"),
            "source_path": cv.get("source_path", ""),
            "score": s["score"],
            "exp_hits": s["exp_hits"],
            "skill_hits": s["skill_hits"],
            "matched_skills": s["matched"],
            "missing_skills": s["missing"],
            "hard_gaps": s["hard_gaps"],
        })
    rankings.sort(key=lambda r: (-r["score"], -r["exp_hits"], -r["skill_hits"], r["title"]))
    best = rankings[0]
    best_cv = next(cv for cv in source_cvs if cv["id"] == best["cv_id"])

    if best["score"] >= 75 and not best["hard_gaps"] and len(best["missing_skills"]) <= 2:
        action = "use_existing"
    elif best["score"] >= 30:
        action = "tailor_existing"
    else:
        action = "create_new"

    why_parts = [f"Strongest match: {best['title']} ({best['score']}/100)."]
    if best["matched_skills"]:
        why_parts.append("Matches verified skills/experience: " + ", ".join(best["matched_skills"][:6]) + ".")
    if best["hard_gaps"]:
        why_parts.append("Hard gaps flagged (never fabricated): " + "; ".join(best["hard_gaps"]) + ".")
    why_best = " ".join(why_parts)

    suggested_changes = []
    draft_cv = None
    if action == "tailor_existing":
        base_c = dict(best_cv.get("content") or {})
        new_skills, skills_moved = _reorder_skills(base_c.get("skills", ""), job_tokens)
        new_exp, exp_moved = _reorder_experience(base_c.get("experience", ""), job_tokens)
        new_summary = _build_grounded_summary(base_c.get("summary", ""), job, best["matched_skills"], best_cv.get("language", target_lang))
        base_c["target_role"] = (job.get("title") or base_c.get("target_role") or "").strip()[:120]
        base_c["summary"] = new_summary
        base_c["skills"] = new_skills
        base_c["experience"] = new_exp
        suggested_changes.append(f"Targeted summary and role title for “{job.get('title', '')}”.")
        if skills_moved:
            suggested_changes.append("Reordered skill rows to highlight job-matching skills first.")
        if exp_moved:
            suggested_changes.append("Elevated the most relevant experience entries to the top.")
        if best["hard_gaps"]:
            suggested_changes.append("Flagged genuine requirement gaps without inventing qualifications.")
        draft_cv = {
            "title": f"{(job.get('title') or best_cv['title']).strip()[:75]} — Tailored ({best_cv.get('language', 'en').upper()})",
            "language": best_cv.get("language", "en"),
            "content": base_c,
        }
    elif action == "create_new":
        draft_cv = _synthesize_new_cv(job, source_cvs, job_tokens, target_lang)
        suggested_changes.append("No existing CV aligned closely; synthesized a new draft from verified sections across your repository.")
        suggested_changes.append("Ordered skills and experience for this job while preserving factual accuracy.")
        if best["hard_gaps"]:
            suggested_changes.append("Flagged genuine requirement gaps for your review.")
    else:
        suggested_changes.append("Existing CV is already well aligned — ready to approve and attach as-is.")

    return {
        "action": action,
        "recommended_cv_id": best["cv_id"],
        "score": best["score"],
        "method": "rules",
        "draft_cv": draft_cv,
        "reasoning": {
            "why_best": why_best,
            "matched_skills": best["matched_skills"],
            "missing_skills": best["missing_skills"],
            "hard_gaps": best["hard_gaps"],
            "suggested_changes": suggested_changes,
            "rankings": rankings[:8],
            "target_language": target_lang,
        },
    }
