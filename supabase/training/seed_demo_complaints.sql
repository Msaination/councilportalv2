-- Demo complaints for a training/staging Supabase project.
--
-- Run this *after* supabase/migrations/*.sql, only against the staging
-- project. It is idempotent: re-running it adds nothing. Reference numbers
-- start with DEMO- so demo rows are easy to find and delete:
--
--   delete from public.complaints where reference_number like 'DEMO-%';
--

WITH ward AS (
    SELECT generate_series(1, 36) AS ward
),
n AS (
    SELECT generate_series(1, 3) AS n FROM ward
)

INSERT INTO public.complaints (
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
SELECT
    'DEMO-W' || w.ward || '-' || n.n,
    array[
        'Street light not working',
        'Pothole on the main road',
        'Refuse not collected',
        'Water leak outside the school',
        'Broken storm-water drain'
    ][1 + ((w.ward + n.n) % 5)],
    'Practice record created for training. No real resident is involved.',
    array[
        'Roads',
        'Water',
        'Electricity',
        'Waste',
        'Storm water'
    ][1 + ((w.ward + n.n) % 5)],
    w.ward,
    'Demo Street, Ward ' || w.ward,
    'Training Candidate ' || w.ward,
    '000 000 0000',
    'normal',
    'submitted',
    'councillor',
    now() - (interval '96 hours' * 1::int) - (interval '48 hours' * 2::int) - (interval '5 hours' * 3::int)
FROM ward w CROSS JOIN n n

ON CONFLICT (reference_number) DO NOTHING;

INSERT INTO public.report_replies (complaint_id, body, from_staff, author_name, created_at)
SELECT
    c.id,
    'Training reply: we have logged the report and will attend within 48 hours.',
    true,
    'Training Staff',
    c.created_at + interval '2 hours'
FROM public.complaints c
WHERE c.reference_number LIKE 'DEMO-%'
  AND NOT EXISTS (
      SELECT 1 FROM public.report_replies r WHERE r.complaint_id = c.id
  );
