"""Where Jobpult finds things. Everything comes from environment variables (see .env.example);
the defaults suit a local checkout, and the server sets them in deploy/jobdesk.env and the
uncommitted /srv/jobdesk/private.env.

JOBDESK_DATA             folder for jobdesk.db (default: data/ in this repo, git-ignored)
JOBDESK_HOST              address to listen on (default 127.0.0.1; on the server Caddy sits in front)
JOBDESK_PORT              port (default 8765)
JOBDESK_SECURE_COOKIE     1 behind HTTPS so authentication cookies are sent only over TLS.
JOBDESK_DEFAULT_FIELDS    fields for members who haven't chosen any: "all" (default) or field ids
JOBDESK_ENABLE_SOURCES    job sources that are off in sources.json to read anyway, e.g. "uef" once the site has
                          given written permission (default: none)
JOBDESK_OPEN_SIGNUP       1 (default): anyone can create an account with their email; 0: invitation codes only
JOBDESK_PUBLIC_URL        the site's address, used in sign-in links (default http://localhost:8765)
JOBDESK_TWITTER_CREATOR   optional X/Twitter creator handle for public-page card metadata
JOBDESK_EMAIL_BACKEND     log (default, development), smtp or memory; see mailer.py
JOBDESK_AI_DAILY_LIMIT    AI checks per member per day on the Shortlist page (default 200)
"""

import os
from pathlib import Path

APP = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("JOBDESK_DATA") or APP / "data").resolve()
HOST = os.environ.get("JOBDESK_HOST", "127.0.0.1")
PORT = int(os.environ.get("JOBDESK_PORT", "8765"))
SECURE_COOKIE = os.environ.get("JOBDESK_SECURE_COOKIE", "0") == "1"

FIELDS_DIR = APP / "fields"                 # field profiles (forestry, IT, ...): JSON, see core/fields.py
SOURCES_FILE = APP / "sources.json"         # job sources, their fields and robots.txt/terms notes
TAXONOMY_DIR = APP / "taxonomy"             # career fields and roles (JSON, ISCO-08 based): see core/taxonomy.py
# Fields for members who haven't chosen any: "all" (default) or comma-separated field ids
DEFAULT_FIELDS = [f.strip() for f in os.environ.get("JOBDESK_DEFAULT_FIELDS", "all").split(",") if f.strip()]
# Job sources that are off in sources.json (their terms forbid automated reuse, or haven't been checked) and that
# this copy may read anyway, e.g. after written permission from the site: comma-separated source ids ("uef,metsakeskus")
ENABLE_SOURCES = {s.strip() for s in os.environ.get("JOBDESK_ENABLE_SOURCES", "").split(",") if s.strip()}
# Public pages: 1 lets search engines index them (default 0: the pages work, but every page says noindex and
# robots.txt disallows everything; turn on once the public privacy notice is published)
PUBLIC_INDEXING = os.environ.get("JOBDESK_PUBLIC_INDEXING", "0") == "1"
# The privacy notice (/privacy) names who is responsible; set these in /srv/jobdesk/private.env, never in the repo.
# Until the first three are set the page says so and the public pages are not indexed.
PRIVACY_CONTROLLER = os.environ.get("JOBDESK_PRIVACY_CONTROLLER", "").strip()   # name (and Y-tunnus) of who runs it
PRIVACY_CONTACT = os.environ.get("JOBDESK_PRIVACY_CONTACT", "").strip()         # email address for privacy questions
HOSTING = os.environ.get("JOBDESK_HOSTING", "").strip()                         # e.g. "Oracle Cloud, Frankfurt (EU)"
EMAIL_PROVIDER = os.environ.get("JOBDESK_EMAIL_PROVIDER", "").strip()           # e.g. "Brevo (Sendinblue SAS, France)"
# Public pages: 1 shows the reserved advert spaces (empty; no ad code is loaded until a consent tool is chosen)
AD_SLOTS = os.environ.get("JOBDESK_AD_SLOTS", "0") == "1"
# Sign-up: anyone with an email address (1, default), or invitation codes only (0, e.g. for a closed pilot)
OPEN_SIGNUP = os.environ.get("JOBDESK_OPEN_SIGNUP", "1") == "1"
# The address in sign-in links (no trailing slash), e.g. https://jobpult.com
PUBLIC_URL = os.environ.get("JOBDESK_PUBLIC_URL", "http://localhost:8765").rstrip("/")
TWITTER_CREATOR = os.environ.get("JOBDESK_TWITTER_CREATOR", "").strip()
# Pilot cost guard: AI checks per member per day on the Shortlist page
AI_DAILY_LIMIT = int(os.environ.get("JOBDESK_AI_DAILY_LIMIT", "200"))
# Optional fine-grained GitHub PAT (Contents: read-only) for the admin CV repository sync; never logged or exposed.
CV_GITHUB_TOKEN = os.environ.get("JOBDESK_CV_GITHUB_TOKEN", "").strip()
