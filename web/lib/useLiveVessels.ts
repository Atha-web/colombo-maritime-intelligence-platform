"use client";

import { useEffect, useRef, useState } from "react";
import { api, wsUrl } from "./api";
import type { MapVessel } from "./types";

export type LiveMode = "connecting" | "live" | "polling";

/**
 * Latest vessel positions. Uses the WebSocket for pushes and falls back to HTTP polling whenever the
 * socket is unavailable (PRD FR-035). The HTTP fetch also gives an immediate first paint.
 */
export function useLiveVessels() {
  const [vessels, setVessels] = useState<MapVessel[]>([]);
  const [mode, setMode] = useState<LiveMode>("connecting");
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const wsOpen = useRef(false);

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    const ctrl = new AbortController();

    const apply = (list: MapVessel[]) => { setVessels(list); setUpdatedAt(Date.now()); setError(null); };

    const poll = async () => {
      if (wsOpen.current || document.visibilityState !== "visible") return;
      try { apply((await api.map(ctrl.signal)).vessels); setMode((m) => (m === "live" ? m : "polling")); }
      catch (e) { if ((e as Error).name !== "AbortError") setError((e as Error).message); }
    };

    const connect = () => {
      if (disposed) return;
      try {
        socket = new WebSocket(wsUrl());
      } catch { setMode("polling"); return; }
      socket.onopen = () => { wsOpen.current = true; attempt = 0; setMode("live"); };
      socket.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "vessel_positions" && Array.isArray(msg.vessels)) apply(msg.vessels as MapVessel[]);
        } catch { /* ignore a malformed frame and keep the last good snapshot */ }
      };
      socket.onclose = () => {
        wsOpen.current = false;
        if (disposed) return;
        setMode("polling");
        attempt += 1;
        retry = setTimeout(connect, Math.min(30000, 2000 * 2 ** Math.min(attempt, 4)));
      };
      socket.onerror = () => socket?.close();
    };

    void poll();
    connect();
    const timer = setInterval(poll, 30000);
    return () => {
      disposed = true;
      ctrl.abort();
      clearInterval(timer);
      if (retry) clearTimeout(retry);
      socket?.close();
    };
  }, []);

  return { vessels, mode, updatedAt, error };
}
