-- Run once in the Supabase SQL Editor for the Streaming Radar project.
-- One row records one subscriber's outcome for one digest attempt.
create table if not exists public.digest_deliveries (
    attempt_id uuid not null,
    digest_url text not null,
    telegram_id bigint not null,
    username text,
    first_name text,
    status text not null default 'pending'
        check (status in ('pending', 'delivered', 'failed')),
    messages_sent smallint not null default 0,
    messages_total smallint not null default 0,
    error_code text,
    poster_status text not null default 'not_requested'
        check (poster_status in ('not_requested', 'not_available', 'sent', 'failed')),
    poster_error_code text,
    started_at timestamptz not null default now(),
    completed_at timestamptz,
    primary key (attempt_id, telegram_id)
);

create index if not exists digest_deliveries_digest_started_idx
    on public.digest_deliveries (digest_url, started_at desc);

create index if not exists digest_deliveries_status_started_idx
    on public.digest_deliveries (status, started_at desc);

alter table public.digest_deliveries enable row level security;
revoke all on public.digest_deliveries from anon, authenticated;
grant select, insert, update on public.digest_deliveries to service_role;

create or replace view public.digest_delivery_summary
with (security_invoker = true) as
select
    attempt_id,
    digest_url,
    min(started_at) as started_at,
    count(*) as recipients,
    count(*) filter (where status = 'delivered') as delivered,
    count(*) filter (where status = 'failed') as failed,
    count(*) filter (where status = 'pending') as pending
from public.digest_deliveries
group by attempt_id, digest_url;

grant select on public.digest_delivery_summary to service_role;
