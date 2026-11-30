import { Camera, Lightbulb, Shield, Sparkles } from 'lucide-react';
import type { Detection } from '../types';
import type { CrossingRisk } from '../simulator';
import PiCameraFeed from './PiCameraFeed';

type Props = {
  records: Detection[];
};

export default function DemoFeatures(props: Props) {
  const risk: CrossingRisk = 'high';
  const warningOn = true;

  return <section className="demo-suite" aria-label="Wildlife simulation demo">
    <div className="demo-suite-heading"><div><div className="eyebrow"><span className="eyebrow-line" />PRODUCT PREVIEW</div><h2>Crossing monitor <span className="sim-tag"><Sparkles size={12} />SAMPLE DATA</span></h2><p>Static mockup with fictional wildlife activity to illustrate a possible monitoring dashboard.</p></div></div>

    <div className="demo-top-grid">
      <section className="panel crossing-overview-panel">
        <div className="demo-panel-title"><div className="panel-title-icon"><Camera size={16} /></div><div><h3>Raspberry Pi monitor</h3><p>Live annotated camera feed</p></div><span className="sim-mini-tag">LOCAL DEVICE</span></div>
        <PiCameraFeed />
      </section>

      <div className="demo-side-stack">
        <section className={`risk-panel risk-${risk}`} aria-label="Current sample camera detection has high crossing risk">
          <div className="risk-panel-head"><div><span className="risk-kicker">CURRENT CAMERA DETECTION</span><span className="sim-mini-tag">SAMPLE</span></div><Shield size={17} /></div>
          <div className="risk-value-row"><strong>{risk.toUpperCase()}</strong><span>White-tailed deer · 7 m · approaching</span></div>
          <div className="risk-meter"><i className="meter-high" /></div>
          <p>Camera 01 sample at 7:30 PM · animal approaching the roadway.</p>
        </section>
        <section className="panel warning-light-panel">
          <div className="warning-light-visual" aria-label="Virtual warning light warning shown in static sample preview">
            <span className={`lamp lamp-red ${warningOn ? 'lamp-lit' : ''}`} /><span className="lamp lamp-amber" /><span className="lamp lamp-green" />
          </div>
          <div className="warning-light-copy"><span>CURRENT CAMERA WARNING STATE</span><b className="warning-on-text">Warning active · sample</b><small>Static preview · no hardware control</small></div>
          <Lightbulb size={16} className="lightbulb-icon" />
        </section>
      </div>
    </div>

    <div className="demo-map-analytics-grid">
      <div className="analytics-stack">
        <section className="panel analytics-panel"><div className="analytics-heading"><div><h3>Detection analytics</h3><p>Sample record activity by date and animal type</p></div><span className="sim-mini-tag">PREVIEW</span></div>
          <Analytics records={props.records} />
        </section>
      </div>
    </div>
    <div className="simulation-footnote"><Sparkles size={13} />Sample animal-risk levels are fictional product-preview content; live video comes only from the Raspberry Pi monitor.</div>
  </section>;
}

function Analytics({ records }: { records: Detection[] }) {
  const week = Array.from({ length: 7 }, (_, offset) => {
    const date = new Date(); date.setHours(0, 0, 0, 0); date.setDate(date.getDate() - (6 - offset));
    const sameDay = (record: Detection) => new Date(record.detected_at).toDateString() === date.toDateString();
    return { day: date.toLocaleDateString(undefined, { weekday: 'short' }), saved: records.filter(sameDay).length, warnings: records.filter((r) => sameDay(r) && r.warning_triggered === true).length };
  });
  const animals = [...new Set(records.map((r) => r.animal_class).filter((value): value is string => Boolean(value)))].map((animal) => ({ animal, count: records.filter((r) => r.animal_class === animal).length })).sort((a, b) => b.count - a.count).slice(0, 4);
  const maxDay = Math.max(1, ...week.map((day) => day.saved));
  const maxAnimal = Math.max(1, ...animals.map((item) => item.count));
  const maxWarn = Math.max(1, ...week.map((day) => day.warnings));
  return <div className="analytics-charts">
    <div className="mini-chart"><div className="mini-chart-title"><b>Detections over time</b><span>7 days</span></div><div className="mini-bars">{week.map((day) => <div className="mini-bar-group" key={day.day}><div className="mini-bar-pair"><i className="saved-bar" style={{ height: `${Math.max(day.saved ? 3 : 0, day.saved / maxDay * 34)}px` }} title={`Records: ${day.saved}`} /></div><small>{day.day}</small></div>)}</div></div>
    <div className="mini-chart"><div className="mini-chart-title"><b>By animal type</b><span>{records.length} total</span></div><div className="animal-analytics">{animals.length === 0 ? <span className="mini-empty">No classified animals</span> : animals.map((item) => <div className="animal-analytics-row" key={item.animal}><span>{item.animal.split(' ')[0]}</span><div><i className="saved-bar" style={{ width: `${item.count / maxAnimal * 100}%` }} /></div><b>{item.count}</b></div>)}</div></div>
    <div className="mini-chart"><div className="mini-chart-title"><b>Warning events</b><span>{records.filter((r) => r.warning_triggered).length} total</span></div><div className="mini-bars warning-bars">{week.map((day) => <div className="mini-bar-group" key={day.day}><div className="mini-bar-pair"><i className="saved-warning-bar" style={{ height: `${Math.max(day.warnings ? 3 : 0, day.warnings / maxWarn * 34)}px` }} title={`Warning events: ${day.warnings}`} /></div><small>{day.day}</small></div>)}</div></div>
    <div className="analytics-legend"><span><i className="saved-bar" />{isDemoRecords(records) ? 'Sample records' : 'Database records'}</span></div>
  </div>;
}

function isDemoRecords(records: Detection[]): boolean {
  return records.some((record) => record.id.startsWith('demo-'));
}
