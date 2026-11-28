"""CareerConnect test suite. Run:  python test_app.py   (no network needed: Supabase is faked)."""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import warnings
from datetime import timedelta
from urllib.parse import unquote

warnings.simplefilter("ignore", ResourceWarning)  # werkzeug test-client noise, unrelated to the app
HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.environ.update(SECRET_KEY="test-secret-key-0123456789abcdef", APP_DEBUG="1", ADMIN_EMAIL="admin@example.com",
                  ADMIN_PASSWORD="AdminPass#123", DB_PATH=os.path.join(TMP, "test.db"), SEED_DEMO="1")
sys.path.insert(0, HERE)
import app as A  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
STORE = {}
FAKE = {"fail_upload": 0, "fail_all": 0}


def fake_sb(method, path, data=None, content_type=None):
    if FAKE["fail_all"]:
        return FAKE["fail_all"], b""
    if path.startswith("/auth/v1/health"):
        return 200, b"{}"
    if "/object/list/" in path:
        return 200, b"[]"
    name = unquote(path.rsplit("/", 1)[-1])
    if method == "POST" and path.startswith("/storage/v1/object/"):
        if FAKE["fail_upload"]:
            return FAKE["fail_upload"], b"denied"
        STORE[name] = data
        return 200, b"{}"
    if method == "GET" and "/object/authenticated/" in path:
        return (200, STORE[name]) if name in STORE else (404, b"")
    if method == "DELETE":
        STORE.pop(name, None)
        return 200, b""
    return 0, b""


A.sb_request = fake_sb
_counter = [0]


def uniq(prefix="u"):
    _counter[0] += 1
    return "%s%d" % (prefix, _counter[0])


def future(days=20):
    return (A.datetime.now(A.IST).date() + timedelta(days=days)).isoformat()


class Browser:
    def __init__(self):
        self.c = A.app.test_client()

    def token(self):
        for path in ("/login", "/"):
            html = self.c.get(path).get_data(as_text=True)
            m = re.search(r'name="csrf" value="([^"]+)"', html)
            if m:
                return m.group(1)
        raise AssertionError("no csrf token found")

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def post(self, path, data=None, **kw):
        d = dict(data or {})
        d.setdefault("csrf", self.token())
        return self.c.post(path, data=d, **kw)

    def page(self, path):
        r = self.c.get(path, follow_redirects=True)
        return r.status_code, r.get_data(as_text=True)

    def register(self, role="student", password="Passw0rd!x", company=None, email=None, name="Test User"):
        email = email or uniq(role) + "@example.com"
        r = self.post("/register", dict(name=name, email=email, role=role, password=password, confirm=password,
                                        company_name=company or ""))
        return email, r

    def login(self, email, password):
        return self.post("/login", dict(email=email, password=password))

    def logout(self):
        return self.post("/logout")


def admin_browser():
    b = Browser()
    r = b.login("admin@example.com", "AdminPass#123")
    assert r.status_code == 302, "admin login failed"
    return b


def db_row(sql, args=()):
    with A.app.app_context():
        r = A.q(sql, args, True)
        return dict(r) if r else None


def verified_recruiter(company=None):
    company = company or uniq("Co") + " Ltd"
    rec = Browser()
    email, _ = rec.register("recruiter", company=company)
    cid = db_row("SELECT id FROM companies WHERE name=?", (company,))["id"]
    adm = admin_browser()
    adm.post("/admin/company/%d" % cid, {"action": "verify"})
    return rec, adm, company, email


def listing_form(**over):
    d = dict(kind="internship", title="Flask Intern", description="Build things.", skills="Python, SQL", degrees="BCA, MCA",
             fresher_only="on", location="Bengaluru", work_mode="hybrid", stipend="10000/month", duration="3 months",
             deadline=future(), apply_url="")
    d.update(over)
    return d


def approved_listing(rec, adm, **over):
    title = over.pop("title", uniq("Role"))
    rec.post("/recruiter/post", listing_form(title=title, **over))
    pk = db_row("SELECT id FROM opportunities WHERE title=?", (title,))["id"]
    adm.post("/admin/listing/%d" % pk, {"action": "approve"})
    return pk, title


def complete_student(b, degree="BCA", skills="Python, SQL", experience="fresher"):
    return b.post("/student/profile", dict(phone="9999999999", college="ABC College", degree=degree, grad_year="2026",
                                           skills=skills, experience=experience, location="Bengaluru", interests="Backend"))


