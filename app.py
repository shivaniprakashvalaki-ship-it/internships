import json
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))


def _load_env_file():
    """Tiny .env reader (no extra dependency). Real environment variables always win."""
    try:
        with open(os.path.join(BASE, ".env"), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip("'\""))
    except OSError:
        pass


_load_env_file()
DEBUG = os.environ.get("APP_DEBUG", "0") == "1"
ON_VERCEL = bool(os.environ.get("VERCEL"))
# Vercel's filesystem is read-only except /tmp (which is per-instance and temporary).
DB_PATH = os.environ.get("DB_PATH", "/tmp/careerconnect.db" if ON_VERCEL else os.path.join(BASE, "careerconnect.db"))
IST = timezone(timedelta(hours=5, minutes=30))

# Supabase Storage (resume files). Environment variables override these defaults.
# The publishable key is designed to be public, but it only works if the storage policies in
# supabase_setup.sql exist. NEVER put a secret / service_role key in source code - use the env var for that.
SUPABASE_URL = (os.environ.get("SUPABASE_URL") or "https://tuvztdebiimhzakkinue.supabase.co").strip().rstrip("/")
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY") or "sb_publishable_N7pRz3zpVmDQZy2e64MnZw_3f1ihiai").strip()
SUPABASE_BUCKET = (os.environ.get("SUPABASE_BUCKET") or "resumes").strip()
_ref = re.match(r"^https://([a-z0-9]+)\.supabase\.co$", SUPABASE_URL)
SUPABASE_REF = _ref.group(1) if _ref else ""
_dash = "https://supabase.com/dashboard/project/" + SUPABASE_REF if SUPABASE_REF else "https://supabase.com/dashboard"
SB = {
    "url": SUPABASE_URL, "ref": SUPABASE_REF, "bucket": SUPABASE_BUCKET,
    "key_kind": ("publishable" if SUPABASE_KEY.startswith("sb_publishable_") else "secret" if SUPABASE_KEY.startswith("sb_secret_")
                 else "legacy-jwt" if SUPABASE_KEY.startswith("eyJ") else "unknown"),
    "links": {
        "Project dashboard": _dash,
        "SQL editor": _dash + "/sql/new",
        "Storage bucket": _dash + "/storage/buckets/" + urllib.parse.quote(SUPABASE_BUCKET, safe=""),
        "Storage policies": _dash + "/storage/policies",
        "API keys": _dash + "/settings/api-keys",
    },
}
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "").strip()
MAX_RESUME = 2 * 1024 * 1024
RESUME_RE = re.compile(r"^u\d+-[0-9a-f]{24}\.pdf$")

SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "dev-only-insecure-key"
    else:
        raise RuntimeError("SECRET_KEY environment variable is missing. Add it in your host's Environment Variables settings, then redeploy.")
elif not DEBUG and (SECRET_KEY in ("change-me", "dev-only-insecure-key") or len(SECRET_KEY) < 16):
    raise RuntimeError("SECRET_KEY is a placeholder or too short (needs 16+ random characters). Anyone could forge login cookies with it.")

app = Flask(__name__, template_folder=BASE, static_folder=None)
if os.environ.get("TRUST_PROXY", "0" if DEBUG else "1") == "1":  # Render/Vercel sit behind exactly one proxy
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=not DEBUG,
    MAX_CONTENT_LENGTH=3 * 1024 * 1024,
)

KINDS = {"internship": "Internship", "job": "Entry-level job"}
MODES = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}
DEGREES = ["BCA", "MCA", "BSc", "MSc", "BCom", "BA", "BE/BTech", "MBA", "Other"]
APP_STATUS = {"applied": "Applied", "under_review": "Under review", "shortlisted": "Shortlisted",
              "interview": "Interview", "selected": "Selected", "rejected": "Rejected", "withdrawn": "Withdrawn"}
RECRUITER_STATUS = ["under_review", "shortlisted", "interview", "selected", "rejected"]
CAREER_GUIDE = [
    ("Python Developer", "Python, SQL, Django or Flask, Git", "Build 2-3 small projects (a CRUD app, a scraper, an API) and put them on GitHub."),
    ("Web Developer", "HTML, CSS, JavaScript, Bootstrap, Git", "Clone 3 real websites, then build one original project and deploy it."),
    ("Data Analyst", "Excel, SQL, Python, Power BI", "Analyse a public dataset end to end and publish the notebook and a dashboard."),
    ("Java Developer", "Core Java, OOP, SQL, Spring basics", "Practise data structures daily and build a small Spring Boot application."),
    ("Digital Marketing", "SEO, Google Analytics, Content Marketing, Canva", "Run a small real campaign (a blog or page) and keep the numbers as proof."),
    ("UI/UX Design", "Figma, Wireframing, User Research", "Redesign one existing app and document your reasoning in a case study."),
    ("QA / Testing", "Manual Testing, Selenium, SQL, Bug Reporting", "Write test cases for a real website and report genuine bugs."),
    ("Accounts / Finance", "Tally, Excel, GST basics, Accounting", "Finish a Tally certification and practise month-end reconciliations."),
]
STATUS_COLOR = {"applied": "secondary", "under_review": "info", "shortlisted": "primary", "interview": "warning",
                "selected": "success", "rejected": "danger", "withdrawn": "dark"}
LISTING_COLOR = {"pending": "warning", "approved": "success", "rejected": "danger", "closed": "secondary"}
app.jinja_env.globals.update(CAREER_GUIDE=CAREER_GUIDE, KINDS=KINDS, MODES=MODES, APP_STATUS=APP_STATUS, SB=SB,
                             STATUS_COLOR=STATUS_COLOR, LISTING_COLOR=LISTING_COLOR, CONTACT_EMAIL=CONTACT_EMAIL)


