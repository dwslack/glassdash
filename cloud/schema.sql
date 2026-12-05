-- glassdash cloud sync: Supabase schema (Postgres). Run once in a new, dedicated Supabase project:
-- Dashboard > SQL Editor > paste this file > Run. Safe to run again.
--
-- Two users, both made in Authentication > Users (docs/cloud-sync.md):
--   the Pi      role 'device': may INSERT new rows and upload dashcam clips. Nothing else: it can't
--               read, change or delete anything, so a stolen Pi can't wipe or read your history.
--   you         role 'viewer': may read everything (the dashboard). Can't change it from the app.
-- Roles live in gd_members, which no API user can read or write; add people from the SQL editor:
--   insert into gd_members (user_id, role) select id, 'device' from auth.users where email = '<pi email>';
--   insert into gd_members (user_id, role) select id, 'viewer' from auth.users where email = '<your email>';
--
-- Every table's primary key is (device, a timestamp), so the Pi re-sending a row is a no-op.

create table if not exists public.gd_members (
  user_id uuid primary key references auth.users (id) on delete cascade,
  role text not null check (role in ('device', 'viewer'))
);
alter table public.gd_members enable row level security;  -- no policies: invisible to the API
revoke all on public.gd_members from anon, authenticated;

create or replace function public.gd_role() returns text
  language sql stable security definer set search_path = '' as $$
  select role from public.gd_members where user_id = (select auth.uid())
$$;
revoke all on function public.gd_role() from public, anon;
grant execute on function public.gd_role() to authenticated;

create table if not exists public.trips (
  device text not null,
  start_ts timestamptz not null,
  end_ts timestamptz,
  distance_km real, fuel_l real, moving_s integer, idle_s integer, max_speed real,
  l_per_100km real,
  trailer text not null default '',
  score jsonb,             -- driving score and its counts
  health jsonb,            -- {vals: {...}, misfire: {...}} for this drive
  synced_at timestamptz not null default now(),
  primary key (device, start_ts)
);

create table if not exists public.trip_tracks (   -- sent apart from trips: on cellular they wait for WiFi
  device text not null,
  start_ts timestamptz not null,
  track jsonb not null,    -- [[lat, lon], ...] every 50 m
  synced_at timestamptz not null default now(),
  primary key (device, start_ts)
);

create table if not exists public.trip_tags (   -- business/personal; newest rev per drive wins
  device text not null,
  start_ts timestamptz not null,
  rev text not null,
  business boolean not null default false,
  purpose text not null default '',
  start_label text, end_label text,
  synced_at timestamptz not null default now(),
  primary key (device, start_ts, rev)
);

create table if not exists public.fillups (
  device text not null,
  ts timestamptz not null,
  litres real not null, price_per_l real, full_tank boolean not null default true,
  odometer_km real, meter_km real, cal_used real,
  lat double precision, lon double precision,
  note text not null default '',
  synced_at timestamptz not null default now(),
  primary key (device, ts)
);

create table if not exists public.service_log (
  device text not null,
  ts timestamptz not null,
  item text not null,
  odometer_km real, engine_hours real, cost real,
  note text not null default '',
  synced_at timestamptz not null default now(),
  primary key (device, ts, item)
);

create table if not exists public.engine_starts (
  device text not null,
  ts timestamptz not null,
  rest_v real, min_v real, crank_s real, throttled integer,
  synced_at timestamptz not null default now(),
  primary key (device, ts)
);

create table if not exists public.snapshots (     -- state that changes: newest per kind wins
  device text not null,
  kind text not null check (kind in ('dtc', 'maintenance', 'health', 'status')),
  ts timestamptz not null,
  data jsonb not null,
  synced_at timestamptz not null default now(),
  primary key (device, kind, ts)
);

create table if not exists public.dashcam_clips (
  device text not null,
  name text not null,
  ts timestamptz,
  bytes bigint,
  path text not null,     -- object path in the private Storage bucket 'dashcam'
  synced_at timestamptz not null default now(),
  primary key (device, name)
);

create index if not exists trips_end on public.trips (end_ts desc);
create index if not exists snapshots_kind_ts on public.snapshots (kind, ts desc);

-- Row Level Security: the device inserts, the viewer reads, nobody updates or deletes over the API.
do $$
declare t text;
begin
  foreach t in array array['trips', 'trip_tracks', 'trip_tags', 'fillups', 'service_log', 'engine_starts', 'snapshots', 'dashcam_clips']
  loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
    execute format('grant select, insert on public.%I to authenticated', t);
    execute format('drop policy if exists device_insert on public.%I', t);
    execute format('create policy device_insert on public.%I for insert to authenticated with check ((select public.gd_role()) = ''device'')', t);
    execute format('drop policy if exists viewer_read on public.%I', t);
    execute format('create policy viewer_read on public.%I for select to authenticated using ((select public.gd_role()) = ''viewer'')', t);
  end loop;
end $$;

-- Dashcam clips: a private bucket (no public links), 50 MB per file (the free plan's limit).
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('dashcam', 'dashcam', false, 52428800, array['video/mp4'])
on conflict (id) do nothing;

drop policy if exists "glassdash device uploads clips" on storage.objects;
create policy "glassdash device uploads clips" on storage.objects for insert to authenticated
  with check (bucket_id = 'dashcam' and (select public.gd_role()) = 'device');
drop policy if exists "glassdash viewer reads clips" on storage.objects;
create policy "glassdash viewer reads clips" on storage.objects for select to authenticated
  using (bucket_id = 'dashcam' and (select public.gd_role()) = 'viewer');

-- Newest of each changing thing, for the dashboard.
create or replace view public.latest_snapshots with (security_invoker = true) as
  select distinct on (device, kind) * from public.snapshots order by device, kind, ts desc;
create or replace view public.latest_trip_tags with (security_invoker = true) as
  select distinct on (device, start_ts) * from public.trip_tags order by device, start_ts, synced_at desc;
grant select on public.latest_snapshots, public.latest_trip_tags to authenticated;
