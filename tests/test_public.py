import json
import re
import unittest
from datetime import date, timedelta
from html import unescape
from unittest.mock import patch
from xml.etree import ElementTree

import db
import public
import scraper
import test_server     # the module, not the class: a test class imported here would run its tests twice

LATER = (date.today() + timedelta(days=20)).isoformat()


class PublicPageTests(unittest.TestCase):
    setUp_server = test_server.JobApiTests.setUp
    stop_server = test_server.JobApiTests.stop_server
    request = test_server.JobApiTests.request

    def setUp(self):
        self.setUp_server()
        # The default is off; indexing also needs a complete privacy notice
        for name, value in (("PUBLIC_INDEXING", True), ("PRIVACY_CONTROLLER", "Example Controller Oy (1234567-8)"),
                            ("PRIVACY_CONTACT", "privacy@example.test"), ("HOSTING", "Example Cloud, EU")):
            setting = patch.object(public.config, name, value)
            setting.start()
            self.addCleanup(setting.stop)
        self.check = db.start_check(1)
        self.ids = {}
        long_text = "Hoitotyötä sisätautiosastolla. " * 60
        self.add("Kuntarekry", "nurse", "Sairaanhoitaja", "Kuopion kaupunki", "Kuopio",
                 long_text + "Edellytämme sujuvaa suomen kielen taitoa. Palkka 3 100 €/kk.")
        self.add("Valtiolle", "dev", "Junior Software Developer", "Esimerkkivirasto", "Helsinki",
                 "Finnish is not required. Hybrid work. Permanent, full-time.")
        self.add("Valtiolle", "summer", "Kesätyöntekijä, kirjasto", "Helsingin kaupunki", "Helsinki", "Kesätyö.")
        self.add("Valtiolle", "closed", "Kirjanpitäjä", "Verovirasto", "Helsinki", "Taloushallinto.")
        self.add("Työmarkkinatori", "tmt", "Lähihoitaja", "Hyvinvointialue", "Tampere", "Hoitotyö.")
        self.add("Stora Enso", "off", "Myyntiassistentti", "Stora Enso", "Helsinki", "Switched-off source.")
        with db.connect() as conn:
            conn.execute("UPDATE jobs SET listing_status='expired' WHERE external_id='closed'")
            conn.execute("UPDATE jobs SET contact_name='Maija Rekrytoija', contact_phone='040 123 4567' WHERE external_id='nurse'")
        # Not public: a member's own saved job, a job a member shared, the administrator's own job type
        self.ids["private"] = db.add_manual({"source": "Saved", "external_id": "private-1-x", "title": "Oma tallennettu työ",
                                             "private": True}, 1, field_ids=["it"])
        self.ids["community"] = db.add_manual({"source": "Community", "external_id": "c1", "title": "Jaettu ilmoitus",
                                               "location": "Helsinki"}, 1, field_ids=["it"])
        self.ids["unlisted"] = db.add_manual({"source": "Unlisted source", "external_id": "p1", "title": "Asentaja",
                                              "category": "Industrial"}, 1)
        self.ids["employer"] = db.add_manual({"source": "Employer", "external_id": "employer-1", "title": "Barista </script><b>x</b>",
                                              "company": "Esimerkki Café Oy", "location": "Turku", "deadline": LATER,
                                              "ad_text": "Full employer text. " * 80, "url": "https://example.test/apply"},
                                             1, field_ids=["hospitality"], meta={"municipality_code": "853", "region_code": "02",
                                                                                 "employment_types": ["part_time"]})

    def add(self, source, external_id, title, company, location, text):
        job = {"source": source, "external_id": external_id, "url": f"https://example.test/{external_id}", "title": title,
               "company": company, "location": location, "posted": "2026-11-20", "category": "", "description": text}
        db.upsert_scraped(job, self.check, fields=scraper.classify_job(job) or ["business"], meta=scraper.job_meta(job))
        self.ids[external_id] = next(j["id"] for j in db.list_jobs() if j["external_id"] == external_id)

    def get(self, path):
        status, body, headers = self.request("GET", path, headers={"Cookie": ""}, include_headers=True)
        return status, body.decode("utf-8") if isinstance(body, bytes) else body, headers

    def test_unknown_addresses_get_the_not_found_page_and_missing_assets_stay_plain(self):
        for path, headline in (("/no-such-page", "This page isn’t hiring."), ("/old/page.html", "This page isn’t hiring."),
                               ("/jobs/town/nowhere", "This page isn’t hiring."),
                               ("/job/999999-gone", "This job has left the board.")):
            status, body, headers = self.get(path)
            self.assertEqual(status, 404, path)
            self.assertIn(headline, body, path)
            self.assertIn('<meta name="robots" content="noindex, follow">', body, path)
            self.assertIn('class="not-found-search" role="search" action="/jobs"', body, path)
            self.assertIn("noindex", headers.get("X-Robots-Tag", ""), path)
        for path in ("/missing.js", "/static/nothing.png"):
            status, body, headers = self.get(path)
            self.assertEqual((status, body), (404, "Not found"), path)

    def test_pages_carry_the_jobpult_name_mark_and_icons(self):
        _, body, _ = self.get("/jobs")
        self.assertIn('<span>jobpult</span>', body)                       # the wordmark is lowercase
        self.assertIn('src="/static/brand/jobpult-mark.svg" width="36" height="36"', body)
        self.assertIn('rel="manifest" href="/static/manifest.webmanifest"', body)
        self.assertIn('<meta property="og:site_name" content="Jobpult">', body)
        self.assertNotIn("JobDesk", body)
        for path, kind in (("/favicon.ico", "image/x-icon"), ("/apple-touch-icon.png", "image/png"),
                           ("/static/manifest.webmanifest", "application/manifest+json"),
                           ("/static/brand/jobpult-mark.svg", "image/svg+xml; charset=utf-8")):
            status, raw, headers = self.request("GET", path, headers={"Cookie": ""}, include_headers=True)
            self.assertEqual((status, headers["Content-Type"]), (200, kind), path)
        _, privacy, _ = self.get("/privacy")
        self.assertIn("Jobpult (formerly JobDesk)", privacy)

    def test_public_pages_have_complete_https_social_metadata(self):
        paths = ("/jobs", "/privacy", "/employers.html", f"/job/{self.ids['dev']}")
        titles = []
        for path in paths:
            _, body, _ = self.get(path)
            self.assertRegex(body, r"<title>[^<]+</title>", path)
            titles.append(re.search(r"<title>([^<]+)</title>", body).group(1))
            description = unescape(re.search(r'<meta name="description" content="([^"]*)"', body).group(1))
            self.assertGreaterEqual(len(description), 120, path)
            self.assertLessEqual(len(description), 160, path)
            self.assertIn('<html lang="en">', body, path)
            canonical = re.search(r'<link rel="canonical" href="([^"]+)"', body).group(1)
            self.assertTrue(canonical.startswith("https://jobpult.duckdns.org/"), path)
            for key in ("og:type", "og:site_name", "og:locale", "og:title", "og:description",
                        "og:url", "og:image", "og:image:type", "og:image:width", "og:image:height", "og:image:alt",
                        "twitter:card", "twitter:title", "twitter:description", "twitter:image", "twitter:image:alt"):
                self.assertRegex(body, rf'(?:property|name)="{re.escape(key)}"', (path, key))
            image = re.search(r'<meta property="og:image" content="([^"]+)"', body).group(1)
            self.assertTrue(image.startswith("https://"), path)
            self.assertTrue(image.endswith("/static/brand/og-image.png"), path)
            self.assertIn('<meta property="og:image:width" content="1200">', body, path)
            self.assertIn('<meta property="og:image:height" content="630">', body, path)
            self.assertNotIn("localhost", image, path)
            self.assertNotIn("example.com", image, path)
        self.assertEqual(len(titles), len(set(titles)))

        status, image_body, headers = self.request("GET", "/static/brand/og-image.png", include_headers=True)
        self.assertEqual((status, headers["Content-Type"]), (200, "image/png"))
        self.assertTrue(image_body.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLess(len(image_body), 1_000_000)
        width = int.from_bytes(image_body[16:20], "big")
        height = int.from_bytes(image_body[20:24], "big")
        self.assertEqual((width, height), (1200, 630))
        for path, ctype in (("/favicon.ico", "image/x-icon"), ("/apple-touch-icon.png", "image/png")):
            status, _, headers = self.request("GET", path, include_headers=True)
            self.assertEqual((status, headers["Content-Type"]), (200, ctype), path)
        status, root_body, headers = self.request("GET", "/", include_headers=True)
        root_html = root_body.decode("utf-8")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "noindex, nofollow"))
        self.assertIn('<meta name="robots" content="noindex, nofollow">', root_html)
        self.assertIn('rel="icon" href="/apple-touch-icon.png" type="image/png"', root_html)
        self.assertIn('property="og:image" content="https://jobpult.duckdns.org/static/brand/og-image.png"', root_html)
        self.assertIn('property="og:image:width" content="1200"', root_html)
        self.assertIn('name="twitter:card" content="summary_large_image"', root_html)

    def test_jobs_landing_has_valid_site_and_application_json_ld(self):
        _, body, _ = self.get("/jobs")
        raw = re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S).group(1)
        data = json.loads(raw)
        self.assertEqual(data["@context"], "https://schema.org")
        self.assertEqual({item["@type"] for item in data["@graph"]}, {"Organization", "WebSite", "SoftwareApplication"})
        by_type = {item["@type"]: item for item in data["@graph"]}
        self.assertEqual(by_type["Organization"]["sameAs"], ["https://github.com/david-adegbola/jobdesk"])
        self.assertEqual(by_type["WebSite"]["potentialAction"]["@type"], "SearchAction")
        self.assertNotIn("localhost", raw)
        self.assertNotIn("example.com", raw)

    def test_breadcrumbs_and_dynamic_domain_and_tracking_param_stripping(self):
        # BreadcrumbList on sub-landing page and job detail page
        _, summer_body, _ = self.get("/jobs/summer")
        summer_ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', summer_body, re.S).group(1))
        self.assertEqual(summer_ld["@type"], "BreadcrumbList")
        self.assertEqual(summer_ld["itemListElement"][0]["name"], "Jobs")

        _, job_body, _ = self.get(f"/job/{self.ids['nurse']}-sairaanhoitaja")
        ld_blocks = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', job_body, re.S)]
        self.assertEqual([b["@type"] for b in ld_blocks], ["JobPosting", "BreadcrumbList"])
        self.assertEqual(ld_blocks[1]["itemListElement"][-1]["name"], "Sairaanhoitaja")

        # Tracking query params are stripped from canonical and og:url
        _, tracked_body, _ = self.get("/jobs?utm_source=linkedin&fbclid=abc123&gclid=xyz")
        self.assertIn('<link rel="canonical" href="https://jobpult.duckdns.org/jobs">', tracked_body)
        self.assertIn('<meta property="og:url" content="https://jobpult.duckdns.org/jobs">', tracked_body)

        # Custom HTTPS production domain propagates everywhere without default-domain or localhost leaks
        with patch.object(public.config, "PUBLIC_URL", "https://jobpult.com"):
            for path in ("/", "/jobs", "/employers.html", "/sitemap.xml", "/robots.txt"):
                _, body, _ = self.get(path)
                self.assertIn("https://jobpult.com", body, path)
                self.assertNotIn("jobpult.duckdns.org", body, path)
                self.assertNotIn("localhost", body, path)

    def test_social_image_overrides_accept_only_png_and_jpeg(self):
        body = public.layout("Preview · Jobpult", "A test description.", "", "/preview",
                             og_image="/static/preview.jpg")
        self.assertIn('property="og:image:type" content="image/jpeg"', body)
        self.assertIn('property="og:image" content="https://jobpult.duckdns.org/static/preview.jpg"', body)
        with self.assertRaises(ValueError):
            public.layout("Preview · Jobpult", "A test description.", "", "/preview",
                          og_image="/static/preview.svg")

    def test_only_open_shared_feed_and_employer_ads_are_public(self):
        status, body, headers = self.get("/jobs")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "index, follow"))
        for title in ("Sairaanhoitaja", "Junior Software Developer", "Kesätyöntekijä, kirjasto", "Barista"):
            self.assertIn(title, body)
        for title in ("Kirjanpitäjä", "Lähihoitaja", "Oma tallennettu työ", "Jaettu ilmoitus", "Asentaja", "Myyntiassistentti"):
            self.assertNotIn(title, body, title)
        for key in ("private", "community", "unlisted", "tmt", "off"):
            self.assertEqual(self.get(f"/job/{self.ids[key]}")[0], 404, key)
        sitemap = self.get("/sitemap.xml")[1]
        self.assertIn(f"/job/{self.ids['dev']}-junior-software-developer", sitemap)
        self.assertIn("https://jobpult.duckdns.org/privacy", sitemap)
        self.assertIn("https://jobpult.duckdns.org/employers.html", sitemap)
        self.assertNotIn("localhost", sitemap)
        self.assertNotIn("example.com", sitemap)
        ElementTree.fromstring(sitemap.encode("utf-8"))
        for key in ("private", "community", "unlisted", "tmt", "closed"):
            self.assertNotIn(f"/job/{self.ids[key]}-", sitemap, key)

    def test_no_contact_details_or_private_data_on_public_pages(self):
        for path in ("/jobs", "/jobs/town/kuopio", f"/job/{self.ids['nurse']}", "/sitemap.xml"):
            body = self.get(path)[1]
            for secret in ("Maija Rekrytoija", "040 123 4567", "admin@example.test", "private-1-x"):
                self.assertNotIn(secret, body, (path, secret))

    def test_job_pages_have_jobposting_data_and_link_to_the_original(self):
        status, body, headers = self.get(f"/job/{self.ids['nurse']}-sairaanhoitaja")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "index, follow"))
        data = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S).group(1))
        self.assertEqual((data["@type"], data["title"], data["hiringOrganization"]["name"]),
                         ("JobPosting", "Sairaanhoitaja", "Kuopion kaupunki"))
        self.assertEqual(data["jobLocation"]["address"]["addressLocality"], "Kuopio")
        self.assertEqual(data["baseSalary"]["value"], {"@type": "QuantitativeValue", "unitText": "MONTH", "value": 3100})
        self.assertIn('href="https://example.test/nurse"', body)
        self.assertIn("This is the start of the ad", body)          # feed ads are an excerpt
        self.assertLess(len(data["description"]), 800)
        # An employer's own ad is shown in full, and nothing in it can close the script element
        status, body, _ = self.get(f"/job/{self.ids['employer']}")
        script = re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S).group(1)
        self.assertEqual(body.replace(script, "").count("Full employer text."), 80)
        self.assertNotIn("</script><b>", script)
        self.assertEqual(json.loads(script)["title"], "Barista </script><b>x</b>")
        self.assertNotIn("<b>x</b>", body.replace(script, ""))

    def test_closed_jobs_say_so_and_are_not_indexed(self):
        status, body, headers = self.get(f"/job/{self.ids['closed']}")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "noindex, follow"))
        self.assertIn("This ad has closed", body)
        self.assertNotIn("application/ld+json", body)

    def test_landing_pages_filters_and_robots_rules(self):
        cases = {
            "/jobs/summer": ("Summer jobs in Finland", ["Kesätyöntekijä, kirjasto"]),
            "/jobs/town/kuopio": ("Jobs in Kuopio", ["Sairaanhoitaja"]),
            "/jobs/field/health": ("Healthcare: jobs in Finland", ["Sairaanhoitaja"]),
            "/jobs/no-finnish": ("Jobs in Finland where Finnish isn&#x27;t required", ["Junior Software Developer"]),
            "/jobs/region/uusimaa": ("Jobs in Uusimaa", ["Junior Software Developer", "Kesätyöntekijä, kirjasto"]),
        }
        for path, (h1, titles) in cases.items():
            status, body, headers = self.get(path)
            self.assertEqual((status, headers["X-Robots-Tag"]), (200, "index, follow"), path)
            self.assertIn(f"<h1>{h1}</h1>", body)
            self.assertEqual(sorted(re.findall(r'<h3><a href="/job/[^"]+"[^>]*>([^<]+)</a>', body)), sorted(titles), path)
            self.assertIn(f'rel="canonical" href="https://jobpult.duckdns.org{path}"', body)
        self.assertEqual(self.get("/jobs/town/nowhere")[0], 404)
        self.assertEqual(self.get("/jobs/colour/blue")[0], 404)
        status, _, headers = self.get("/jobs/field/law/town/utsjoki")      # exists, but nothing open: not indexed
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "noindex, follow"))
        status, body, headers = self.get("/jobs?q=nurse")                   # searches aren't indexed
        self.assertEqual(headers["X-Robots-Tag"], "noindex, follow")
        self.assertIn("Sairaanhoitaja", body)

    def test_paths_and_filters_round_trip(self):
        for path in ("/jobs", "/jobs/summer", "/jobs/field/it/level/internship/town/tampere/no-finnish",
                     "/jobs/field/social-care/region/north-karelia", "/jobs/type/part-time/remote"):
            self.assertEqual(public.path_for(public.filters_for_path(path)), path)

    def test_pages_load_nothing_from_other_sites(self):
        for path in ("/jobs", f"/job/{self.ids['dev']}", "/employers.html", "/"):
            body = self.get(path)[1]
            loads = re.findall(r'<link[^>]+rel="(?:stylesheet|preconnect|preload)"[^>]*href="(https?://[^"]+)"', body)
            loads += re.findall(r'<(?:script|img|iframe)[^>]+src="(https?://[^"]+)"', body)
            self.assertEqual(loads, [], path)
        status, font, headers = self.request("GET", "/static/fonts/instrument-sans-normal-400-latin.woff2",
                                             headers={"Cookie": ""}, include_headers=True)
        self.assertEqual((status, headers["Content-Type"]), (200, "font/woff2"))
        self.assertIn("immutable", headers["Cache-Control"])
        css = self.get("/static/fonts/fonts.css")[1]
        for name in re.findall(r"url\(([^)]+)\)", css):
            self.assertEqual(self.request("GET", f"/static/fonts/{name}", headers={"Cookie": ""})[0], 200, name)

    def test_headings_follow_in_order_and_finnish_text_is_marked_as_finnish(self):
        for path in ("/jobs", "/jobs/town/kuopio", f"/job/{self.ids['nurse']}"):
            body = self.get(path)[1]
            levels = [int(n) for n in re.findall(r"<h([1-6])\b", body)]
            self.assertEqual(levels[0], 1, path)
            for before, after in zip(levels, levels[1:]):
                self.assertLessEqual(after, before + 1, (path, levels))      # no skipped level
        self.assertIn('lang="fi">Sairaanhoitaja</a>', self.get("/jobs")[1])
        self.assertIn('<h1 lang="fi">Sairaanhoitaja</h1>', self.get(f"/job/{self.ids['nurse']}")[1])
        self.assertIn('>Junior Software Developer</a>', self.get("/jobs")[1])         # English: the page's own language

    def test_privacy_notice_follows_the_servers_settings(self):
        status, body, headers = self.get("/privacy")
        self.assertEqual((status, headers["X-Robots-Tag"]), (200, "index, follow"))
        self.assertIn("Example Controller Oy (1234567-8)", body)
        self.assertIn('href="mailto:privacy@example.test"', body)
        self.assertIn("no email or AI service is used", body)              # mock AI, log email in tests
        self.assertNotIn("privacy-missing", body)
        with patch.dict("os.environ", {"JOBDESK_EMAIL_BACKEND": "smtp", "JOBDESK_LLM_MODE": "live",
                                       "ANTHROPIC_API_KEY": "sk-ant-test"}), \
                patch.object(public.config, "EMAIL_PROVIDER", "Example Mail (EU)"):
            body = self.get("/privacy")[1]
        self.assertIn("Example Mail (EU)", body)
        self.assertIn("Anthropic", body)
        self.assertIn("/privacy", self.get("/jobs")[1])
        self.assertIn('href="/privacy"', self.get("/employers.html")[1])

    def test_without_who_is_responsible_the_notice_says_so_and_nothing_is_indexed(self):
        with patch.object(public.config, "PRIVACY_CONTACT", ""):
            status, body, headers = self.get("/privacy")
            self.assertIn("privacy-missing", body)
            self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
            self.assertEqual(self.get("/jobs")[2]["X-Robots-Tag"], "noindex, nofollow")   # even with the switch on
            robots = self.get("/robots.txt")[1]
            self.assertIn("Disallow: /\n", robots)
            self.assertIn("Sitemap: https://jobpult.duckdns.org/sitemap.xml", robots)

    def test_until_indexing_is_switched_on_nothing_is_indexed(self):
        with patch.object(public.config, "PUBLIC_INDEXING", False):
            for path in ("/jobs", "/jobs/summer", f"/job/{self.ids['dev']}", "/employers.html"):
                status, body, headers = self.get(path)
                self.assertEqual((status, headers["X-Robots-Tag"]), (200, "noindex, nofollow"), path)
                if path != "/employers.html":
                    self.assertIn('<meta name="robots" content="noindex, nofollow">', body)
            robots = self.get("/robots.txt")[1]
            self.assertIn("Disallow: /\n", robots)
            self.assertIn("Sitemap: https://jobpult.duckdns.org/sitemap.xml", robots)

    def test_the_rest_of_the_site_stays_out_of_search_engines(self):
        _, _, headers = self.request("GET", "/api/state", include_headers=True)
        self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(self.get("/")[2]["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(self.get("/employers.html")[2]["X-Robots-Tag"], "index, follow")
        # Social preview bots get indexable headers for link unfurling while search engines keep noindex
        status, bot_body, bot_headers = self.request("GET", "/", headers={"User-Agent": "LinkedInBot/1.0"}, include_headers=True)
        self.assertEqual((status, bot_headers["X-Robots-Tag"]), (200, "index, follow"))
        self.assertIn('<meta name="robots" content="index, follow">', bot_body.decode("utf-8"))
        self.assertEqual(self.request("GET", "/static/brand/og-image.png", include_headers=True)[2]["Cache-Control"],
                         "public, max-age=3600")
        robots = self.get("/robots.txt")[1]
        self.assertIn("User-agent: LinkedInBot\n", robots)
        self.assertIn("Allow: /\n", robots)
        self.assertIn("Disallow: /api/", robots)
        self.assertIn("Sitemap: https://jobpult.duckdns.org/sitemap.xml", robots)
        self.assertNotIn("localhost", robots)


if __name__ == "__main__":
    unittest.main()
