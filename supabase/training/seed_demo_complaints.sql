-- Demo complaints for a training/staging Supabase project.
--
-- Run this *after* supabase/migrations/*.sql, only against the staging
-- project. It is idempotent: re-running it adds nothing. Reference numbers
-- start with DEMO- so demo rows are easy to find and delete:
--
--   delete from public.complaints where reference_number like 'DEMO-%';
--
-- Three complaints per ward (1–36): one old enough to escalate (96 h), one
-- mid-life (48 h) and one fresh (5 h). The old one also carries a reply so
-- the conversation view is never empty.

insert into public.complaints (
    reference_number,
    title,
    description,
    category,
    issue_type,
    ward_number,
    location_address,
    caller_name,
    caller_phone,
    priority,
    status,
    received_via,
    created_at
)
select
    'DEMO-W' || ward || '-' || n,
    (array[
        'Street light not working',
        'Pothole on the main road',
        'Refuse not collected',
        'Water leak outside the school',
        'Broken storm-water drain'
    ])[1 + ((ward + n) % 5)],
    'Practice record created for training. No real resident is involved.',
    (array['Roads', 'Water', 'Electricity', 'Waste', 'Storm water'])[1 + ((ward + n) % 5)],
    (array['Roads', 'Water', 'Electricity', 'Waste', 'Storm water'])[1 + ((ward + n) % 5)],
    ward::text,
    'Demo Street, Ward ' || ward,
    'Training Candidate ' || ward,
    '000 000 0000',
    'normal',
    'submitted',
    'councillor',
    now() - (interval '96 hours' * (n = 1)::int)
           - (interval '48 hours' * (n = 2)::int)
           - (interval '5 hours'  * (n = 3)::int)
from generate_series(1, 36) as ward
cross join generate_series(1, 3) as n
on conflict (reference_number) do nothing;

insert into public.report_replies (complaint_id, body, from_staff, author_name, created_at)
select
    c.id,
    'Training reply: we have logged the report and will attend within 48 hours.',
    true,
    'Training Staff',
    c.created_at + interval '2 hours'
from public.complaints c
where c.reference_number like 'DEMO-%-1'
  and not exists (
      select 1 from public.report_replies r where r.complaint_id = c.id
  );
