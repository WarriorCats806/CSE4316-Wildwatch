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
  const deviceValue = latestDevice ? `${latestDevice.device_id} · last crossing ${timeOf(latestDevice.detected_at)}` : 'No Pi monitor uploads yet';
  return <section className="panel system-status-panel status-page-panel">
    <div className="status-panel-heading"><div><h3>System status</h3><p>{demoMode ? 'Database connectivity and device preview status' : 'Database connectivity and latest Pi monitor upload'}</p></div>{demoMode && <span className="sim-mini-tag">CAMERA AND AI PREVIEW</span>}</div>
    <div className="status-items">
      <StatusItem icon={<Database size={16} />} label="Database" value={demoMode ? 'Demo records' : databaseLoading ? 'Checking…' : databaseError ? 'Connection error' : 'Supabase connected'} tone={demoMode ? 'amber' : databaseError ? 'red' : 'green'} simulated={demoMode} />
      {demoMode
        ? <StatusItem icon={<Camera size={16} />} label="Camera feed" value="Browser preview · AI Analysis tab" tone="amber" simulated />
        : <StatusItem icon={<Camera size={16} />} label="Pi monitor" value={deviceValue} tone={latestDevice ? 'green' : 'slate'} simulated={false} />}
      <StatusItem icon={<Waves size={16} />} label="AI processing" value={demoMode ? 'Local preview only' : 'NanoDetector · Pi monitor / AI Analysis'} tone={demoMode ? 'amber' : 'slate'} simulated={demoMode} />
      <StatusItem icon={<Clock3 size={16} />} label="Last data refresh" value={lastRefresh ? new Date(lastRefresh).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' }) : 'Not refreshed yet'} tone="slate" simulated={demoMode} />
    </div>
    <p className="status-page-note">The Pi monitor’s latest crossing time is not a live heartbeat; a quiet road may go a long time without uploads. AI Analysis still provides browser camera preview and manual snapshot analysis. The monitor and browser preview use separate camera workflows; run them one at a time.</p>
  </section>;
}

function StatusItem({ icon, label, value, tone, simulated }: { icon: React.ReactNode; label: string; value: string; tone: string; simulated: boolean }) {
  return <div className="status-item"><span className={`status-item-icon status-${tone}`}>{icon}</span><div><span>{label}{simulated && <i className="status-sim-label">SIM</i>}</span><b>{value}</b></div><span className={`status-indicator indicator-${tone}`} /></div>;
}
