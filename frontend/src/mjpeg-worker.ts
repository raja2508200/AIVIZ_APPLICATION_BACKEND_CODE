/**
 * mjpeg-worker.ts — SharedWorker for MJPEG stream sharing.
 *
 * Architecture
 * ─────────────
 * One SharedWorker instance runs per page origin.
 * Multiple browser tabs / windows share this single worker instance.
 *
 * For each camera:
 *   - ONE fetch() connection is opened to the backend MJPEG endpoint.
 *   - Incoming bytes are parsed for JPEG SOI/EOI markers (FF D8 … FF D9).
 *   - Each complete JPEG frame is sent as an ArrayBuffer to ALL subscriber ports.
 *   - When all tabs unsubscribe, the fetch is aborted and the stream is closed.
 *
 * Cross-tab sharing:
 *   - Same machine, multiple tabs → ONE HTTP connection total regardless of tabs.
 *   - Different machines on LAN  → Each machine opens its own connection, but the
 *     backend still only encodes once per frame (queue broadcaster).
 *
 * Messages to worker:   { type: 'subscribe',   cameraId, url }
 *                        { type: 'unsubscribe', cameraId }
 * Messages from worker: { type: 'frame',        cameraId, data: ArrayBuffer }
 *                        { type: 'status',       cameraId, connected: boolean }
 */

// Vite compiles worker files under the main tsconfig (lib: DOM) so 'self' is
// typed as Window. Cast it to the correct SharedWorker global scope type.
/* eslint-disable @typescript-eslint/no-explicit-any */
const sw = (self as any) as {
  onconnect: ((ev: MessageEvent) => void) | null;
};

interface StreamEntry {
  url: string;
  abort: AbortController;
  subscribers: Set<MessagePort>;
  lastFrame: ArrayBuffer | null;
  reconnectTimer: ReturnType<typeof setTimeout> | null;
}

const streams = new Map<string, StreamEntry>();

// ── Port lifecycle ──────────────────────────────────────────────────────────

sw.onconnect = (ev: MessageEvent) => {
  const port: MessagePort = ev.ports[0];
  port.start();

  port.onmessage = (e: MessageEvent) => {
    const { type, cameraId, url } = e.data as {
      type: string; cameraId: string; url: string;
    };
    if (type === 'subscribe')   subscribe(cameraId, url, port);
    if (type === 'unsubscribe') unsubscribe(cameraId, port);
  };
};

// ── Subscribe / Unsubscribe ─────────────────────────────────────────────────

function subscribe(cameraId: string, url: string, port: MessagePort) {
  let entry = streams.get(cameraId);

  if (!entry) {
    const abort = new AbortController();
    entry = { url, abort, subscribers: new Set(), lastFrame: null, reconnectTimer: null };
    streams.set(cameraId, entry);
    fetchStream(cameraId);
  }

  entry.subscribers.add(port);

  // Send the last known frame immediately so the tab renders something right away.
  if (entry.lastFrame) {
    safeSend(port, { type: 'frame', cameraId, data: entry.lastFrame });
  }
  safeSend(port, { type: 'status', cameraId, connected: true });
}

function unsubscribe(cameraId: string, port: MessagePort) {
  const entry = streams.get(cameraId);
  if (!entry) return;
  entry.subscribers.delete(port);
  if (entry.subscribers.size === 0) {
    if (entry.reconnectTimer !== null) clearTimeout(entry.reconnectTimer);
    entry.abort.abort();
    streams.delete(cameraId);
  }
}

function safeSend(port: MessagePort, msg: object) {
  try { port.postMessage(msg); } catch { /* tab closed */ }
}

function broadcastFrame(cameraId: string, buf: ArrayBuffer) {
  const entry = streams.get(cameraId);
  if (!entry) return;
  entry.lastFrame = buf;
  const ports = [...entry.subscribers];
  for (const port of ports) {
    // Each port needs its own copy (structured clone, ~30-100 KB per JPEG).
    safeSend(port, { type: 'frame', cameraId, data: buf.slice(0) });
  }
}

// ── MJPEG fetch + parser ────────────────────────────────────────────────────

async function fetchStream(cameraId: string): Promise<void> {
  const entry = streams.get(cameraId);
  if (!entry) return;

  const { url, abort } = entry;

  try {
    const res = await fetch(url, {
      signal: abort.signal,
      headers: { 'Cache-Control': 'no-cache' },
    });

    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const parser = new MjpegParser();

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const frames = parser.push(value);
      for (const frame of frames) {
        broadcastFrame(cameraId, frame.buffer as ArrayBuffer);
      }
    }
  } catch (err: unknown) {
    if ((err as { name?: string }).name === 'AbortError') return;

    const e = streams.get(cameraId);
    if (e && e.subscribers.size > 0) {
      e.reconnectTimer = setTimeout(() => {
        const e2 = streams.get(cameraId);
        if (e2 && e2.subscribers.size > 0) {
          e2.abort = new AbortController();
          e2.reconnectTimer = null;
          fetchStream(cameraId);
        }
      }, 2000);
    }
  }
}

// ── MJPEG frame parser ──────────────────────────────────────────────────────
// Scans the byte stream for JPEG SOI (FF D8) and EOI (FF D9) markers.
// Robust against partial/fragmented reads from the browser's fetch stream reader.

class MjpegParser {
  private buf = new Uint8Array(0);

  push(chunk: Uint8Array): Uint8Array[] {
    const next = new Uint8Array(this.buf.length + chunk.length);
    next.set(this.buf, 0);
    next.set(chunk, this.buf.length);
    this.buf = next;

    const frames: Uint8Array[] = [];
    let offset = 0;

    while (offset < this.buf.length - 1) {
      const soi = this.find(0xFF, 0xD8, offset);
      if (soi === -1) { offset = this.buf.length - 1; break; }

      const eoi = this.find(0xFF, 0xD9, soi + 2);
      if (eoi === -1) { offset = soi; break; }

      frames.push(this.buf.slice(soi, eoi + 2));
      offset = eoi + 2;
    }

    this.buf = this.buf.slice(offset);
    return frames;
  }

  private find(b0: number, b1: number, from: number): number {
    for (let i = from; i < this.buf.length - 1; i++) {
      if (this.buf[i] === b0 && this.buf[i + 1] === b1) return i;
    }
    return -1;
  }
}
