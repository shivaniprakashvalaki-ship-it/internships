# CareerConnect (Flask + SQLite + Supabase Storage)

Flat folder, no subfolders. Internships and entry-level jobs with verified companies, eligibility rules and a skill match score.

## Run locally
    python -m venv venv
    venv\Scripts\activate            (Windows)   |   source venv/bin/activate   (Mac/Linux)
    pip install -r requirements.txt
    copy .env.example .env           (Windows)   |   cp .env.example .env       (Mac/Linux)
    python app.py

Open http://127.0.0.1:5000. The `.env` file is read automatically (real environment variables override it).
The admin account is created on first start from ADMIN_EMAIL / ADMIN_PASSWORD (min 8 chars). In production the public example password is refused.

## Run the tests
    python test_app.py

43 tests, no network needed (Supabase is faked). Run them before every deploy.

## Supabase (resume storage)
Project: https://tuvztdebiimhzakkinue.supabase.co  |  Dashboard: https://supabase.com/dashboard/project/tuvztdebiimhzakkinue
1. Dashboard -> SQL Editor -> paste and run `supabase_setup.sql` (creates the private `resumes` bucket; safe to re-run).
2. Log in as admin -> Admin panel -> "Test connection". Both lines must be green. Red lines say what is wrong (key rejected, policy missing, bucket missing).
3. SECURITY: with the publishable key, the demo policies let anyone holding the key download every resume without logging in.
   For real student data set SUPABASE_KEY to your SECRET key on the server only and drop the two policies (commented at the bottom of the SQL file).
   Never put a secret key in code, in git, or in a chat.

## Workflow
1. Recruiter registers -> admin logs in -> Admin panel -> Verify company.
2. Recruiter posts a listing (Pending) -> admin approves it.
3. Students register, complete profile, browse, save, apply. Recruiters update statuses.

## Deploy on Render
Push to GitHub -> New Blueprint (render.yaml). Enter ADMIN_EMAIL, ADMIN_PASSWORD and SUPABASE_KEY in the dashboard. SECRET_KEY is generated automatically.
**The database is SQLite on an ephemeral disk: every restart or redeploy on the free plan wipes all accounts, listings and applications.**
Resumes survive (they live in Supabase) but the rows pointing to them do not. For anything beyond a demo, move the data to Supabase Postgres (not done in this version; it needs your database connection string) or attach a persistent disk and set DB_PATH.

## Deploy on Vercel
A "500 FUNCTION_INVOCATION_FAILED" means the app crashed while starting, almost always because SECRET_KEY is missing. Add SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD in Project Settings -> Environment Variables, then REDEPLOY.
SQLite cannot persist on Vercel (/tmp is per-instance and temporary), so accounts will randomly disappear. Vercel + SQLite is demo-only.

## Sample data
On first start, if there are no listings, 10 clearly labelled "Sample" listings from 5 fictional verified companies are created. They cannot receive applications. Their deadlines roll forward automatically so the homepage is never empty. Set SEED_DEMO=0 to disable.

## Other settings
TRUST_PROXY=1 (default in production) reads the real client IP behind Render/Vercel for login throttling. CONTACT_EMAIL shows a Contact link in the footer.
