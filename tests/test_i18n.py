"""Interface language and theme on the server: the account columns and API, error codes the pages translate,
emails and calendar files in the member's language, and the first-paint script shared by every page."""

import ast
import pathlib
import re
import unittest
from datetime import date, timedelta

import db
import ics
import messages
import public
import server
import test_server     # the module, not the class: a test class imported here would run its tests twice

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Messages that never reach a page: the removed News desk and the administrator script's own checks
NOT_SHOWN = {"News state must be an object.", "News state must include a boolean read or saved value.",
             "That email address already has an account. Use a separate address for the administrator.",
             "The authenticator secret is missing or malformed.", "The name must be 100 characters or fewer.",
             "Social preview images must use an absolute HTTPS or root-relative PNG/JPEG path."}


class CatalogueTests(unittest.TestCase):
    def test_every_literal_message_shown_to_members_has_a_code(self):
        missing = []
        for name in ["server.py", "db.py", "cv_pdf.py", "core/documents.py", "core/draft.py", "core/evaluate.py",
                     "core/fit.py", "public.py"]:
            for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                arg = (node.args[1] if called == "error" and len(node.args) == 2
                       else node.args[0] if called in ("ValueError", "PdfBuildError", "coded") and node.args else None)
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value not in NOT_SHOWN \
                        and messages.identify(arg.value)[0] == "unknown":
                    missing.append(f"{name}: {arg.value}")
        self.assertEqual(missing, [])

    def test_values_are_taken_out_of_messages_and_numbers_stay_numbers(self):
        self.assertEqual(messages.identify("You can save up to 20 searches. Delete one first."), ("search.limit", {"limit": 20}))
        self.assertEqual(messages.identify("The CV is longer than 60,000 characters; shorten it."), ("pdf.cv_long", {"limit": 60000}))
        self.assertEqual(messages.identify("Something nobody wrote down."), ("unknown", {}))

    def test_the_first_paint_script_is_the_same_on_every_page(self):
        scripts = {re.search(r"<script>/\* first-paint prefs \*/.*?</script>", (ROOT / "static" / page).read_text(encoding="utf-8")).group(0)
                   for page in ("index.html", "employers.html")}
        self.assertEqual(scripts, {public.FIRST_PAINT_SCRIPT})
        self.assertIn('localStorage.getItem("jobdesk:theme")', public.FIRST_PAINT_SCRIPT)


class LanguageApiTests(unittest.TestCase):
    setUp_server = test_server.JobApiTests.setUp
    stop_server = test_server.JobApiTests.stop_server
    request = test_server.JobApiTests.request
    sign_in_by_link = test_server.JobApiTests.sign_in_by_link
    last_link_token = test_server.JobApiTests.last_link_token

    def setUp(self):
        self.setUp_server()

    def test_language_and_theme_are_saved_on_the_account_and_checked(self):
        status, me = self.request("GET", "/api/auth/me")
        self.assertEqual((me["user"]["language"], me["user"]["theme"]), (None, None))     # the browser decides until chosen
        status, saved = self.request("POST", "/api/account/display", {"language": "fi"})
        self.assertEqual((status, saved), (200, {"language": "fi", "theme": None}))
        status, saved = self.request("POST", "/api/account/display", {"theme": "dark"})
        self.assertEqual(saved, {"language": "fi", "theme": "dark"})
        status, state = self.request("GET", "/api/state")
        self.assertEqual((state["user"]["language"], state["user"]["theme"]), ("fi", "dark"))
        for bad in ({"language": "sv"}, {"theme": "sepia"}, {}, []):
            status, error = self.request("POST", "/api/account/display", bad)
            self.assertEqual(status, 400, bad)
            self.assertIn(error["code"], {"prefs.language", "prefs.theme", "body.what"})

    def test_errors_carry_a_code_and_values_for_the_page(self):
        status, error = self.request("POST", "/api/auth/verify", {"token": "x" * 30}, headers={"Cookie": ""})
        self.assertEqual((status, error["code"], error["vars"]), (400, "auth.link_invalid", {}))
        self.assertIn("invalid", error["error"])                    # the English stays for anything that can't translate

    def test_sign_in_emails_use_the_language_the_page_asked_in_then_the_saved_one(self):
        self.request("POST", "/api/auth/link", {"email": "uusi@example.test", "name": "Aino Esimerkki", "language": "fi"},
                     headers={"Cookie": ""})
        mail = server.mailer.OUTBOX[-1]
        self.assertEqual(mail["subject"], "Luo Jobpult-tili")
        self.assertIn("Avaa tämä linkki", mail["text"])
        db.set_display_preferences(1, language="en")
        self.request("POST", "/api/auth/link", {"email": "admin@example.test", "language": "fi"}, headers={"Cookie": ""})
        self.assertEqual(server.mailer.OUTBOX[-1]["subject"], "Your Jobpult sign-in link")      # the saved choice wins

    def test_the_calendar_file_is_in_the_members_language(self):
        soon = (date.today() + timedelta(days=5)).isoformat()
        job = {"source": "Valtiolle", "external_id": "c1", "url": "https://example.test/c1", "title": "Kesätyöntekijä",
               "company": "Esimerkki Oy", "location": "Helsinki", "posted": "2026-11-01", "category": "", "description": "x"}
        db.upsert_scraped(job, db.start_check(1), fields=["it"], meta={"deadline": soon})
        job_id = next(j["id"] for j in db.list_jobs() if j["external_id"] == "c1")
        db.set_status(job_id, "Saved", {}, 1)
        db.set_display_preferences(1, language="fi")
        status, body = self.request("GET", "/api/calendar.ics")
        text = body.decode("utf-8")
        self.assertIn("SUMMARY:Haku päättyy: Kesätyöntekijä – Esimerkki Oy", text)
        self.assertIn("Tila: Tallennettu", text)
        self.assertIn("Deadline:", ics.build([{"status": "Saved", "title": "Job", "company": "", "deadline": soon,
                                              "job_id": 1, "id": 1, "cv_role": "", "url": "", "next_action_date": "",
                                              "next_action": "", "notes": ""}]).decode())


if __name__ == "__main__":
    unittest.main()