@app.template_filter("days_left")
def days_left(deadline):
    try:
        d = (date.fromisoformat(deadline) - datetime.now(IST).date()).days
    except (ValueError, TypeError):
        return ""
    return "Closed" if d < 0 else "Last day" if d == 0 else "1 day left" if d == 1 else "%d days left" % d


@app.template_filter("urgent")
def urgent(deadline):
    try:
        return (date.fromisoformat(deadline) - datetime.now(IST).date()).days <= 3
    except (ValueError, TypeError):
        return False


@app.template_filter("initials")
def initials(name):
    words = re.sub(r"^Sample\s*-\s*", "", name or "").split()
    return "".join(w[0] for w in words[:2]).upper() or "?"


@app.template_filter("hue")
def hue(name):
    return sum(ord(ch) for ch in (name or "")) % 360

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL,
  password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('student','recruiter','admin')),
  active INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS student_profiles(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  phone TEXT DEFAULT '', college TEXT DEFAULT '', degree TEXT DEFAULT '', grad_year INTEGER,
  skills TEXT DEFAULT '', experience TEXT NOT NULL DEFAULT 'fresher', location TEXT DEFAULT '', interests TEXT DEFAULT '', resume_path TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, website TEXT DEFAULT '', description TEXT DEFAULT '', verified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS opportunities(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, skills TEXT DEFAULT '', degrees TEXT DEFAULT '',
  fresher_only INTEGER NOT NULL DEFAULT 1, location TEXT DEFAULT '', work_mode TEXT NOT NULL, stipend TEXT DEFAULT '',
  duration TEXT DEFAULT '', deadline TEXT NOT NULL, apply_url TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','closed')),
  created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, is_sample INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS applications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'applied', created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(student_id, opportunity_id));
CREATE TABLE IF NOT EXISTS status_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  status TEXT NOT NULL, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS saved(
  student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
  PRIMARY KEY(student_id, opportunity_id));
CREATE TABLE IF NOT EXISTS admin_actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id INTEGER NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,
  at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""


# ---------------- database helpers ----------------
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    d = g.pop("db", None)
    if d is not None:
        d.close()


def q(sql, args=(), one=False):
    rows = db().execute(sql, args).fetchall()
    if one:
        return rows[0] if rows else None
    return rows


def run(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur


def init_db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("PRAGMA table_info(student_profiles)")]
    if "resume_path" not in cols:  # upgrade databases created before resume support
        con.execute("ALTER TABLE student_profiles ADD COLUMN resume_path TEXT DEFAULT ''")
    email, pw = os.environ.get("ADMIN_EMAIL", "").strip(), os.environ.get("ADMIN_PASSWORD", "")
    if email and len(pw) >= 8:
        if pw == "ChangeMe#123" and not DEBUG:
            import sys
            print("WARNING: ADMIN_PASSWORD is the public example password; admin account NOT created. Set a real one.", file=sys.stderr)
        else:
            con.execute("INSERT OR IGNORE INTO users(email,name,password_hash,role) VALUES(?,?,?,'admin')",
                        (email, "Administrator", generate_password_hash(pw)))
    cols = [r[1] for r in con.execute("PRAGMA table_info(opportunities)")]
    if "is_sample" not in cols:
        con.execute("ALTER TABLE opportunities ADD COLUMN is_sample INTEGER NOT NULL DEFAULT 0")
    con.commit()
    if os.environ.get("SEED_DEMO", "1") != "0":
        seed_demo(con)
    con.commit()
    con.close()


SAMPLE_COMPANIES = [
    ("Sample - Nimbus Software", "Product engineering team building SaaS tools. (Sample company for demonstration.)"),
    ("Sample - BrightPixel Studio", "Design and web agency. (Sample company for demonstration.)"),
    ("Sample - DataLeaf Analytics", "Analytics consultancy. (Sample company for demonstration.)"),
    ("Sample - GrowthRoots Media", "Digital marketing and content agency. (Sample company for demonstration.)"),
    ("Sample - Ledgerline Services", "Accounting and business services firm. (Sample company for demonstration.)"),
]
# (company index, kind, title, skills, degrees, location, mode, stipend, duration, days_to_deadline, description)
SAMPLE_LISTINGS = [
    (0, "internship", "Python Developer Intern", "Python, SQL, Git", "BCA, MCA, BE/BTech, BSc", "Bengaluru", "hybrid", "15000/month", "3 months", 30,
     "Work with our backend team on REST APIs and automation scripts. You will write clean Python, review code with a mentor and ship real features."),
    (0, "job", "Junior Software Engineer", "Java, SQL, OOP", "BE/BTech, MCA, BCA", "Hyderabad", "onsite", "3.6 LPA", "", 45,
     "Entry-level role on a product team. Training is provided; strong fundamentals in Java and databases matter more than tools."),
    (1, "internship", "Web Development Intern", "HTML, CSS, JavaScript, Bootstrap", "BCA, BSc, BE/BTech, MCA", "Remote", "remote", "8000/month", "2 months", 25,
     "Build responsive pages from design files and fix front-end issues on live client sites."),
    (1, "internship", "UI/UX Design Intern", "Figma, Wireframing", "BA, BCA, BSc, Other", "Pune", "hybrid", "10000/month", "3 months", 40,
     "Create wireframes and prototypes and run quick usability tests with the design lead."),
    (2, "internship", "Data Analyst Intern", "Excel, SQL, Python", "BSc, BCom, BCA, MCA, MSc", "Chennai", "remote", "12000/month", "3 months", 35,
     "Clean datasets, build dashboards and present weekly findings to the analytics team."),
    (2, "job", "Junior Data Analyst", "Excel, SQL, Power BI", "BSc, BCom, BCA, MCA, MBA", "Bengaluru", "onsite", "3.2 LPA", "", 60,
     "Support client reporting. Freshers with a portfolio of 2 analysis projects are preferred."),
    (3, "internship", "Digital Marketing Intern", "SEO, Google Analytics, Content Marketing", "BCom, BA, MBA, BCA, Other", "Remote", "remote", "6000/month", "2 months", 20,
     "Plan and publish social and blog content, track traffic and report what worked."),
    (3, "internship", "Content Writing Intern", "Content Writing, SEO", "BA, BCom, MBA, Other", "Remote", "remote", "Unpaid", "1 month", 15,
     "Write blog posts and product descriptions. Strong English is mandatory; samples are welcome."),
    (4, "job", "Accounts Trainee", "Tally, Excel, Accounting", "BCom, MBA", "Mysuru", "onsite", "2.4 LPA", "", 50,
     "Assist with bookkeeping, GST filings and month-end reconciliations."),
    (4, "internship", "HR Operations Intern", "Communication, Excel", "MBA, BA, BCom, Other", "Bengaluru", "onsite", "7000/month", "2 months", 28,
     "Help with screening, scheduling interviews and maintaining employee records."),
]


def seed_demo(con):
    """One-time sample data so a fresh deployment is not an empty shell. Every sample is labelled as such in the UI
    and cannot receive applications. Disable with SEED_DEMO=0."""
    if con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]:
        return
    ids = []
    for i, (name, desc) in enumerate(SAMPLE_COMPANIES):
        con.execute("INSERT OR IGNORE INTO users(email,name,password_hash,role) VALUES(?,?,?,'recruiter')",
                    ("sample%d@sample.invalid" % i, name, generate_password_hash(secrets.token_urlsafe(32))))
        uid = con.execute("SELECT id FROM users WHERE email=?", ("sample%d@sample.invalid" % i,)).fetchone()[0]
        con.execute("INSERT OR IGNORE INTO companies(owner_id,name,description,verified) VALUES(?,?,?,1)", (uid, name, desc))
        ids.append(con.execute("SELECT id FROM companies WHERE owner_id=?", (uid,)).fetchone()[0])
    base = datetime.now(IST).date()
    for ci, kind, title, skills, degs, loc, mode, stipend, dur, days, desc in SAMPLE_LISTINGS:
        con.execute("INSERT INTO opportunities(company_id,kind,title,description,skills,degrees,fresher_only,location,work_mode,stipend,duration,"
                    "deadline,status,is_sample) VALUES(?,?,?,?,?,?,1,?,?,?,?,?,'approved',1)",
                    (ids[ci], kind, title, desc, skills, degs, loc, mode, stipend, dur, (base + timedelta(days=days)).isoformat()))


