"""Tests for features merged from the standalone CV repo into Jobpult:
- Master facts, explicit not_held guardrails, and cross-CV sync
- Bilingual CV pairing (fi-first / en-first) and combined PDF building
- One-page layout log diagnostics
- Unlisted noindex employer share links (/r/<token>)
- Optional EXIF-stripped profile photos (off by default)
"""

import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv_pdf
import db
from core import verify


def _minimal_jpeg_with_exif():
    # SOI + APP0 (JFIF) + APP1 (EXIF GPS payload) + SOS + dummy scan + EOI
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    exif_payload = b"Exif\x00\x00GPS_SECRET_COORDS"
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\xaa\xbb"
    return b"\xff\xd8" + app0 + app1 + sos + b"\xff\xd9"


def _minimal_png_with_exif():
    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + b"\x00\x00\x00\x00"
    ihdr = chunk(b"IHDR", b"\x00" * 13)
    exif = chunk(b"eXIf", b"SECRET_GPS_METADATA")
    text = chunk(b"tEXt", b"Author\x00Secret")
    idat = chunk(b"IDAT", b"\x08\xd7\x63\x00\x00\x00\x02\x00\x01")
    iend = chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + ihdr + exif + text + idat + iend


class NotHeldVerificationTests(unittest.TestCase):
    def test_not_held_blocks_claiming_unheld_items_but_allows_honest_negation(self):
        facts = [{"id": "exp-1", "section": "experience", "text": "Worked in warehouse logistics and safety."}]
        sentences = [
            {"text": "I hold a valid forklift card and worked in warehouse logistics.", "fact_ids": ["exp-1"]},
            {"text": "I don't have a forklift card yet, and I worked in warehouse logistics.", "fact_ids": ["exp-1"]},
            {"text": "I have a crane operator licence from warehouse logistics.", "fact_ids": ["exp-1"]},
        ]
        checked = verify.verify(sentences, facts, not_held=["forklift card", "crane operator licence"])
        self.assertEqual(checked[0]["status"], "unsupported")
        self.assertTrue(any("not-held" in r for r in checked[0]["reasons"]))
        self.assertEqual(checked[1]["status"], "supported")
        self.assertEqual(checked[2]["status"], "unsupported")
        self.assertTrue(any("not-held" in r for r in checked[2]["reasons"]))


class PhotoMetadataAndLayoutTests(unittest.TestCase):
    def test_jpeg_and_png_metadata_are_stripped(self):
        cleaned_jpg, ext = cv_pdf.strip_image_metadata(_minimal_jpeg_with_exif())
        self.assertEqual(ext, "jpg")
        self.assertTrue(cleaned_jpg.startswith(b"\xff\xd8"))
        self.assertNotIn(b"GPS_SECRET_COORDS", cleaned_jpg)

        cleaned_png, ext = cv_pdf.strip_image_metadata(_minimal_png_with_exif())
        self.assertEqual(ext, "png")
        self.assertNotIn(b"SECRET_GPS_METADATA", cleaned_png)
        self.assertNotIn(b"Author\x00Secret", cleaned_png)

    def test_rejects_non_image_and_oversized(self):
        with self.assertRaises(ValueError):
            cv_pdf.strip_image_metadata(b"not an image")
        with self.assertRaises(ValueError):
            cv_pdf.strip_image_metadata(b"\xff\xd8" + b"x" * (cv_pdf.MAX_PHOTO_BYTES + 1))

    def test_parse_latex_log_detects_pages_and_overfull(self):
        log = "Overfull \\hbox (12.3pt too wide) in paragraph at lines 40--42\nOutput written on cv.pdf (2 pages, 12345 bytes)."
        info = cv_pdf._parse_latex_log(log)
        self.assertEqual(info["pages"], 2)
        self.assertEqual(info["overfull_boxes"], 1)
        self.assertEqual(len(info["warnings"]), 2)


class DbCvMergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data_dir = Path(temp.name)
        for p in (patch.object(db, "DATA_DIR", self.data_dir), patch.object(db, "DB_FILE", self.data_dir / "jobdesk.db")):
            p.start()
            self.addCleanup(p.stop)
        db.init()
        with db.connect() as conn:
            self.u1 = conn.execute(
                "INSERT INTO users (name, email, is_active, created_at) VALUES ('Aino', 'aino@test.fi', 1, '2026-01-01')"
            ).lastrowid
            self.u2 = conn.execute(
                "INSERT INTO users (name, email, is_active, created_at) VALUES ('Matti', 'matti@test.fi', 1, '2026-01-01')"
            ).lastrowid

    def test_master_facts_sync_updates_only_owners_cvs(self):
        c1 = db.save_cv(self.u1, "Forest FI", "fi", {"full_name": "Aino", "phone": "111"})
        c2 = db.save_cv(self.u1, "Forest EN", "en", {"full_name": "Aino", "phone": "222"})
        other = db.save_cv(self.u2, "Other", "en", {"full_name": "Matti", "phone": "999"})

        updated = db.sync_master_facts_to_cvs(self.u1, {"phone": "+358 40 1234567", "location": "Joensuu, Finland"})
        self.assertEqual(updated, 2)
        self.assertEqual(db.get_cv(c1, self.u1)["content"]["phone"], "+358 40 1234567")
        self.assertEqual(db.get_cv(c2, self.u1)["content"]["location"], "Joensuu, Finland")
        self.assertEqual(db.get_cv(other, self.u2)["content"]["phone"], "999")

    def test_bilingual_pair_and_share_token_lifecycle(self):
        fi_id = db.save_cv(self.u1, "Varastotyöntekijä", "fi", {"full_name": "Aino", "target_role": "Varastotyöntekijä"})
        en_id = db.save_cv(self.u1, "Warehouse Worker", "en", {"full_name": "Aino", "target_role": "Warehouse Worker"})
        en2_id = db.save_cv(self.u1, "Another EN", "en", {"full_name": "Aino"})

        with self.assertRaises(ValueError):
            db.set_cv_pair(self.u1, en_id, en2_id, "en-first")

        paired = db.set_cv_pair(self.u1, fi_id, en_id, "fi-first")
        self.assertEqual(paired["pair_id"], en_id)
        self.assertEqual(paired["language_order"], "fi-first")
        self.assertEqual(paired["versions"], {"fi": fi_id, "en": en_id})
        self.assertEqual(db.get_cv(en_id, self.u1)["pair_id"], fi_id)

        token = db.set_cv_share(self.u1, fi_id, True)
        self.assertGreaterEqual(len(token), 16)
        found_cv, found_twin = db.get_cv_by_share_token(token)
        self.assertEqual(found_cv["id"], fi_id)
        self.assertEqual(found_twin["id"], en_id)

        self.assertEqual(db.set_cv_share(self.u1, fi_id, False), "")
        self.assertEqual(db.get_cv_by_share_token(token), (None, None))

        db.set_cv_pair(self.u1, fi_id, None)
        self.assertIsNone(db.get_cv(fi_id, self.u1)["pair_id"])
        self.assertIsNone(db.get_cv(en_id, self.u1)["pair_id"])

    def test_build_combined_orders_languages_correctly(self):
        fi_id = db.save_cv(self.u1, "Varasto", "fi", {"full_name": "Aino Mäkelä", "target_role": "Varastotyöntekijä"})
        en_id = db.save_cv(self.u1, "Warehouse", "en", {"full_name": "Aino Mäkelä", "target_role": "Warehouse Worker"})
        db.set_cv_pair(self.u1, fi_id, en_id, "en-first")
        fi_cv = db.get_cv(fi_id, self.u1)
        en_cv = db.get_cv(en_id, self.u1)

        seen_order = []

        def fake_build(item, user_id, pdflatex=None):
            seen_order.append(item["language"])
            return f"%PDF-1.5 {item['language']}".encode()

        with patch.object(cv_pdf, "build", side_effect=fake_build), \
             patch.object(cv_pdf, "merge_pdfs", side_effect=lambda parts, pdfunite=None: b"|".join(parts)):
            merged, filename = cv_pdf.build_combined(fi_cv, en_cv, self.u1)
        self.assertEqual(seen_order, ["en", "fi"])
        self.assertEqual(merged, b"%PDF-1.5 en|%PDF-1.5 fi")
        self.assertEqual(filename, "Aino-Makela-CV-Warehouse-Worker.pdf")


if __name__ == "__main__":
    unittest.main()
