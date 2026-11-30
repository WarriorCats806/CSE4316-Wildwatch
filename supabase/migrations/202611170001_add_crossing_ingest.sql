-- Crossing ingestion from monitoring devices (Raspberry Pi), project step 5.
--
-- * Adds the crossing fields the device sends to public.detections.
-- * public.device_tokens holds one SHA-256 fingerprint of each device's secret token.
--   It has row-level security and no policies, so the website/API cannot read it.
-- * public.ingest_crossings(device_id, token, records) is the only write path: it checks the
--   token, then inserts each record. An existing id is never overwritten, so a retried upload
--   cannot create a duplicate. Invalid records are rejected individually and reported back.
--
-- Run once in the Supabase SQL Editor, after 202610180001_create_detections.sql.
-- Safe to run again.

alter table public.detections
  add column if not exists event_type text,
  add column if not exists track_id integer,
  add column if not exists run_id text,
  add column if not exists device_id text,
  add column if not exists source_live boolean,
  add column if not exists warning_lead_s numeric(8,3);

create index if not exists detections_device_id_idx on public.detections (device_id);

create table if not exists public.device_tokens (
  device_id text primary key check (device_id ~ '^[A-Za-z0-9._-]{1,64}$'),
  token_sha256 text not null check (token_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  revoked_at timestamptz
);
alter table public.device_tokens enable row level security;
revoke all on public.device_tokens from anon, authenticated;

create or replace function public.ingest_crossings(p_device_id text, p_token text, p_records jsonb)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_hash text;
  v_rec jsonb;
  v_id uuid;
  v_rows integer;
  v_inserted text[] := '{}';
  v_duplicate text[] := '{}';
  v_rejected jsonb := '[]'::jsonb;
begin
  select token_sha256 into v_hash
    from public.device_tokens
   where device_id = p_device_id and revoked_at is null;
  if v_hash is null or p_token is null
     or v_hash <> encode(sha256(convert_to(p_token, 'UTF8')), 'hex') then
    raise exception 'unknown device or wrong token' using errcode = '28000';
  end if;
  if jsonb_typeof(p_records) is distinct from 'array' or jsonb_array_length(p_records) > 100 then
    raise exception 'p_records must be a JSON array of at most 100 records' using errcode = '22023';
  end if;

  for v_rec in select value from jsonb_array_elements(p_records) loop
    begin
      if v_rec->>'event_type' is distinct from 'crossing' then
        raise exception 'event_type must be "crossing"';
      end if;
      v_id := (v_rec->>'id')::uuid;
      insert into public.detections (
        id, detected_at, animal_class, confidence, location_label, warning_triggered,
        warning_triggered_at, image_url, notes, status,
        event_type, track_id, run_id, device_id, source_live, warning_lead_s
      ) values (
        v_id,
        (v_rec->>'detected_at')::timestamptz,
        left(v_rec->>'animal_class', 64),
        (v_rec->>'confidence')::numeric,
        left(v_rec->>'location_label', 200),
        (v_rec->>'warning_triggered')::boolean,
        (v_rec->>'warning_triggered_at')::timestamptz,
        null,
        left(v_rec->>'notes', 500),
        coalesce(left(v_rec->>'status', 32), 'new'),
        'crossing',
        (v_rec->>'track_id')::integer,
        left(v_rec->>'run_id', 200),
        p_device_id,  -- always the authenticated device, whatever the record says
        (v_rec->>'source_live')::boolean,
        (v_rec->>'warning_lead_s')::numeric
      )
      on conflict (id) do nothing;
      get diagnostics v_rows = row_count;
      if v_rows = 1 then
        v_inserted := v_inserted || v_id::text;
      else
        v_duplicate := v_duplicate || v_id::text;
      end if;
    exception when others then
      v_rejected := v_rejected || jsonb_build_object('id', v_rec->>'id', 'error', sqlerrm);
    end;
  end loop;

  return jsonb_build_object(
    'inserted', to_jsonb(v_inserted),
    'duplicate', to_jsonb(v_duplicate),
    'rejected', v_rejected
  );
end;
$$;

revoke all on function public.ingest_crossings(text, text, jsonb) from public;
grant execute on function public.ingest_crossings(text, text, jsonb) to anon, authenticated;

-- Make the API notice the new columns and function straight away.
notify pgrst, 'reload schema';
