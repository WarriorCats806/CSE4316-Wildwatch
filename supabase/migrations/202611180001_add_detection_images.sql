-- Crossing snapshots (PRD FR-13), project step 6.
--
-- * public.detection_images holds one small JPEG per crossing, as base64 text, in its own
--   table so the detections list stays light; the dashboard loads an image only when a
--   record is opened. Rows are removed with their crossing (on delete cascade).
-- * ingest_crossings is replaced: same checks as before, and when a record carries
--   image_jpeg_base64 the image is validated (real base64, JPEG header, at most ~300 KB)
--   and stored. An invalid image rejects that record, as any other invalid field does.
--
-- Run once in the Supabase SQL Editor, after 202611170001_add_crossing_ingest.sql.
-- Safe to run again.

create table if not exists public.detection_images (
  detection_id uuid primary key references public.detections (id) on delete cascade,
  mime_type text not null default 'image/jpeg' check (mime_type = 'image/jpeg'),
  width integer check (width between 1 and 4096),
  height integer check (height between 1 and 4096),
  image_base64 text not null check (length(image_base64) <= 400000),
  created_at timestamptz not null default now()
);

alter table public.detection_images enable row level security;

-- Keep image visibility aligned with the authenticated detections table.
drop policy if exists "Public can read detection images" on public.detection_images;
drop policy if exists "Authenticated users can read detection images" on public.detection_images;
create policy "Authenticated users can read detection images"
  on public.detection_images for select
  to authenticated
  using (true);
revoke all on public.detection_images from anon;
grant select on public.detection_images to authenticated;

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
  v_image text;
  v_bytes bytea;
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

      v_image := v_rec->>'image_jpeg_base64';
      if v_image is not null then
        if length(v_image) > 400000 then
          raise exception 'image is larger than 300 KB';
        end if;
        v_bytes := decode(v_image, 'base64');  -- fails on anything that is not base64
        if substring(v_bytes from 1 for 3) <> '\xffd8ff'::bytea then
          raise exception 'image is not a JPEG';
        end if;
      end if;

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

      if v_image is not null then
        insert into public.detection_images (detection_id, width, height, image_base64)
        values (v_id, (v_rec->>'image_width')::integer, (v_rec->>'image_height')::integer, v_image)
        on conflict (detection_id) do nothing;
      end if;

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

notify pgrst, 'reload schema';
