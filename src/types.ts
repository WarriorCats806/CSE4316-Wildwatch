export type Detection = {
  id: string;
  detected_at: string;
  animal_class: string | null;
  confidence: number | null;
  location_label: string | null;
  warning_triggered: boolean | null;
  warning_triggered_at: string | null;
  image_url: string | null;
  notes: string | null;
  status: string | null;
  event_type?: string | null;
  track_id?: number | null;
  run_id?: string | null;
  device_id?: string | null;
  source_live?: boolean | null;
  warning_lead_s?: number | null;
};

export function warningLeadText(record: Detection): string | null {
  if (record.event_type !== 'crossing') return null;
  if (record.warning_lead_s === null || record.warning_lead_s === undefined) {
    return record.warning_triggered ? 'Warned · lead time not recorded' : 'No warning before the crossing';
  }
  return `${Number(record.warning_lead_s).toFixed(1)} s before the crossing`;
}

export function latestDeviceRecord(records: Detection[]): Detection | null {
  return records
    .filter((record) => Boolean(record.device_id))
    .reduce<Detection | null>((newest, record) => !newest || Date.parse(record.detected_at) > Date.parse(newest.detected_at) ? record : newest, null);
}

export function imageDataUrl(row: { image_base64?: string | null; mime_type?: string | null } | undefined | null): string | null {
  if (!row?.image_base64 || row.mime_type !== 'image/jpeg' || !/^[A-Za-z0-9+/]+={0,2}$/.test(row.image_base64)) return null;
  return `data:image/jpeg;base64,${row.image_base64}`;
}

export type DetectionFilters = {
  search: string;
  animal: string;
  warning: string;
  from: string;
  to: string;
  minConfidence: string;
  maxConfidence: string;
};

export const EMPTY_FILTERS: DetectionFilters = {
  search: '', animal: '', warning: '', from: '', to: '', minConfidence: '', maxConfidence: '',
};

export function isValidDetection(record: Detection): boolean {
  return Boolean(record.id && record.detected_at && !Number.isNaN(Date.parse(record.detected_at)))
    && (record.confidence === null || (Number.isFinite(record.confidence) && record.confidence >= 0 && record.confidence <= 1));
}

export function filterDetections(records: Detection[], filters: DetectionFilters): Detection[] {
  const query = filters.search.trim().toLowerCase();
  const lower = filters.minConfidence === '' ? null : Number(filters.minConfidence) / 100;
  const upper = filters.maxConfidence === '' ? null : Number(filters.maxConfidence) / 100;
  return records.filter((record) => {
    const searchable = `${record.animal_class ?? ''} ${record.location_label ?? ''} ${record.notes ?? ''}`.toLowerCase();
    const date = new Date(record.detected_at);
    if (query && !searchable.includes(query)) return false;
    if (filters.animal && record.animal_class !== filters.animal) return false;
    if (filters.warning === 'yes' && record.warning_triggered !== true) return false;
    if (filters.warning === 'no' && record.warning_triggered !== false) return false;
    if (filters.from && date < new Date(`${filters.from}T00:00:00`)) return false;
    if (filters.to && date > new Date(`${filters.to}T23:59:59.999`)) return false;
    if (record.confidence === null && (lower !== null || upper !== null)) return false;
    if (lower !== null && record.confidence! < lower) return false;
    if (upper !== null && record.confidence! > upper) return false;
    return true;
  }).sort((a, b) => Date.parse(b.detected_at) - Date.parse(a.detected_at));
}
