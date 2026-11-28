-- Run in Supabase Dashboard -> SQL Editor:
--   https://supabase.com/dashboard/project/tuvztdebiimhzakkinue/sql/new
-- Safe to run more than once.

-- STEP 1 (always): private 'resumes' bucket, 2 MB, PDF only.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('resumes', 'resumes', false, 2097152, array['application/pdf'])
on conflict (id) do update
  set public = false, file_size_limit = 2097152, allowed_mime_types = array['application/pdf'];

-- STEP 2 (DEMO MODE ONLY): lets the publishable (anon) key upload and read in the bucket.
-- SECURITY WARNING: the publishable key is public by design. With these two policies anyone who has the key can
-- list/download EVERY resume through Supabase's API directly, bypassing this website. Fine for a college demo with
-- fake data. NOT fine for real student data.
drop policy if exists "cc_resumes_insert" on storage.objects;
create policy "cc_resumes_insert" on storage.objects
  for insert to anon with check (bucket_id = 'resumes');

drop policy if exists "cc_resumes_select" on storage.objects;
create policy "cc_resumes_select" on storage.objects
  for select to anon using (bucket_id = 'resumes');

-- PRODUCTION MODE: set the SUPABASE_KEY env var on the server to your SECRET key (sb_secret_...), then run this
-- to remove the public access. The app code needs no change. (Never put the secret key in code or in git.)
--   drop policy if exists "cc_resumes_insert" on storage.objects;
--   drop policy if exists "cc_resumes_select" on storage.objects;
