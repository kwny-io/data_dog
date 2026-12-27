"use client";

import { useEffect, useRef, useState } from "react";
import { renderer } from "@/lib/go2-renderer";

export function ReferencePose() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let cancelled = false;
    let view: Awaited<ReturnType<typeof renderer>> | undefined;
    const node = canvas.current!;
    // Defer setup past React's development-mode mount/unmount check.
    const frame = requestAnimationFrame(async () => {
      try {
        const model = await renderer(node);
        if (cancelled) return model.dispose();
        view = model;
        model.draw({
          points: [],
          yaw: -0.65,
          elevation: 0.28,
          channel: "temperature",
          selected: "",
        });
        setReady(true);
      } catch {
        // The static drawing also works on machines without WebGL.
        if (!cancelled) setReady(false);
      }
    });
    return () => {
      cancelled = true;
      cancelAnimationFrame(frame);
      view?.dispose();
    };
  }, []);
  return (
    <div className="dd-pose" aria-hidden>
      <div className="dd-floor" />
      {!ready && (
        <svg
          viewBox="0 0 300 200"
          className="dd-sketch"
          stroke="#bcdaff"
          strokeWidth="2"
          strokeLinejoin="round"
        >
          <g fill="#4c6e9e">
            <path d="M107 60 71 104l30 64h9l-22-62 34-38zM214 65l-36 47 27 61h9l-20-58 32-40z" />
            <path d="m50 60 37-21 134 7 20 19-1 30-39 15-136-15z" fill="#94add2" />
            <path d="m50 60 132 7 20 14-1 29L65 95z" fill="#d2e4fc" />
            <path d="M182 67l39-21 20 19-39 16z" fill="#799acc" />
            <path d="m207 85 28-13v17l-28 11z" fill="#102548" />
            <path
              d="M82 85 56 123l26 58h-9l-34-59 25-47zm106 9-30 36 25 58h-9l-34-59 30-46z"
              fill="#617fa9"
            />
            <circle cx="74" cy="82" r="18" />
            <circle cx="74" cy="82" r="10" fill="#213b62" />
            <circle cx="178" cy="91" r="18" />
            <circle cx="178" cy="91" r="10" fill="#213b62" />
            <circle cx="48" cy="122" r="7" />
            <circle cx="149" cy="130" r="7" />
            <path d="M100 74l50 3m-50 5 31 2" stroke="#58729c" />
            <path d="m214 88 13-6" stroke="#65e6ff" strokeWidth="4" />
          </g>
        </svg>
      )}
      <canvas ref={canvas} width={780} height={525} />
    </div>
  );
}
