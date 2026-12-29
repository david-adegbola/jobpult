"""Zero-dependency ATS-friendly DOCX exporter for Jobpult CVs.

Builds a standards-compliant Office Open XML (.docx) archive using only Python's standard library
(zipfile + xml.sax.saxutils). Opens cleanly in Microsoft Word, LibreOffice Writer, and Google Docs.
"""

import io
import re
import zipfile
from xml.sax.saxutils import escape

from cv_latex import _experience_blocks, _paragraphs, _rows

HEADINGS = {
    "en": {
        "summary": "SUMMARY",
        "education": "EDUCATION",
        "skills": "SKILLS",
        "certifications": "CERTIFICATIONS & CARDS",
        "languages": "LANGUAGES",
        "experience": "EXPERIENCE",
        "projects": "PROJECTS",
        "hobbies": "HOBBIES",
        "references": "REFERENCES",
        "refs_note": "References available upon request.",
    },
    "fi": {
        "summary": "PROFIILI",
        "education": "KOULUTUS",
        "skills": "TAIDOT",
        "certifications": "KORTIT JA PÄTEVYYDET",
        "languages": "KIELET",
        "experience": "TYÖKOKEMUS",
        "projects": "PROJEKTIT",
        "hobbies": "HARRASTUKSET",
        "references": "SUOSITTELIJAT",
        "refs_note": "Suosittelijat pyydettäessä.",
    },
}

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""

RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""

STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
        <w:color w:val="16140F"/>
        <w:sz w:val="21"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr>
    </w:pPrDefault>
  </w:docDefaults>
</w:styles>
"""


def _xml_text(value):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value or "")))


def _p(text, *, bold=False, italic=False, size=21, color="16140F", align="", space_before=0, space_after=80,
       border_bottom=False, indent_left=0):
    ppr = []
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    ppr.append(f'<w:spacing w:before="{space_before}" w:after="{space_after}" w:line="264" w:lineRule="auto"/>')
    if indent_left:
        ppr.append(f'<w:ind w:left="{indent_left}"/>')
    if border_bottom:
        ppr.append('<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="4" w:color="16140F"/></w:pBdr>')
    rpr = [f'<w:sz w:val="{size}"/>', f'<w:color w:val="{color}"/>']
    if bold:
        rpr.append("<w:b/>")
    if italic:
        rpr.append("<w:i/>")
    safe = _xml_text(text)
    return (
        f'<w:p><w:pPr>{"".join(ppr)}</w:pPr>'
        f'<w:r><w:rPr>{"".join(rpr)}</w:rPr><w:t xml:space="preserve">{safe}</w:t></w:r></w:p>'
    )


def _labeled_row(label, value):
    return (
        '<w:p><w:pPr><w:spacing w:before="20" w:after="60" w:line="264" w:lineRule="auto"/></w:pPr>'
        f'<w:r><w:rPr><w:b/><w:sz w:val="20"/><w:color w:val="16140F"/></w:rPr>'
        f'<w:t xml:space="preserve">{_xml_text(label)}: </w:t></w:r>'
        f'<w:r><w:rPr><w:sz w:val="20"/><w:color w:val="16140F"/></w:rPr>'
        f'<w:t xml:space="preserve">{_xml_text(value)}</w:t></w:r></w:p>'
    )


def build_cv_docx(cv):
    """Build an ATS-friendly .docx bytes payload for a Jobpult CV dict."""
    content = cv.get("content") or {}
    lang = "fi" if cv.get("language") == "fi" else "en"
    h = HEADINGS[lang]
    full_name = (content.get("full_name") or cv.get("title") or "CV").strip()
    target_role = (content.get("target_role") or "").strip()

    body = [_p(full_name, bold=True, size=36, align="center", space_after=40)]
    if target_role:
        body.append(_p(target_role, italic=True, size=24, color="4A463D", align="center", space_after=80))

    contact_parts = [
        (content.get(k) or "").strip()
        for k in ("location", "phone", "email")
        if (content.get(k) or "").strip()
    ]
    links = [line.strip() for line in (content.get("links") or "").splitlines() if line.strip()]
    contact_line = "  |  ".join(contact_parts + links)
    if contact_line:
        body.append(_p(contact_line, size=19, color="4A463D", align="center", space_after=140, border_bottom=True))

    def add_heading(title):
        body.append(_p(title, bold=True, size=22, color="0E4D3A", space_before=180, space_after=80, border_bottom=True))

    summary_paras = _paragraphs(content.get("summary") or "")
    if summary_paras:
        add_heading(h["summary"])
        for para in summary_paras:
            body.append(_p(para, size=20, space_after=80))

    edu_rows = _rows(content.get("education") or "")
    if edu_rows:
        add_heading(h["education"])
        for row in edu_rows:
            if ":" in row:
                k, v = row.split(":", 1)
                body.append(_labeled_row(k.strip(), v.strip()))
            else:
                body.append(_p(row, size=20))

    skill_rows = _rows(content.get("skills") or "")
    if skill_rows:
        add_heading(h["skills"])
        for row in skill_rows:
            if ":" in row:
                k, v = row.split(":", 1)
                body.append(_labeled_row(k.strip(), v.strip()))
            else:
                body.append(_p(row, size=20))

    for key in ("certifications", "languages"):
        rows = _rows(content.get(key) or "")
        if rows:
            add_heading(h[key])
            for row in rows:
                body.append(_p(row, size=20))

    for key in ("experience", "projects"):
        blocks = _experience_blocks(content.get(key) or "")
        if blocks:
            add_heading(h[key])
            for block in blocks:
                lines = [line for line in block if not re.match(r"^(?:tags|tagit)\s*:", line, re.I)]
                if not lines:
                    continue
                body.append(_p(lines[0], bold=True, size=21, space_before=80, space_after=40))
                for detail in lines[1:]:
                    body.append(_p(f"• {detail}", size=20, space_after=40, indent_left=280))

    hobbies = (content.get("hobbies") or "").strip()
    if hobbies:
        add_heading(h["hobbies"])
        body.append(_p(hobbies, size=20))

    add_heading(h["references"])
    ref_rows = _rows(content.get("references") or "")
    if ref_rows:
        for row in ref_rows:
            if ":" in row:
                k, v = row.split(":", 1)
                body.append(_labeled_row(k.strip(), v.strip()))
            else:
                body.append(_p(row, size=20))
    else:
        body.append(_p(h["refs_note"], italic=True, size=19, color="4A463D"))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(body)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1008" w:right="1008" w:bottom="1008" w:left="1008"/></w:sectPr>'
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS_XML)
        zf.writestr("word/styles.xml", STYLES_XML)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def docx_filename(cv):
    content = cv.get("content") or {}
    name = (content.get("full_name") or cv.get("title") or "CV").strip()
    role = (content.get("target_role") or "").strip()
    raw = f"{name}-{role}-CV" if role else f"{name}-CV"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", raw).strip("-") or "Jobpult-CV"
    return f"{slug[:80]}.docx"
