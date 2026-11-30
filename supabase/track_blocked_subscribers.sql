-- Run once in the Supabase SQL Editor for the Streaming Radar project.
-- delivery_status identifies users who blocked or later unblocked the bot.
alter table public.subscribers
    add column if not exists delivery_status text not null default 'active',
    add column if not exists blocked_at timestamptz,
    add column if not exists last_delivery_error text,
    add column if not exists last_delivery_error_at timestamptz;

create or replace view public.blocked_subscribers
with (security_invoker = true) as
select
    telegram_id,
    username,
    first_name,
    is_active,
    delivery_status,
    blocked_at,
    last_delivery_error,
    last_delivery_error_at
from public.subscribers
where delivery_status = 'blocked';

grant select on public.blocked_subscribers to service_role;
