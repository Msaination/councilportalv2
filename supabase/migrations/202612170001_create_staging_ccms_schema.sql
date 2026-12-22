-- CCMS tables written by the portal, for a *staging* Supabase project.
--
-- Production already owns these tables and a CMS consumes them; this file
-- exists so a separate training project can run the same portal write flows
-- (log, reply, escalate) without touching municipal records. Every statement
-- is idempotent and non-destructive (`if not exists`, `do nothing`), so it is
-- safe if it ever lands on a project that already has the CMS schema.

-- ── Complaints ─────────────────────────────────────────────────────────────

create sequence if not exists public.complaint_number_seq;

create table if not exists public.complaints (
    id uuid primary key default gen_random_uuid(),
    reference_number text not null unique,
    title text not null,
    description text not null,
    category text not null,
    issue_type text,
    ward_number text not null,
    location_address text not null,
    caller_name text,
    caller_phone text,
    assigned_department text,
    latitude double precision,
    longitude double precision,
    image_url text,
    priority text not null default 'normal'
        check (priority in ('normal', 'urgent')),
    status text not null default 'submitted'
        check (status in ('submitted', 'inProgress', 'closed', 'resolved')),
    received_via text not null default 'councillor'
        check (received_via in ('app', 'website', 'phone', 'whatsapp', 'councillor')),
    created_at timestamptz not null default now()
);

create index if not exists complaints_ward_created_idx
    on public.complaints (ward_number, created_at desc);

create or replace function public.set_complaint_reference()
returns trigger
language plpgsql
as $$
declare
    next_number bigint;
begin
    if new.reference_number is null or btrim(new.reference_number) = '' then
        next_number := nextval('public.complaint_number_seq');
        new.reference_number := 'CMP-' || to_char(now(), 'YYMMDD') || '-' ||
                                lpad(next_number::text, 4, '0');
    end if;
    return new;
end;
$$;

drop trigger if exists complaints_set_reference on public.complaints;
create trigger complaints_set_reference
before insert on public.complaints
for each row execute function public.set_complaint_reference();

-- ── Complaint replies ──────────────────────────────────────────────────────

create table if not exists public.report_replies (
    id uuid primary key default gen_random_uuid(),
    complaint_id uuid not null
        references public.complaints(id) on delete cascade,
    body text not null,
    from_staff boolean not null default false,
    author_name text,
    created_at timestamptz not null default now()
);

create index if not exists report_replies_complaint_created_idx
    on public.report_replies (complaint_id, created_at);

-- ── Storage ────────────────────────────────────────────────────────────────
-- The portal builds public URLs for complaint photos, so the bucket is public
-- exactly as it is in production. `do nothing` leaves an existing bucket's
-- limits untouched if this file is ever run against a live project.

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'complaint-images',
    'complaint-images',
    true,
    5242880,
    array['image/jpeg', 'image/png', 'image/webp']
)
on conflict (id) do nothing;

-- ── Access control ─────────────────────────────────────────────────────────
-- Django reaches Supabase with the service-role key, which bypasses RLS.
-- Enabling RLS with no policies keeps anon/authenticated keys locked out.

alter table public.complaints enable row level security;
alter table public.report_replies enable row level security;