class PublicPages(unittest.TestCase):
    def test_public_pages_render(self):
        b = Browser()
        for p in ["/", "/career-guide", "/login", "/register", "/about", "/privacy", "/terms", "/opportunity/1"]:
            r = b.get(p)
            self.assertEqual(r.status_code, 200, p)
        self.assertEqual(b.get("/robots.txt").status_code, 200)
        self.assertEqual(b.get("/healthz").get_data(as_text=True), "ok")

    def test_home_has_real_site_structure(self):
        html = Browser().get("/").get_data(as_text=True)
        for needle in ["cc-hero", "How it works", "Browse by field", "Python Developer Intern", "cc-footer", "Privacy", "Hiring freshers?"]:
            self.assertIn(needle, html, needle)

    def test_404_is_styled(self):
        r = Browser().get("/definitely-not-here")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Page not found", r.get_data(as_text=True))

    def test_expired_or_missing_listing_404(self):
        self.assertEqual(Browser().get("/opportunity/999999").status_code, 404)

    def test_bad_page_params_never_500(self):
        b = Browser()
        for v in ["\u00b2", "9" * 5000, "-1", "abc", "0", "99999999999"]:
            self.assertEqual(b.get("/", query_string={"page": v}).status_code, 200, repr(v)[:20])

    def test_search_and_filters(self):
        b = Browser()
        self.assertIn("Python Developer Intern", b.get("/?q=python").get_data(as_text=True))
        self.assertIn("Junior Software Engineer", b.get("/?kind=job").get_data(as_text=True))
        self.assertNotIn("Python Developer Intern", b.get("/?kind=job").get_data(as_text=True))
        self.assertIn("Web Development Intern", b.get("/?mode=remote").get_data(as_text=True))
        self.assertIn("Accounts Trainee", b.get("/?location=Mysuru").get_data(as_text=True))
        self.assertIn("Nothing matches yet", b.get("/?q=%25").get_data(as_text=True))  # % is escaped, not a wildcard
        self.assertEqual(b.get("/?kind=bogus&mode=bogus").status_code, 200)

    def test_security_headers(self):
        r = Browser().get("/")
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_sample_deadlines_roll_forward(self):
        with A.app.app_context():
            A.run("UPDATE opportunities SET deadline='2020-01-01' WHERE is_sample=1")
        A._last_refresh = 0.0
        html = Browser().get("/", query_string={"q": "Python Developer Intern"}).get_data(as_text=True)
        self.assertIn("Python Developer Intern", html)
        self.assertGreaterEqual(db_row("SELECT MIN(deadline) AS d FROM opportunities WHERE is_sample=1")["d"], A.today())


class Helpers(unittest.TestCase):
    def test_filters(self):
        today = A.today()
        self.assertEqual(A.days_left(today), "Last day")
        self.assertEqual(A.days_left(future(1)), "1 day left")
        self.assertEqual(A.days_left(future(9)), "9 days left")
        self.assertEqual(A.days_left("2000-01-01"), "Closed")
        self.assertEqual(A.days_left("garbage"), "")
        self.assertTrue(A.urgent(future(2)))
        self.assertFalse(A.urgent(future(30)))
        self.assertEqual(A.initials("Sample - Nimbus Software"), "NS")
        self.assertEqual(A.initials(""), "?")
        self.assertTrue(0 <= A.hue("abc") < 360)

    def test_is_uint(self):
        self.assertTrue(A.is_uint("2026"))
        for bad in ["", "\u00b2", "-1", "1.5", "9" * 10, None]:
            self.assertFalse(A.is_uint(bad), repr(bad))

    def test_supabase_config(self):
        self.assertEqual(A.SB["ref"], "tuvztdebiimhzakkinue")
        self.assertEqual(A.SB["key_kind"], "publishable")
        self.assertIn("/dashboard/project/tuvztdebiimhzakkinue/sql/new", A.SB["links"]["SQL editor"])
        self.assertTrue(A.RESUME_RE.match("u1-" + "a" * 24 + ".pdf"))
        self.assertFalse(A.RESUME_RE.match("../../etc/passwd"))


