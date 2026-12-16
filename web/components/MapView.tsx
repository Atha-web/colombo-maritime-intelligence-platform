"use client";

import dynamic from "next/dynamic";

// MapLibre needs `window` and WebGL, so the map is only ever rendered in the browser.
const MapView = dynamic(() => import("./VesselMap"), {
  ssr: false,
  loading: () => <div className="map-frame" style={{ height: 520 }}><div className="map-loading">Loading map…</div></div>,
});

export default MapView;
