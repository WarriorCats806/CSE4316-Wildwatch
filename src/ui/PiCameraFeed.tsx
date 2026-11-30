import { useState } from 'react';
import { Camera, CircleAlert, Radio, RefreshCw } from 'lucide-react';

const cameraUrl = (import.meta.env.VITE_PI_CAMERA_STREAM_URL || 'http://127.0.0.1:8765').replace(/\/$/, '');

type CameraState = 'offline' | 'connecting' | 'live' | 'error';

export default function PiCameraFeed() {
  const [state, setState] = useState<CameraState>('offline');
  const [streamUrl, setStreamUrl] = useState('');
  const [message, setMessage] = useState('');

  const connect = async () => {
    setState('connecting');
    setMessage('');
    setStreamUrl('');
    try {
      const response = await fetch(`${cameraUrl}/health`, {
        cache: 'no-store',
        targetAddressSpace: 'loopback',
      } as RequestInit);
      if (!response.ok) throw new Error('The Pi camera service did not respond.');
      const health = await response.json() as { active?: boolean; frame_ready?: boolean };
      if (!health.active) throw new Error('The Raspberry Pi camera monitor is stopped.');
      setStreamUrl(`${cameraUrl}/stream.mjpg?start=${Date.now()}`);
      setState('live');
      setMessage(health.frame_ready ? '' : 'Waiting for NanoDetector’s first camera frame…');
    } catch (reason) {
      setState('error');
      setMessage(reason instanceof Error
        ? `${reason.message} Start the Pi monitor, then connect again. Allow local-network access if the browser asks.`
        : 'Could not connect to the Raspberry Pi camera monitor.');
    }
  };

  const disconnect = () => {
    setStreamUrl('');
    setMessage('');
    setState('offline');
  };

  return <div className="pi-camera-feed" aria-label="Raspberry Pi camera feed">
    {state === 'live' && streamUrl
      ? <img src={streamUrl} alt="Live annotated camera feed from the Raspberry Pi monitor" onLoad={() => setMessage('')} onError={() => {
          setState('error');
          setMessage('The Pi camera stream stopped. Check the monitor terminal and reconnect.');
          setStreamUrl('');
        }} />
      : <div className="pi-camera-placeholder"><Camera size={28} /><b>{state === 'connecting' ? 'Connecting to Raspberry Pi…' : state === 'error' ? 'Pi camera unavailable' : 'Pi camera is disconnected'}</b><span>{state === 'offline' ? 'Run the Raspberry Pi monitor to view its live camera here.' : message}</span>{state === 'connecting' && <span className="spinner" aria-label="Connecting" />}</div>}
    {message && state === 'live' && <p className="pi-camera-message" role="status">{message}</p>}
    <div className="pi-camera-controls">
      <span className={`pi-camera-state ${state === 'live' ? 'is-live' : ''}`}><i />{state === 'live' ? 'PI CAMERA LIVE' : state === 'connecting' ? 'CONNECTING' : state === 'error' ? <><CircleAlert size={12} /> OFFLINE</> : <><Radio size={12} /> DISCONNECTED</>}</span>
      {state === 'live'
        ? <button className="button button-secondary" onClick={disconnect}>Disconnect</button>
        : <button className="button button-secondary" onClick={() => void connect()} disabled={state === 'connecting'}><RefreshCw size={13} />{state === 'error' ? 'Reconnect' : 'Connect Pi camera'}</button>}
    </div>
  </div>;
}

