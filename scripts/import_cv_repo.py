#!/usr/bin/env python3
"""Import a local CV repository (facts.json + roles/*/{cv-fi.tex,cv-en.tex,job.md}) into a Jobpult member account.

Usage (inside your isolated Jobpult container):
    python3 scripts/import_cv_repo.py --email you@example.com --repo /path/to/CV

What it imports:
  - facts.json -> member's Master Facts (name, email, phone, location, certifications, languages, not_held)
  - roles/<slug>/cv-{fi,en}.tex -> member's CVs (reusing core/cv_repo.py's LaTeX parser)
  - roles/<slug>/job.md -> sets bilingual pairing and language_order (fi-first, en-first, or single)
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
from core import cv_repo  # noqa: E402


def _language_setting(role_dir):
    job_md = role_dir / "job.md"
    if not job_md.is_file():
        return "fi-first"
    text = job_md.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\*\*Language:\*\*\s*(fi-first|en-first|en-only)", text, re.I)
    return m.group(1).lower() if m else "fi-first"


def _role_title(role_dir):
    job_md = role_dir / "job.md"
    if job_md.is_file():
        for line in job_md.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    return role_dir.name.replace("-", " ").title()


def import_repo(user_id, repo_dir):
    repo_path = Path(repo_dir).resolve()
    if not repo_path.is_dir():
        raise SystemExit(f"Repository directory not found: {repo_path}")

    # 1. Import facts.json into Master Facts
    facts_file = repo_path / "facts.json"
    if facts_file.is_file():
        raw_facts = json.loads(facts_file.read_text(encoding="utf-8"))
        user = db.get_user(user_id)
        prefs = json.loads(user.get("preferences_json") or "{}")
        cards = raw_facts.get("cards") or []
        prefs["master_facts"] = {
            "full_name": str(raw_facts.get("name") or "").strip(),
            "email": str(raw_facts.get("email") or "").strip(),
            "phone": str(raw_facts.get("phone") or "").strip(),
            "location": str(raw_facts.get("location") or "").strip(),
            "certifications": "; ".join(str(c).strip() for c in cards if str(c).strip()),
            "languages": str(raw_facts.get("languages") or "").strip(),
            "not_held": [str(x).strip() for x in (raw_facts.get("not_held") or []) if str(x).strip()],
        }
        db.update_user_preferences(user_id, prefs)
        print(f"Imported master facts from {facts_file.name} ({len(prefs['master_facts']['not_held'])} not_held items).")

    # 2. Import roles/*/cv-{fi,en}.tex and pair them
    roles_dir = repo_path / "roles"
    if not roles_dir.is_dir():
        print("No roles/ directory found; nothing else to import.")
        return 0

    imported = 0
    paired = 0
    for role_dir in sorted(p for p in roles_dir.iterdir() if p.is_dir()):
        setting = _language_setting(role_dir)
        title_base = _role_title(role_dir)
        lang_ids = {}
        for lang in ("fi", "en"):
            tex_file = role_dir / f"cv-{lang}.tex"
            if not tex_file.is_file():
                continue
            tex_text = tex_file.read_text(encoding="utf-8", errors="replace")
            rel_path = f"roles/{role_dir.name}/cv-{lang}.tex"
            parsed = cv_repo.parse_tex_cv(tex_text, path=rel_path)
            content = parsed["content"]
            if not content.get("full_name"):
                user = db.get_user(user_id)
                mf = json.loads(user.get("preferences_json") or "{}").get("master_facts") or {}
                content["full_name"] = mf.get("full_name") or user["name"]
            title = f"{title_base} ({lang.upper()})"[:100]
            cv_id, _ = db.upsert_synced_cv(user_id, rel_path, title, lang, content)
            lang_ids[lang] = cv_id
            imported += 1
        if "fi" in lang_ids and "en" in lang_ids and setting in ("fi-first", "en-first"):
            db.set_cv_pair(user_id, lang_ids["fi"], lang_ids["en"], language_order=setting)
            paired += 1
    print(f"Imported {imported} CV(s) and paired {paired} bilingual role(s).")
    return imported


def main():
    parser = argparse.ArgumentParser(description="Import a local CV repository into a Jobpult account.")
    parser.add_argument("--email", required=True, help="Email address of the target Jobpult account")
    parser.add_argument("--repo", required=True, help="Path to the local CV repository (with facts.json and roles/)")
    args = parser.parse_args()

    db.init()
    user = db.get_user_by_email(args.email)
    if not user:
        raise SystemExit(f"No Jobpult account found for {args.email}")
    import_repo(user["id"], args.repo)


if __name__ == "__main__":
    main()