init_db()


def today():
    return datetime.now(IST).date().isoformat()  # server time, never client time (BR-07)


def is_uint(text):
    """ASCII digits only, bounded length. str.isdigit() alone accepts '\u00b2' and then int() crashes."""
    return bool(text) and text.isascii() and text.isdigit() and len(text) <= 9


_last_refresh = 0.0


def refresh_samples():
    """Sample listings would silently expire and leave an empty homepage, so roll their deadlines forward (hourly)."""
    global _last_refresh
    now = time.time()
    if now - _last_refresh < 3600:
        return
    _last_refresh = now
    if os.environ.get("SEED_DEMO", "1") != "0":
        run("UPDATE opportunities SET deadline=? WHERE is_sample=1 AND deadline<?",
            ((datetime.now(IST).date() + timedelta(days=30)).isoformat(), today()))


def get_profile():
    sql = "SELECT * FROM student_profiles WHERE user_id=?"
    p = q(sql, (g.user["id"],), True)
    if not p:  # a half-created account must not 500 forever
        run("INSERT OR IGNORE INTO student_profiles(user_id) VALUES(?)", (g.user["id"],))
        p = q(sql, (g.user["id"],), True)
    return p


PUBLIC_SQL = ("SELECT o.*, c.name AS company_name, c.website AS company_website, c.description AS company_desc "
              "FROM opportunities o JOIN companies c ON c.id=o.company_id JOIN users u ON u.id=c.owner_id "
              "WHERE o.status='approved' AND o.deadline>=? AND c.verified=1 AND u.active=1")


def public_one(pk):
    return q(PUBLIC_SQL + " AND o.id=?", (today(), pk), True)


