-- Service requests logged by councilors through ECoP.

create sequence if not exists public.service_request_number_seq;

create table if not exists public.service_requests (
    id uuid primary key default gen_random_uuid(),
    reference_number text not null unique,
    subject text not null,
    directorate text not null,
    department text not null,
    description text not null,
    service_address text not null,
    required_service_date date,
    ward_number text not null,
    latitude double precision,
    longitude double precision,
    status text not null default 'submitted'
        check (status in ('submitted', 'assigned', 'in_progress', 'completed', 'cancelled')),
    priority text not null default 'normal'
        check (priority in ('normal', 'urgent')),
    created_by_portal_user_id bigint not null,
    created_by_name text not null,
    created_by_username text not null,
    ward_code text,
    caller_phone text,
    caller_email text,
    source text not null default 'ecop',
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists service_requests_ward_idx
    on public.service_requests (ward_number);
create index if not exists service_requests_status_idx
    on public.service_requests (status);
create index if not exists service_requests_directorate_department_idx
    on public.service_requests (directorate, department);
create index if not exists service_requests_required_date_idx
    on public.service_requests (required_service_date);

create or replace function public.set_service_request_reference()
returns trigger
language plpgsql
as $$
declare
    next_number bigint;
begin
    if new.reference_number is null or btrim(new.reference_number) = '' then
        next_number := nextval('public.service_request_number_seq');
        new.reference_number := 'SR-' || to_char(now(), 'YYMMDD') || '-' ||
                                lpad(next_number::text, 4, '0');
    end if;
    return new;
end;
$$;

create or replace function public.set_service_request_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at := now();
    return new;
end;
$$;

drop trigger if exists service_requests_set_reference on public.service_requests;
create trigger service_requests_set_reference
before insert on public.service_requests
for each row execute function public.set_service_request_reference();

drop trigger if exists service_requests_set_updated_at on public.service_requests;
create trigger service_requests_set_updated_at
before update on public.service_requests
for each row execute function public.set_service_request_updated_at();

create table if not exists public.service_request_attachments (
    id uuid primary key default gen_random_uuid(),
    service_request_id uuid not null
        references public.service_requests(id) on delete cascade,
    file_name text not null,
    file_type text,
    file_size_bytes bigint,
    storage_path text not null,
    file_url text,
    created_at timestamptz not null default now()
);

create index if not exists service_request_attachments_request_idx
    on public.service_request_attachments (service_request_id);

alter table public.service_requests enable row level security;
alter table public.service_request_attachments enable row level security;

-- Expand the lifecycle as service workflows mature.
alter table public.service_requests drop constraint if exists service_requests_status_check;
alter table public.service_requests
    add constraint service_requests_status_check
    check (status in (
        'submitted', 'assigned', 'in_progress', 'pending_information',
        'completed', 'closed', 'cancelled', 'rejected'
    ));

alter table public.service_requests
    add column if not exists assigned_department text,
    add column if not exists assigned_to_name text,
    add column if not exists assigned_at timestamptz,
    add column if not exists completed_at timestamptz,
    add column if not exists cancellation_reason text,
    add column if not exists rejection_reason text,
    add column if not exists completion_note text;

create table if not exists public.service_request_messages (
    id uuid primary key default gen_random_uuid(),
    service_request_id uuid not null
        references public.service_requests(id) on delete cascade,
    sender_type text not null
        check (sender_type in ('councillor', 'agent', 'system')),
    sender_portal_user_id bigint,
    sender_name text not null,
    message text not null,
    read_by_councillor_at timestamptz,
    read_by_agent_at timestamptz,
    created_at timestamptz not null default now()
);

create index if not exists service_request_messages_request_created_idx
    on public.service_request_messages (service_request_id, created_at);

create table if not exists public.service_request_status_history (
    id uuid primary key default gen_random_uuid(),
    service_request_id uuid not null
        references public.service_requests(id) on delete cascade,
    from_status text,
    to_status text not null,
    changed_by_portal_user_id bigint,
    changed_by_name text,
    note text,
    created_at timestamptz not null default now()
);

create index if not exists service_request_status_history_request_created_idx
    on public.service_request_status_history (service_request_id, created_at);

alter table public.service_request_messages enable row level security;
alter table public.service_request_status_history enable row level security;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'service-request-attachments',
    'service-request-attachments',
    false,
    10485760,
    array['image/jpeg', 'image/png', 'image/webp', 'application/pdf']
)
on conflict (id) do update set
    public = excluded.public,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;
