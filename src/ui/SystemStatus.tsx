import { Camera, Clock3, Database, Waves } from 'lucide-react';
import type { Detection } from '../types';

type Props = {
  databaseLoading: boolean;
  databaseError: boolean;
  demoMode: boolean;
  lastRefresh: string | null;
  latestDevice: Detection | null;
};

const timeOf = (date: string) => new Date(date).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

export default function SystemStatus({ databaseLoading, databaseError, demoMode, lastRefresh, latestDevice }: Props) {
  const deviceValue = latestDevice ? `${latestDevice.device_id} · last report ${timeOf(latestDevice.detected_at)}` : 'No Pi monitor uploads yet';
  return <section className="panel system-status-panel status-page-panel">
    <div className="status-panel-heading"><div><h3>System status</h3><p>{demoMode ? 'Database connectivity and device preview status' : 'Database connectivity and latest Pi monitor upload'}</p></div>{demoMode && <span className="sim-mini-tag">PREVIEW MODE</span>}</div>
    <div className="status-items">
      <StatusItem icon={<Database size={16} />} label="Database" value={demoMode ? 'Demo records' : databaseLoading ? 'Checking…' : databaseError ? 'Connection error' : 'Supabase connected'} tone={demoMode ? 'amber' : databaseError ? 'red' : 'green'} simulated={demoMode} />
      {demoMode
        ? <StatusItem icon={<Camera size={16} />} label="Camera feed" value="Pi monitor · Overview tab" tone="slate" simulated />
        : <StatusItem icon={<Camera size={16} />} label="Pi monitor" value={deviceValue} tone={latestDevice ? 'green' : 'slate'} simulated={false} />}
      <StatusItem icon={<Waves size={16} />} label="AI processing" value={demoMode ? 'Local preview only' : 'NanoDetector · Pi monitor / uploaded media'} tone={demoMode ? 'amber' : 'slate'} simulated={demoMode} />
      <StatusItem icon={<Clock3 size={16} />} label="Last data refresh" value={lastRefresh ? new Date(lastRefresh).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' }) : 'Not refreshed yet'} tone="slate" simulated={demoMode} />
    </div>
    <p className="status-page-note">The Pi monitor’s latest upload time is not a live heartbeat; a quiet road may go a long time without detections. The live camera feed is available on Overview while the Pi monitor is running. AI Analysis accepts uploaded media and does not open another camera.</p>
  </section>;
}

function StatusItem({ icon, label, value, tone, simulated }: { icon: React.ReactNode; label: string; value: string; tone: string; simulated: boolean }) {
  return <div className="status-item"><span className={`status-item-icon status-${tone}`}>{icon}</span><div><span>{label}{simulated && <i className="status-sim-label">SIM</i>}</span><b>{value}</b></div><span className={`status-indicator indicator-${tone}`} /></div>;
}