def sb_request(method, path, data=None, content_type=None):
    """Minimal Supabase Storage REST call. Returns (http_status, body_bytes); status 0 = network failure."""
    headers = {"apikey": SUPABASE_KEY}
    if SUPABASE_KEY.startswith("eyJ"):  # legacy JWT keys also go in Authorization; sb_* keys must not
        headers["Authorization"] = "Bearer " + SUPABASE_KEY
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(SUPABASE_URL + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def sb_check():
    """Admin diagnostics: returns [(label, ok, detail)] so a broken Supabase setup is visible instead of a vague upload error."""
    hints = {0: "network error / project URL wrong or project paused", 400: "bad request", 401: "key rejected",
             403: "blocked by storage policy (run supabase_setup.sql)", 404: "bucket not found (run supabase_setup.sql)"}
    out = []
    st, _ = sb_request("GET", "/auth/v1/health")
    out.append(("Project reachable", st == 200, "HTTP %s%s" % (st, "" if st == 200 else " - " + hints.get(st, "unexpected"))))
    body = json.dumps({"prefix": "", "limit": 1}).encode()
    st, _ = sb_request("POST", "/storage/v1/object/list/" + urllib.parse.quote(SUPABASE_BUCKET, safe=""), body, "application/json")
    out.append(("Bucket '%s' readable" % SUPABASE_BUCKET, st == 200, "HTTP %s%s" % (st, "" if st == 200 else " - " + hints.get(st, "unexpected"))))
    return out


def sb_object_path(kind, name):
    return "/storage/v1/object/%s%s/%s" % (kind, urllib.parse.quote(SUPABASE_BUCKET, safe=""), urllib.parse.quote(name, safe=""))


def serve_resume(name):
    if not name or not RESUME_RE.match(name):
        abort(404)
    status, body = sb_request("GET", sb_object_path("authenticated/", name))
    if status != 200:
        abort(502)
    return Response(body, mimetype="application/pdf", headers={
        "Content-Disposition": 'inline; filename="resume.pdf"', "Cache-Control": "private, no-store"})


def csv_set(text):
    return {s.strip().lower() for s in (text or "").split(",") if s.strip()}


def match(o, p):
    req, have, degs = csv_set(o["skills"]), csv_set(p["skills"]), csv_set(o["degrees"])
    s = len(req & have) / len(req) if req else 1.0
    e = 1.0 if (not degs or (p["degree"] or "").lower() in degs) else 0.0
    x = 0.0 if (o["fresher_only"] and p["experience"] != "fresher") else 1.0
    loc = (p["location"] or "").strip().lower()
    l = 1.0 if (o["work_mode"] == "remote" or not loc or loc in (o["location"] or "").lower()) else 0.0
    return {"score": round(100 * (0.40 * s + 0.30 * e + 0.15 * x + 0.15 * l)), "eligible": e == 1.0 and x == 1.0,
            "edu_ok": e == 1.0, "exp_ok": x == 1.0, "missing": sorted(req - have)}


# ---------------- security: sessions, CSRF, roles, throttling ----------------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.before_request
def load_user():
    g.user = None
    refresh_samples()
    uid = session.get("uid")
    if uid:
        u = q("SELECT * FROM users WHERE id=?", (uid,), True)
        if u and u["active"]:
            g.user = u
        else:
            session.clear()  # suspended/deleted users lose access immediately (BR-14)
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
            abort(400)


@app.context_processor
def inject():
    return {"user": g.get("user"), "csrf": csrf_token, "year": datetime.now(IST).year}


@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    if resp.mimetype == "text/html":  # not on the PDF route: Chrome's PDF viewer and strict CSP do not mix well
        resp.headers["Content-Security-Policy"] = CSP
    if request.is_secure:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if g.get("user"):
        resp.headers.setdefault("Cache-Control", "private, no-cache")
    return resp


CSP = ("default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
       "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
       "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


def role_required(*roles):
    def deco(view):
        @wraps(view)
        def wrapper(*a, **kw):
            if not g.user:
                return redirect(url_for("login", next=request.path))
            if g.user["role"] not in roles:
                abort(403)
            return view(*a, **kw)
        return wrapper
    return deco


FAILS = {}


def throttled(key):
    now = time.time()
    FAILS[key] = [t for t in FAILS.get(key, []) if now - t < 600]
    return len(FAILS[key]) >= 5


def safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") and "\\" not in target else None


# ---------------- generic form parsing ----------------
def parse(fields, src, existing=None):
    vals, errs = {}, {}
    for f in fields:
        n = f["name"]
        t = f.get("type", "text")
        raw = src.get(n) or ""
        raw = raw[: f.get("max", 200)] if t == "password" else raw.strip()[: f.get("max", 200)]  # a stripped password can never log in
        if t == "checkbox":
            vals[n] = 1 if src.get(n) else 0
            continue
        if f.get("required") and not raw:
            errs[n] = "This field is required."
        elif raw and t == "select" and raw not in [c[0] for c in f["choices"]]:
            errs[n] = "Invalid choice."
        elif raw and t == "number":
            if not is_uint(raw) or not (f.get("min", 0) <= int(raw) <= f.get("maxv", 9999)):
                errs[n] = "Enter a valid number."
        elif raw and t == "date":
            try:
                date.fromisoformat(raw)
            except ValueError:
                errs[n] = "Enter a valid date."
        elif raw and t == "url" and not re.match(r"^https?://[^\s]+$", raw):
            errs[n] = "Enter a full URL starting with http:// or https://"
        elif raw and t == "email" and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", raw):
            errs[n] = "Enter a valid email."
        vals[n] = raw
    return vals, errs


def render_form(title, fields, vals, errs, button="Save", back=None):
    return render_template("form.html", title=title, fields=fields, vals=vals, errs=errs, button=button, back=back)


# ---------------- public ----------------
@app.route("/")
def home():
    sql, args = PUBLIC_SQL, [today()]
    qs = (request.args.get("q") or "").strip()[:100]
    if qs:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", qs) + "%"
        sql += " AND (o.title LIKE ? ESCAPE '\\' OR o.skills LIKE ? ESCAPE '\\' OR o.description LIKE ? ESCAPE '\\' OR c.name LIKE ? ESCAPE '\\')"
        args += [like] * 4
    if request.args.get("kind") in KINDS:
        sql += " AND o.kind=?"
        args.append(request.args["kind"])
    if request.args.get("mode") in MODES:
        sql += " AND o.work_mode=?"
        args.append(request.args["mode"])
    loc = (request.args.get("location") or "").strip()[:60]
    if loc:
        sql += " AND o.location LIKE ? ESCAPE '\\'"
        args.append("%" + re.sub(r"([\\%_])", r"\\\1", loc) + "%")
    total = q("SELECT COUNT(*) AS n FROM (" + sql + ")", args, True)["n"]
    page = max(1, int(request.args["page"])) if is_uint(request.args.get("page") or "") else 1
    pages = max(1, -(-total // 10))
    page = min(page, pages)
    rows = q(sql + " ORDER BY o.deadline, o.id DESC LIMIT 10 OFFSET ?", args + [(page - 1) * 10])
    params = {k: v for k, v in request.args.items() if k != "page" and v}
    stats = q("SELECT (SELECT COUNT(*) FROM opportunities o JOIN companies c ON c.id=o.company_id WHERE o.status='approved' AND o.deadline>=? AND c.verified=1) AS live, "
              "(SELECT COUNT(*) FROM companies WHERE verified=1) AS companies, (SELECT COUNT(*) FROM users WHERE role='student') AS students", (today(),), True)
    return render_template("opp_list.html", title="Latest opportunities" if not params else "Search results", items=[dict(r) for r in rows],
                           show_filters=True, page=page, pages=pages, params=params, show_hero=(not params and page == 1), stats=stats)


PAGES = {
    "about": ("About CareerConnect", [
        "CareerConnect connects students and freshers with internships and entry-level jobs from companies that an administrator has verified.",
        "Every listing shows the mandatory eligibility rules up front (degree, fresher-only) and a match score computed from the skills in your profile, so you can see where you stand before you apply.",
        "Recruiters register their company, wait for verification, and every new or edited listing is reviewed before it goes live. Listings marked Sample are demonstration data, not real vacancies.",
    ]),
    "privacy": ("Privacy policy", [
        "What we store: your name, email, a salted hash of your password, the profile details you enter (college, degree, skills, location, phone) and, if you upload one, your resume as a PDF.",
        "Who can see it: your profile and resume are visible only to recruiters of listings you have applied to, and to site administrators for moderation. Resume files are kept in private Supabase Storage and are served to you through this site.",
        "Cookies: we use one signed session cookie to keep you logged in. There is no advertising or analytics tracking.",
        "You can withdraw an application at any time. To have your account and resume deleted, contact the site administrator.",
    ]),
    "terms": ("Terms of use", [
        "Use CareerConnect honestly: provide accurate information and do not upload files you are not entitled to share.",
        "Recruiters must not post fake, misleading or fee-charging vacancies. Listings and accounts that break this rule are removed.",
        "CareerConnect does not guarantee interviews, offers or the accuracy of third-party listings. Always verify a company before sharing sensitive documents or paying anyone.",
        "Accounts may be suspended for abuse. These terms may change; continued use means you accept the current version.",
    ]),
}


@app.route("/<any(about,privacy,terms):slug>")
def page(slug):
    title, paras = PAGES[slug]
    return render_template("page.html", title=title, paras=paras)


@app.route("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /admin\nDisallow: /student/\nDisallow: /recruiter/\n", mimetype="text/plain")


@app.route("/healthz")
def healthz():
    try:
        q("SELECT 1")
    except sqlite3.Error:
        return Response("db error", status=503, mimetype="text/plain")
    return Response("ok", mimetype="text/plain")


ERRORS = {
    400: ("Request could not be verified", "Your session may have expired. Go back, refresh the page and try again."),
    403: ("Access denied", "Your account does not have permission to open this page."),
    404: ("Page not found", "The page you are looking for does not exist, or the listing has expired."),
    405: ("Method not allowed", "That action is not supported on this page."),
    500: ("Something went wrong", "An unexpected error occurred on our side. Please try again in a moment."),
    502: ("Storage unavailable", "We could not reach the file storage service. Please try again shortly."),
}


def error_page(e):
    code = getattr(e, "code", 500) or 500
    title, msg = ERRORS.get(code, ERRORS[500])
    return render_template("error.html", code=code, title=title, msg=msg), code


for _code in ERRORS:
    app.register_error_handler(_code, error_page)


@app.route("/career-guide")
def career_guide():
    return render_template("career_guide.html")


@app.route("/opportunity/<int:pk>")
def detail(pk):
    o = public_one(pk)
    if not o:
        abort(404)
    ctx = {"o": o}
    if g.user and g.user["role"] == "student":
        p = get_profile()
        ctx.update(is_student=True, m=match(o, p),
                   application=q("SELECT * FROM applications WHERE student_id=? AND opportunity_id=?", (g.user["id"], pk), True),
                   is_saved=bool(q("SELECT 1 FROM saved WHERE student_id=? AND opportunity_id=?", (g.user["id"], pk), True)))
    return render_template("opp_detail.html", **ctx)


# ---------------- auth ----------------
REG_FIELDS = [
    dict(name="name", label="Full name", required=True, max=100),
    dict(name="email", label="Email", type="email", required=True, max=150),
    dict(name="role", label="I am a", type="select", required=True, choices=[("student", "Student / fresher"), ("recruiter", "Recruiter")]),
    dict(name="company_name", label="Company name", max=150, help="Recruiters only"),
    dict(name="password", label="Password", type="password", required=True, max=128, help="At least 8 characters, not all digits"),
    dict(name="confirm", label="Confirm password", type="password", required=True, max=128),
]


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("dashboard"))
    vals, errs = {}, {}
    if request.method == "POST":
        vals, errs = parse(REG_FIELDS, request.form)
        if not errs.get("email") and q("SELECT 1 FROM users WHERE email=?", (vals["email"],), True):
            errs["email"] = "An account with this email already exists."
        if not errs.get("password") and (len(vals["password"]) < 8 or vals["password"].isdigit() or not vals["password"].strip()):
            errs["password"] = "Use at least 8 characters, not only digits."
        if not errs.get("confirm") and vals["password"] != vals["confirm"]:
            errs["confirm"] = "Passwords do not match."
        if vals.get("role") == "recruiter" and not vals.get("company_name"):
            errs["company_name"] = "Company name is required for recruiters."
        if not errs:
            con = db()
            try:  # one transaction: a user without a profile/company row must never exist
                uid = con.execute("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,?)",
                                  (vals["email"].lower(), vals["name"], generate_password_hash(vals["password"]), vals["role"])).lastrowid
                if vals["role"] == "student":
                    con.execute("INSERT INTO student_profiles(user_id) VALUES(?)", (uid,))
                else:
                    con.execute("INSERT INTO companies(owner_id,name) VALUES(?,?)", (uid, vals["company_name"]))
                con.commit()
            except sqlite3.IntegrityError:
                con.rollback()
                errs["email"] = "An account with this email already exists."
            else:
                session.clear()
                session["uid"] = uid
                flash("Welcome to CareerConnect!", "success")
                return redirect(url_for("dashboard"))
        vals.pop("password", None)
        vals.pop("confirm", None)
    return render_form("Create your account", REG_FIELDS, vals, errs, "Register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()[:150]
        key = (request.remote_addr, email)
        if throttled(key):
            flash("Too many failed attempts. Try again in 10 minutes.", "danger")
        else:
            u = q("SELECT * FROM users WHERE email=?", (email,), True)
            if u and u["active"] and check_password_hash(u["password_hash"], request.form.get("password") or ""):
                FAILS.pop(key, None)
                session.clear()
                session["uid"] = u["id"]
                return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
            FAILS.setdefault(key, []).append(time.time())
            flash("Invalid credentials, or the account is suspended.", "danger")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/dashboard")
@role_required("student", "recruiter", "admin")
def dashboard():
    return redirect(url_for({"student": "recommended", "recruiter": "listings", "admin": "admin_home"}[g.user["role"]]))


# ---------------- student ----------------
PROFILE_FIELDS = [
    dict(name="phone", label="Phone", max=20),
    dict(name="college", label="College", max=150),
    dict(name="degree", label="Degree", type="select", choices=[(d, d) for d in DEGREES]),
    dict(name="grad_year", label="Graduation year", type="number", min=1990, maxv=2100),
    dict(name="skills", label="Skills", max=300, help="Comma separated, e.g. Python, SQL, HTML"),
    dict(name="experience", label="Experience level", type="select", required=True, choices=[("fresher", "Fresher"), ("experienced", "Experienced")]),
    dict(name="location", label="Preferred location", max=100),
    dict(name="interests", label="Career interests", max=200),
]


@app.route("/student/profile", methods=["GET", "POST"])
@role_required("student")
def student_profile():
    row = get_profile()
    vals, errs = dict(row), {}
    if request.method == "POST":
        vals, errs = parse(PROFILE_FIELDS, request.form)
        if not errs:
            run("UPDATE student_profiles SET phone=?,college=?,degree=?,grad_year=?,skills=?,experience=?,location=?,interests=? WHERE user_id=?",
                (vals["phone"], vals["college"], vals["degree"], int(vals["grad_year"]) if vals["grad_year"] else None,
                 vals["skills"], vals["experience"], vals["location"], vals["interests"], g.user["id"]))
            flash("Profile updated.", "success")
            return redirect(url_for("recommended"))
    return render_form("My profile", PROFILE_FIELDS, vals, errs, "Save profile")


@app.route("/student/recommended")
@role_required("student")
def recommended():
    p = get_profile()
    if not p["skills"] or not p["degree"]:
        flash("Complete your profile (degree and skills) to get accurate matches.", "info")
    items = []
    for r in q(PUBLIC_SQL + " LIMIT 500", (today(),)):
        d = dict(r)
        m = match(r, p)
        d["score"], d["eligible"] = m["score"], m["eligible"]
        items.append(d)
    items.sort(key=lambda d: (not d["eligible"], -d["score"], d["deadline"]))
    return render_template("opp_list.html", title="Recommended for you", items=items[:50])


@app.route("/student/resume", methods=["GET", "POST"])
@role_required("student")
def resume():
    p = get_profile()
    if request.method == "POST":
        f = request.files.get("resume")
        data = f.read(MAX_RESUME + 1) if f else b""
        if not data:
            flash("Choose a PDF file.", "danger")
        elif len(data) > MAX_RESUME:
            flash("Resume must be 2 MB or smaller.", "danger")
        elif not f.filename.lower().endswith(".pdf") or not data.startswith(b"%PDF-"):
            flash("Only genuine PDF files are accepted.", "danger")
        else:
            name = "u%d-%s.pdf" % (g.user["id"], secrets.token_hex(12))
            status, _ = sb_request("POST", sb_object_path("", name), data, "application/pdf")
            if status == 200:
                run("UPDATE student_profiles SET resume_path=? WHERE user_id=?", (name, g.user["id"]))
                if p["resume_path"]:
                    sb_request("DELETE", sb_object_path("", p["resume_path"]))  # best effort, needs delete rights
                flash("Resume uploaded.", "success")
            else:
                flash("Upload failed (storage status %s). Check the Supabase bucket and policies." % status, "danger")
        return redirect(url_for("resume"))
    return render_template("resume.html", p=p)


@app.route("/student/resume/download")
@role_required("student")
def resume_download():
    p = get_profile()
    return serve_resume(p["resume_path"])


@app.route("/recruiter/resume/<int:app_id>")
@role_required("recruiter")
def applicant_resume(app_id):
    row = q("SELECT p.resume_path FROM applications a JOIN opportunities o ON o.id=a.opportunity_id JOIN companies c ON c.id=o.company_id "
            "JOIN student_profiles p ON p.user_id=a.student_id WHERE a.id=? AND c.owner_id=?", (app_id, g.user["id"]), True)
    if not row:
        abort(404)
    return serve_resume(row["resume_path"])


@app.errorhandler(413)
def too_large(_e):
    flash("Upload too large.", "danger")
    return redirect(url_for("resume") if g.get("user") else url_for("home"))


@app.route("/student/saved")
@role_required("student")
def saved():
    rows = q(PUBLIC_SQL + " AND o.id IN (SELECT opportunity_id FROM saved WHERE student_id=?) ORDER BY o.deadline", (today(), g.user["id"]))
    return render_template("opp_list.html", title="Saved opportunities", items=[dict(r) for r in rows])


@app.route("/opportunity/<int:pk>/save", methods=["POST"])
@role_required("student")
def toggle_save(pk):
    if not public_one(pk):
        abort(404)
    if q("SELECT 1 FROM saved WHERE student_id=? AND opportunity_id=?", (g.user["id"], pk), True):
        run("DELETE FROM saved WHERE student_id=? AND opportunity_id=?", (g.user["id"], pk))
        flash("Removed from saved.", "success")
    else:
        run("INSERT OR IGNORE INTO saved(student_id,opportunity_id) VALUES(?,?)", (g.user["id"], pk))
        flash("Saved.", "success")
    return redirect(url_for("detail", pk=pk))


def log_status(app_id, status):
    run("UPDATE applications SET status=?, updated=CURRENT_TIMESTAMP WHERE id=?", (status, app_id))
    run("INSERT INTO status_log(application_id,status) VALUES(?,?)", (app_id, status))


@app.route("/opportunity/<int:pk>/apply", methods=["POST"])
@role_required("student")
def apply(pk):
    o = public_one(pk)
    if not o:
        abort(404)
    p = get_profile()
    if o["is_sample"]:
        flash("This is a sample listing for demonstration. Applications are disabled.", "info")
    elif o["apply_url"]:
        flash("This opportunity accepts applications on the company's own website.", "danger")
    elif not match(o, p)["eligible"]:
        flash("You do not meet the mandatory eligibility criteria.", "danger")
    else:
        try:
            cur = run("INSERT INTO applications(student_id,opportunity_id) VALUES(?,?)", (g.user["id"], pk))
            run("INSERT INTO status_log(application_id,status) VALUES(?,'applied')", (cur.lastrowid,))
            flash("Application submitted.", "success")
        except sqlite3.IntegrityError:
            flash("You have already applied.", "info")
        return redirect(url_for("my_applications"))
    return redirect(url_for("detail", pk=pk))


@app.route("/student/applications")
@role_required("student")
def my_applications():
    rows = q("SELECT a.*, o.title, o.id AS oid, c.name AS company_name FROM applications a JOIN opportunities o ON o.id=a.opportunity_id "
             "JOIN companies c ON c.id=o.company_id WHERE a.student_id=? ORDER BY a.created DESC", (g.user["id"],))
    return render_template("applications.html", apps=rows)


@app.route("/student/applications/<int:pk>/withdraw", methods=["POST"])
@role_required("student")
def withdraw(pk):
    a = q("SELECT * FROM applications WHERE id=? AND student_id=?", (pk, g.user["id"]), True)
    if not a:
        abort(404)
    if a["status"] in ("selected", "rejected", "withdrawn"):
        flash("This application can no longer be withdrawn.", "danger")
    else:
        log_status(pk, "withdrawn")
        flash("Application withdrawn.", "success")
    return redirect(url_for("my_applications"))


# ---------------- recruiter ----------------
COMPANY_FIELDS = [
    dict(name="name", label="Company name", required=True, max=150),
    dict(name="website", label="Website", type="url", max=200),
    dict(name="description", label="About the company", type="textarea", max=2000),
]
OPP_FIELDS = [
    dict(name="kind", label="Type", type="select", required=True, choices=list(KINDS.items())),
    dict(name="title", label="Title", required=True, max=150),
    dict(name="description", label="Description", type="textarea", required=True, max=4000),
    dict(name="skills", label="Required skills", max=300, help="Comma separated"),
    dict(name="degrees", label="Allowed degrees", max=200, help="Comma separated, e.g. BCA, MCA. Blank = any"),
    dict(name="fresher_only", label="Freshers only", type="checkbox"),
    dict(name="location", label="Location", max=100),
    dict(name="work_mode", label="Work mode", type="select", required=True, choices=list(MODES.items())),
    dict(name="stipend", label="Stipend / salary", max=60, help="e.g. 10000/month or Unpaid"),
    dict(name="duration", label="Duration", max=40, help="Internships, e.g. 3 months"),
    dict(name="deadline", label="Application deadline", type="date", required=True),
    dict(name="apply_url", label="External apply URL", type="url", max=300, help="Only if applications happen on your own site (not tracked here)"),
]


def my_company():
    c = q("SELECT * FROM companies WHERE owner_id=?", (g.user["id"],), True)
    if not c:
        run("INSERT OR IGNORE INTO companies(owner_id,name) VALUES(?,?)", (g.user["id"], g.user["name"]))
        c = q("SELECT * FROM companies WHERE owner_id=?", (g.user["id"],), True)
    return c


@app.route("/recruiter/company", methods=["GET", "POST"])
@role_required("recruiter")
def company_edit():
    c = my_company()
    vals, errs = dict(c), {}
    if request.method == "POST":
        vals, errs = parse(COMPANY_FIELDS, request.form)
        if not errs:
            run("UPDATE companies SET name=?, website=?, description=? WHERE id=?", (vals["name"], vals["website"], vals["description"], c["id"]))
            flash("Company details saved.", "success")
            return redirect(url_for("listings"))
    return render_form("Company profile", COMPANY_FIELDS, vals, errs, "Save company")


@app.route("/recruiter/listings")
@role_required("recruiter")
def listings():
    c = my_company()
    rows = q("SELECT o.*, (SELECT COUNT(*) FROM applications a WHERE a.opportunity_id=o.id) AS n FROM opportunities o WHERE o.company_id=? ORDER BY o.created DESC", (c["id"],))
    return render_template("listings.html", items=rows, company=c)


@app.route("/recruiter/post", methods=["GET", "POST"])
@app.route("/recruiter/listing/<int:pk>/edit", methods=["GET", "POST"])
@role_required("recruiter")
def post_opportunity(pk=None):
    c = my_company()
    if not c["verified"]:
        flash("Your company must be verified by an administrator before you can post.", "danger")
        return redirect(url_for("listings"))
    row = None
    if pk:
        row = q("SELECT * FROM opportunities WHERE id=? AND company_id=?", (pk, c["id"]), True)
        if not row:
            abort(404)
    vals, errs = (dict(row) if row else {"fresher_only": 1, "work_mode": "onsite"}), {}
    if request.method == "POST":
        vals, errs = parse(OPP_FIELDS, request.form)
        if not errs.get("deadline") and vals["deadline"] < today():
            errs["deadline"] = "Deadline cannot be in the past."
        if not errs:
            cols = ["kind", "title", "description", "skills", "degrees", "fresher_only", "location", "work_mode", "stipend", "duration", "deadline", "apply_url"]
            if row:  # every edit goes back to admin approval (BR-04)
                run("UPDATE opportunities SET " + ",".join(k + "=?" for k in cols) + ", status='pending' WHERE id=?", [vals[k] for k in cols] + [pk])
            else:
                run("INSERT INTO opportunities(company_id," + ",".join(cols) + ") VALUES(?," + ",".join("?" * len(cols)) + ")", [c["id"]] + [vals[k] for k in cols])
            flash("Submitted for admin approval.", "success")
            return redirect(url_for("listings"))
    return render_form("Edit listing" if row else "Post an opportunity", OPP_FIELDS, vals, errs, "Submit for approval")


@app.route("/recruiter/listing/<int:pk>/close", methods=["POST"])
@role_required("recruiter")
def close_listing(pk):
    c = my_company()
    if not q("SELECT 1 FROM opportunities WHERE id=? AND company_id=?", (pk, c["id"]), True):
        abort(404)
    run("UPDATE opportunities SET status='closed' WHERE id=?", (pk,))
    flash("Listing closed.", "success")
    return redirect(url_for("listings"))


@app.route("/recruiter/listing/<int:pk>/applicants")
@role_required("recruiter")
def applicants(pk):
    c = my_company()
    o = q("SELECT * FROM opportunities WHERE id=? AND company_id=?", (pk, c["id"]), True)
    if not o:
        abort(404)
    rows = q("SELECT a.*, u.name, u.email, p.phone, p.college, p.degree, p.skills, p.resume_path FROM applications a JOIN users u ON u.id=a.student_id "
             "LEFT JOIN student_profiles p ON p.user_id=u.id WHERE a.opportunity_id=? ORDER BY a.created", (pk,))
    return render_template("applicants.html", o=o, apps=rows, statuses=RECRUITER_STATUS)


@app.route("/recruiter/application/<int:pk>/status", methods=["POST"])
@role_required("recruiter")
def set_status(pk):
    a = q("SELECT a.* FROM applications a JOIN opportunities o ON o.id=a.opportunity_id JOIN companies c ON c.id=o.company_id "
          "WHERE a.id=? AND c.owner_id=?", (pk, g.user["id"]), True)
    if not a:
        abort(404)
    new = request.form.get("status")
    if a["status"] == "withdrawn":
        flash("The student withdrew this application.", "danger")
    elif new in RECRUITER_STATUS:
        log_status(pk, new)
        flash("Status updated.", "success")
    else:
        flash("Invalid status.", "danger")
    return redirect(url_for("applicants", pk=a["opportunity_id"]))


# ---------------- admin ----------------
def audit(action, target):
    run("INSERT INTO admin_actions(admin_id,action,target) VALUES(?,?,?)", (g.user["id"], action, target))


@app.route("/admin")
@role_required("admin")
def admin_home():
    return render_template(
        "admin.html",
        companies=q("SELECT c.*, u.email FROM companies c JOIN users u ON u.id=c.owner_id ORDER BY c.verified, c.id DESC"),
        pending=q("SELECT o.*, c.name AS company_name, c.verified FROM opportunities o JOIN companies c ON c.id=o.company_id WHERE o.status='pending' ORDER BY o.created"),
        users=q("SELECT * FROM users WHERE role!='admin' ORDER BY id DESC LIMIT 200"),
        log=q("SELECT a.*, u.email FROM admin_actions a JOIN users u ON u.id=a.admin_id ORDER BY a.id DESC LIMIT 15"),
        stats=q("SELECT (SELECT COUNT(*) FROM users WHERE role='student') AS students, (SELECT COUNT(*) FROM users WHERE role='recruiter') AS recruiters, "
                "(SELECT COUNT(*) FROM opportunities WHERE status='approved') AS live, (SELECT COUNT(*) FROM applications) AS apps", one=True))


@app.route("/admin/supabase-check", methods=["POST"])
@role_required("admin")
def admin_supabase_check():
    for label, ok, detail in sb_check():
        flash("Supabase - %s: %s" % (label, detail), "success" if ok else "danger")
    return redirect(url_for("admin_home"))


@app.route("/admin/company/<int:pk>", methods=["POST"])
@role_required("admin")
def admin_company(pk):
    action = request.form.get("action")
    if action not in ("verify", "unverify") or not q("SELECT 1 FROM companies WHERE id=?", (pk,), True):
        abort(400)
    run("UPDATE companies SET verified=? WHERE id=?", (1 if action == "verify" else 0, pk))
    audit(action + " company", str(pk))
    flash("Company updated.", "success")
    return redirect(url_for("admin_home"))


@app.route("/admin/listing/<int:pk>", methods=["POST"])
@role_required("admin")
def admin_listing(pk):
    action = request.form.get("action")
    if action not in ("approve", "reject") or not q("SELECT 1 FROM opportunities WHERE id=?", (pk,), True):
        abort(400)
    run("UPDATE opportunities SET status=? WHERE id=?", ("approved" if action == "approve" else "rejected", pk))
    audit(action + " listing", str(pk))
    flash("Listing " + ("approved" if action == "approve" else "rejected") + ".", "success")
    return redirect(url_for("admin_home"))


@app.route("/admin/user/<int:pk>", methods=["POST"])
@role_required("admin")
def admin_user(pk):
    u = q("SELECT * FROM users WHERE id=? AND role!='admin'", (pk,), True)
    if not u:
        abort(404)
    run("UPDATE users SET active=? WHERE id=?", (0 if u["active"] else 1, pk))
    audit("suspend user" if u["active"] else "reactivate user", str(pk))
    flash("User updated.", "success")
    return redirect(url_for("admin_home"))


if __name__ == "__main__":
    app.run(debug=DEBUG, port=int(os.environ.get("PORT", 5000)))
