"""Calendar export (.ics) of upcoming application deadlines and interviews, for Apple/Google Calendar."""

from datetime import date, datetime, timedelta, timezone

import messages


def _esc(text):
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    """RFC 5545: lines longer than 75 octets continue on the next line after a space."""
    out, raw = [], line.encode("utf-8")
    while len(raw) > 75:
        cut = 75
        while (raw[cut] & 0xC0) == 0x80:      # don't split a UTF-8 character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = b" " + raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n".join(out)


def _event(uid, day, summary, description="", url=""):
    try:
        d = date.fromisoformat((day or "").strip()[:10])
    except ValueError:
        return []
    lines = ["BEGIN:VEVENT", f"UID:{uid}@jobdesk.local",
             f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
             f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
             f"SUMMARY:{_esc(summary)}"]
    if description:
        lines.append(f"DESCRIPTION:{_esc(description)}")
    if url:
        lines.append(f"URL:{url}")
    lines.append("END:VEVENT")
    return lines


def build(applications, lang="en", companies=None):
    """Deadlines of open applications, interview dates, and company revisit reminders, from today on,
    in the member's language (the job titles, notes and names stay as written)."""
    say = lambda key, **values: messages.text(lang, key, **values)      # noqa: E731
    today = date.today().isoformat()
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Jobpult//EN",
             "CALSCALE:GREGORIAN", "X-WR-CALNAME:Jobpult"]
    for a in applications:
        if a["status"] in ("Rejected", "Offer"):
            continue
        name = " – ".join(x for x in (a["title"], a["company"]) if x)
        contact = a.get("contact") or " ".join(
            x for x in (a.get("contact_name", ""), a.get("contact_phone", "")) if x
        )
        if a["deadline"] and a["deadline"] >= today:
            lines += _event(f"deadline-{a['job_id']}", a["deadline"], say("ics.deadline", name=name),
                            say("ics.status", status=say(f"status.{a['status']}"), cv=a["cv_role"] or "-"), a["url"])
        if a["status"] == "Interview" and a["next_action_date"] and a["next_action_date"] >= today:
            lines += _event(f"interview-{a['id']}", a["next_action_date"], say("ics.interview", name=name),
                            "\n".join(x for x in (a["next_action"], say("ics.contact", contact=contact) if contact else "",
                                                  a["notes"]) if x),
                            a["url"])
    for c in (companies or []):
        rdate = c.get("reminder_date") or ""
        if rdate and rdate >= today:
            desc = "\n".join(x for x in (c.get("reminder_note") or "", c.get("target_role") or "", c.get("notes") or "") if x)
            url = c.get("careers_url") or c.get("website_url") or ""
            lines += _event(f"company-{c['id']}", rdate, say("ics.company", name=c["name"]), desc, url)
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(l) for l in lines) + "\r\n").encode("utf-8")