class Auth(unittest.TestCase):
    def test_csrf_required(self):
        r = Browser().c.post("/login", data={"email": "a@b.com", "password": "x"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("could not be verified", r.get_data(as_text=True))

    def test_register_validation(self):
        b = Browser()
        cases = [
            (dict(password="Passw0rd!x", confirm="different1"), "Passwords do not match"),
            (dict(password="short1", confirm="short1"), "at least 8"),
            (dict(password="12345678", confirm="12345678"), "not only digits"),
            (dict(password="        ", confirm="        "), "at least 8"),
            (dict(role="admin"), "Invalid choice"),
            (dict(role="recruiter", company_name=""), "Company name is required"),
            (dict(email="not-an-email"), "valid email"),
        ]
        for over, msg in cases:
            d = dict(name="T", email=uniq("v") + "@example.com", role="student", password="Passw0rd!x", confirm="Passw0rd!x", company_name="")
            d.update(over)
            html = b.post("/register", d).get_data(as_text=True)
            self.assertIn(msg, html, over)

    def test_duplicate_email_case_insensitive(self):
        b = Browser()
        email, r = b.register("student")
        self.assertEqual(r.status_code, 302)
        b.logout()
        r = b.post("/register", dict(name="Dup", email=email.upper(), role="student", password="Passw0rd!x", confirm="Passw0rd!x"))
        self.assertIn("already exists", r.get_data(as_text=True))

    def test_password_with_trailing_space_roundtrip(self):
        b = Browser()
        email, r = b.register("student", password="abcd1234 ")
        self.assertEqual(r.status_code, 302)
        b.logout()
        self.assertEqual(b.login(email, "abcd1234").status_code, 200)   # wrong password
        self.assertEqual(b.login(email, "abcd1234 ").status_code, 302)  # exact password works

    def test_login_throttle(self):
        b = Browser()
        email, _ = b.register("student")
        b.logout()
        for _i in range(5):
            self.assertIn("Invalid credentials", b.login(email, "wrong-password").get_data(as_text=True))
        self.assertIn("Too many failed attempts", b.login(email, "Passw0rd!x").get_data(as_text=True))

    def test_open_redirect_blocked(self):
        b = Browser()
        email, _ = b.register("student")
        b.logout()
        for nxt in ["//evil.com", "https://evil.com", "/\\evil.com"]:
            r = b.c.post("/login?next=" + nxt, data={"email": email, "password": "Passw0rd!x", "csrf": b.token()})
            self.assertEqual(r.status_code, 302)
            self.assertNotIn("evil.com", r.headers["Location"])
            b.logout()

    def test_role_protection(self):
        anon = Browser()
        r = anon.get("/student/profile")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        s = Browser(); s.register("student")
        for p in ["/admin", "/recruiter/listings", "/recruiter/post"]:
            self.assertEqual(s.get(p).status_code, 403, p)
        rc = Browser(); rc.register("recruiter", company=uniq("Co"))
        for p in ["/admin", "/student/saved", "/student/resume"]:
            self.assertEqual(rc.get(p).status_code, 403, p)

    def test_logout_is_post_only_and_clears_session(self):
        b = Browser(); b.register("student")
        self.assertEqual(b.get("/logout").status_code, 405)
        b.logout()
        self.assertEqual(b.get("/student/saved").status_code, 302)

    def test_half_created_account_recovers(self):
        email = uniq("half") + "@example.com"
        with A.app.app_context():
            A.run("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,'student')",
                  (email, "Half", A.generate_password_hash("Passw0rd!x")))
            A.run("INSERT INTO users(email,name,password_hash,role) VALUES(?,?,?,'recruiter')",
                  (email + ".rec", "HalfRec", A.generate_password_hash("Passw0rd!x")))
        s = Browser(); s.login(email, "Passw0rd!x")
        self.assertEqual(s.get("/student/profile").status_code, 200)
        self.assertEqual(s.get("/student/recommended").status_code, 200)
        r = Browser(); r.login(email + ".rec", "Passw0rd!x")
        self.assertEqual(r.get("/recruiter/listings").status_code, 200)


class StudentFeatures(unittest.TestCase):
    def test_profile_validation_and_update(self):
        b = Browser(); b.register("student")
        r = b.post("/student/profile", dict(experience="fresher", grad_year="\u00b2"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("Enter a valid number", r.get_data(as_text=True))
        self.assertEqual(b.post("/student/profile", dict(experience="fresher", grad_year="1800")).status_code, 200)
        self.assertEqual(b.post("/student/profile", dict(experience="nonsense")).status_code, 200)
        self.assertEqual(complete_student(b).status_code, 302)
        self.assertIn("ABC College", b.get("/student/profile").get_data(as_text=True))

    def test_recommended_orders_eligible_first_and_shows_match(self):
        b = Browser(); b.register("student"); complete_student(b, degree="BCA", skills="Python, SQL, Git")
        html = b.get("/student/recommended").get_data(as_text=True)
        self.assertIn("% match", html)
        self.assertLess(html.index("Python Developer Intern"), html.index("Accounts Trainee"))

    def test_save_toggle(self):
        b = Browser(); b.register("student")
        title = db_row("SELECT title FROM opportunities WHERE id=1")["title"]
        b.post("/opportunity/1/save")
        self.assertIn(title, b.get("/student/saved").get_data(as_text=True))
        self.assertIn("Remove from saved", b.get("/opportunity/1").get_data(as_text=True))
        b.post("/opportunity/1/save")
        self.assertNotIn(title, b.get("/student/saved").get_data(as_text=True))
        self.assertEqual(b.post("/opportunity/999999/save").status_code, 404)

    def test_sample_listing_cannot_be_applied_to(self):
        b = Browser(); b.register("student"); complete_student(b)
        r = b.post("/opportunity/1/apply", follow_redirects=True)
        self.assertIn("sample listing", r.get_data(as_text=True).lower())
        self.assertIsNone(db_row("SELECT 1 AS x FROM applications WHERE opportunity_id=1"))

    def test_student_pages_render(self):
        b = Browser(); b.register("student")
        for p in ["/student/applications", "/student/saved", "/student/resume", "/student/profile", "/student/recommended", "/opportunity/1"]:
            self.assertEqual(b.get(p).status_code, 200, p)


class HiringFlow(unittest.TestCase):
    def test_full_flow(self):
        company = uniq("Flow") + " Pvt"
        rec = Browser(); rec.register("recruiter", company=company)
        # unverified recruiters cannot post
        r = rec.get("/recruiter/post", follow_redirects=True)
        self.assertIn("must be verified", r.get_data(as_text=True))
        cid = db_row("SELECT id FROM companies WHERE name=?", (company,))["id"]
        adm = admin_browser()
        self.assertIn("Company updated", adm.post("/admin/company/%d" % cid, {"action": "verify"}, follow_redirects=True).get_data(as_text=True))
        # past deadline rejected, valid listing goes pending
        r = rec.post("/recruiter/post", listing_form(deadline="2020-01-01"))
        self.assertIn("cannot be in the past", r.get_data(as_text=True))
        title = uniq("Flask Intern ")
        self.assertEqual(rec.post("/recruiter/post", listing_form(title=title)).status_code, 302)
        pk = db_row("SELECT id,status FROM opportunities WHERE title=?", (title,))
        self.assertEqual(pk["status"], "pending")
        pk = pk["id"]
        self.assertEqual(Browser().get("/opportunity/%d" % pk).status_code, 404)  # not public yet
        self.assertIn(title, adm.get("/admin").get_data(as_text=True))
        # admin rejects first (message typo regression), then approves
        r = adm.post("/admin/listing/%d" % pk, {"action": "reject"}, follow_redirects=True)
        self.assertIn("Listing rejected.", r.get_data(as_text=True))
        r = adm.post("/admin/listing/%d" % pk, {"action": "approve"}, follow_redirects=True)
        self.assertIn("Listing approved.", r.get_data(as_text=True))
        self.assertIn(title, Browser().get("/").get_data(as_text=True))
        # eligible student applies
        stu = Browser(); stu_email, _ = stu.register("student", name="Asha Rao"); complete_student(stu)
        detail = stu.get("/opportunity/%d" % pk).get_data(as_text=True)
        self.assertIn("Apply now", detail)
        self.assertIn("Eligible", stu.get("/student/recommended").get_data(as_text=True))
        r = stu.post("/opportunity/%d/apply" % pk, follow_redirects=True)
        self.assertIn("Application submitted", r.get_data(as_text=True))
        r = stu.post("/opportunity/%d/apply" % pk, follow_redirects=True)
        self.assertIn("already applied", r.get_data(as_text=True))
        self.assertEqual(db_row("SELECT COUNT(*) AS n FROM applications WHERE opportunity_id=?", (pk,))["n"], 1)
        # ineligible student blocked
        bad = Browser(); bad.register("student"); complete_student(bad, degree="BA", skills="")
        r = bad.post("/opportunity/%d/apply" % pk, follow_redirects=True)
        self.assertIn("do not meet", r.get_data(as_text=True))
        # experienced student blocked by fresher-only
        exp = Browser(); exp.register("student"); complete_student(exp, experience="experienced")
        self.assertIn("do not meet", exp.post("/opportunity/%d/apply" % pk, follow_redirects=True).get_data(as_text=True))
        # recruiter sees applicant, updates status
        html = rec.get("/recruiter/listing/%d/applicants" % pk).get_data(as_text=True)
        self.assertIn("Asha Rao", html)
        self.assertIn(">1<", rec.get("/recruiter/listings").get_data(as_text=True).replace(" ", "").replace("\n", ""))
        aid = db_row("SELECT id FROM applications WHERE opportunity_id=?", (pk,))["id"]
        self.assertIn("Status updated", rec.post("/recruiter/application/%d/status" % aid, {"status": "shortlisted"}, follow_redirects=True).get_data(as_text=True))
        self.assertIn("Invalid status", rec.post("/recruiter/application/%d/status" % aid, {"status": "hacked"}, follow_redirects=True).get_data(as_text=True))
        self.assertIn("Shortlisted", stu.get("/student/applications").get_data(as_text=True))
        # another recruiter cannot touch this application or its applicants
        other, _, _, _ = verified_recruiter()
        self.assertEqual(other.get("/recruiter/listing/%d/applicants" % pk).status_code, 404)
        self.assertEqual(other.post("/recruiter/application/%d/status" % aid, {"status": "selected"}).status_code, 404)
        self.assertEqual(other.post("/recruiter/listing/%d/close" % pk).status_code, 404)
        # withdraw, then recruiter can no longer change it
        self.assertIn("withdrawn", stu.post("/student/applications/%d/withdraw" % aid, follow_redirects=True).get_data(as_text=True).lower())
        self.assertIn("withdrew", rec.post("/recruiter/application/%d/status" % aid, {"status": "selected"}, follow_redirects=True).get_data(as_text=True))
        self.assertIn("can no longer be withdrawn", stu.post("/student/applications/%d/withdraw" % aid, follow_redirects=True).get_data(as_text=True))
        # editing sends listing back to approval; closing removes it from public
        rec.post("/recruiter/listing/%d/edit" % pk, listing_form(title=title))
        self.assertEqual(db_row("SELECT status FROM opportunities WHERE id=?", (pk,))["status"], "pending")
        adm.post("/admin/listing/%d" % pk, {"action": "approve"})
        rec.post("/recruiter/listing/%d/close" % pk)
        self.assertEqual(Browser().get("/opportunity/%d" % pk).status_code, 404)
        # admin audit log
        self.assertIn("approve listing", adm.get("/admin").get_data(as_text=True))

    def test_external_apply_url_is_not_tracked(self):
        rec, adm, _, _ = verified_recruiter()
        pk, _ = approved_listing(rec, adm, apply_url="https://example.com/jobs/1")
        stu = Browser(); stu.register("student"); complete_student(stu)
        self.assertIn("Apply on company site", stu.get("/opportunity/%d" % pk).get_data(as_text=True))
        r = stu.post("/opportunity/%d/apply" % pk, follow_redirects=True)
        self.assertIn("own website", r.get_data(as_text=True))
        self.assertIsNone(db_row("SELECT 1 AS x FROM applications WHERE opportunity_id=?", (pk,)))

    def test_listing_form_validation(self):
        rec, _, _, _ = verified_recruiter()
        for over, msg in [(dict(title=""), "required"), (dict(kind="x"), "Invalid choice"), (dict(deadline="31-02-2030"), "valid date"),
                          (dict(apply_url="ftp://x"), "full URL"), (dict(work_mode="moon"), "Invalid choice")]:
            self.assertIn(msg, rec.post("/recruiter/post", listing_form(**over)).get_data(as_text=True), over)

    def test_company_edit_and_recruiter_pages(self):
        rec, _, _, _ = verified_recruiter()
        for p in ["/recruiter/listings", "/recruiter/post", "/recruiter/company"]:
            self.assertEqual(rec.get(p).status_code, 200, p)
        self.assertEqual(rec.post("/recruiter/company", dict(name="Renamed Co", website="https://renamed.example", description="We hire.")).status_code, 302)
        self.assertEqual(rec.post("/recruiter/company", dict(name="X", website="notaurl")).status_code, 200)


class Resume(unittest.TestCase):
    def setUp(self):
        FAKE["fail_upload"] = 0
        FAKE["fail_all"] = 0

    def upload(self, b, data, name="cv.pdf"):
        import io
        return b.post("/student/resume", {"resume": (io.BytesIO(data), name)}, content_type="multipart/form-data", follow_redirects=True)

    def test_upload_download_replace(self):
        b = Browser(); b.register("student")
        self.assertEqual(b.get("/student/resume/download").status_code, 404)  # nothing uploaded yet
        self.assertIn("Resume uploaded", self.upload(b, PDF).get_data(as_text=True))
        first = db_row("SELECT resume_path FROM student_profiles ORDER BY user_id DESC LIMIT 1")["resume_path"]
        self.assertTrue(A.RESUME_RE.match(first))
        r = b.get("/student/resume/download")
        self.assertEqual((r.status_code, r.mimetype, r.data), (200, "application/pdf", PDF))
        self.assertEqual(r.headers["Cache-Control"], "private, no-store")
        self.assertNotIn("Content-Security-Policy", r.headers)
        self.upload(b, PDF + b"2")
        self.assertNotIn(first, STORE)  # old object deleted on replace

    def test_upload_rejections(self):
        b = Browser(); b.register("student")
        self.assertIn("genuine PDF", self.upload(b, b"not a pdf at all").get_data(as_text=True))
        self.assertIn("genuine PDF", self.upload(b, PDF, "cv.txt").get_data(as_text=True))
        self.assertIn("2 MB or smaller", self.upload(b, b"%PDF-" + b"0" * (2 * 1024 * 1024 + 10)).get_data(as_text=True))
        self.assertIn("Choose a PDF", self.upload(b, b"").get_data(as_text=True))
        import io
        r = b.post("/student/resume", {"resume": (io.BytesIO(b"%PDF-" + b"0" * (4 * 1024 * 1024)), "big.pdf")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)  # 413 handler redirects with a flash

    def test_storage_failure_is_reported_not_swallowed(self):
        b = Browser(); b.register("student")
        FAKE["fail_upload"] = 403
        html = self.upload(b, PDF).get_data(as_text=True)
        self.assertIn("Upload failed (storage status 403)", html)
        self.assertEqual(db_row("SELECT resume_path FROM student_profiles ORDER BY user_id DESC LIMIT 1")["resume_path"], "")
        FAKE["fail_upload"] = 0
        self.upload(b, PDF)
        FAKE["fail_all"] = 500
        self.assertEqual(b.get("/student/resume/download").status_code, 502)

    def test_resume_access_control(self):
        rec, adm, _, _ = verified_recruiter()
        pk, _ = approved_listing(rec, adm)
        stu = Browser(); stu.register("student"); complete_student(stu); self.upload(stu, PDF)
        stu.post("/opportunity/%d/apply" % pk)
        aid = db_row("SELECT id FROM applications WHERE opportunity_id=?", (pk,))["id"]
        self.assertEqual(rec.get("/recruiter/resume/%d" % aid).data, PDF)
        self.assertIn("View PDF", rec.get("/recruiter/listing/%d/applicants" % pk).get_data(as_text=True))
        other, _, _, _ = verified_recruiter()
        self.assertEqual(other.get("/recruiter/resume/%d" % aid).status_code, 404)
        self.assertEqual(stu.get("/recruiter/resume/%d" % aid).status_code, 403)
        self.assertEqual(Browser().get("/recruiter/resume/%d" % aid).status_code, 302)


class Admin(unittest.TestCase):
    def setUp(self):
        FAKE["fail_upload"] = 0
        FAKE["fail_all"] = 0

    def test_supabase_panel_and_check(self):
        adm = admin_browser()
        html = adm.get("/admin").get_data(as_text=True)
        self.assertIn("Supabase connection", html)
        self.assertIn("publishable", html)
        self.assertIn("Security warning", html)
        self.assertIn("supabase.com/dashboard/project/tuvztdebiimhzakkinue/sql/new", html)
        self.assertIn("supabase.com/dashboard/project/tuvztdebiimhzakkinue/storage/buckets/resumes", html)
        ok = adm.post("/admin/supabase-check", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Project reachable: HTTP 200", ok)
        self.assertIn("readable: HTTP 200", ok)
        FAKE["fail_all"] = 403
        bad = adm.post("/admin/supabase-check", follow_redirects=True).get_data(as_text=True)
        self.assertIn("HTTP 403", bad)
        self.assertIn("storage policy", bad)
        FAKE["fail_all"] = 0

    def test_check_is_admin_only(self):
        s = Browser(); s.register("student")
        self.assertEqual(s.post("/admin/supabase-check").status_code, 403)
        self.assertEqual(Browser().get("/admin").status_code, 302)

    def test_suspend_and_reactivate_user(self):
        b = Browser(); email, _ = b.register("student"); b.logout()
        uid = db_row("SELECT id FROM users WHERE email=?", (email,))["id"]
        adm = admin_browser()
        adm.post("/admin/user/%d" % uid)
        self.assertIn("Invalid credentials", b.login(email, "Passw0rd!x").get_data(as_text=True))
        adm.post("/admin/user/%d" % uid)
        self.assertEqual(b.login(email, "Passw0rd!x").status_code, 302)
        self.assertEqual(adm.post("/admin/user/999999").status_code, 404)
        self.assertEqual(adm.post("/admin/company/999999", {"action": "verify"}).status_code, 400)

    def test_suspended_session_is_killed_immediately(self):
        b = Browser(); email, _ = b.register("student")
        uid = db_row("SELECT id FROM users WHERE email=?", (email,))["id"]
        admin_browser().post("/admin/user/%d" % uid)
        self.assertEqual(b.get("/student/saved").status_code, 302)

    def test_admin_cannot_suspend_admin(self):
        aid = db_row("SELECT id FROM users WHERE role='admin'")["id"]
        self.assertEqual(admin_browser().post("/admin/user/%d" % aid).status_code, 404)


class Startup(unittest.TestCase):
    def run_py(self, code, **env):
        e = {k: v for k, v in os.environ.items() if k not in ("APP_DEBUG", "SECRET_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD", "SUPABASE_KEY")}
        e.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "s.db"), SEED_DEMO="0")
        e.update(env)
        return subprocess.run([sys.executable, "-c", code], cwd=HERE, env=e, capture_output=True, text=True, timeout=60)

    def test_placeholder_secret_refused_in_production(self):
        r = self.run_py("import app", SECRET_KEY="change-me")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("placeholder", r.stderr)
        r = self.run_py("import app")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SECRET_KEY", r.stderr)

    def test_example_admin_password_refused_in_production(self):
        code = ("import app, sqlite3, os\nc = sqlite3.connect(os.environ['DB_PATH'])\n"
                "print('ADMINS', c.execute(\"select count(*) from users where role='admin'\").fetchone()[0])")
        r = self.run_py(code, SECRET_KEY="x" * 40, ADMIN_EMAIL="a@example.com", ADMIN_PASSWORD="ChangeMe#123")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ADMINS 0", r.stdout)
        self.assertIn("NOT created", r.stderr)
        r = self.run_py(code, SECRET_KEY="x" * 40, ADMIN_EMAIL="a@example.com", ADMIN_PASSWORD="A-real-password-9")
        self.assertIn("ADMINS 1", r.stdout)

    def test_empty_supabase_env_falls_back_to_defaults(self):
        r = self.run_py("import app; print(app.SUPABASE_KEY[:15], app.SUPABASE_URL)", SECRET_KEY="x" * 40, SUPABASE_KEY="", SUPABASE_URL="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sb_publishable_ https://tuvztdebiimhzakkinue.supabase.co", r.stdout)

    def test_secure_cookie_and_hsts_in_production(self):
        code = ("import app\nc = app.app.test_client()\nr = c.get('/', base_url='https://example.com', headers={'X-Forwarded-Proto': 'https'})\n"
                "print(r.status_code, 'Strict-Transport-Security' in r.headers, app.app.config['SESSION_COOKIE_SECURE'])")
        r = self.run_py(code, SECRET_KEY="x" * 40)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("200 True True", r.stdout)


class AllTemplates(unittest.TestCase):
    def test_every_template_compiles(self):
        for f in sorted(os.listdir(HERE)):
            if f.endswith(".html"):
                A.app.jinja_env.get_template(f)  # raises TemplateSyntaxError on any syntax mistake


if __name__ == "__main__":
    unittest.main(verbosity=2, warnings="ignore")
