import { useRef } from "react";
import type { Pt, Quad } from "../lib/scan/geometry";

interface Props {
  imageUrl: string;
  photoW: number;
  photoH: number;
  quad: Quad;
  onChange: (q: Quad) => void;
}

const HANDLE = 44; // touch-sized

/** Photo with the detected page outline; four draggable corners. Coordinates are photo pixels. */
export default function CornerEditor({ imageUrl, photoW, photoH, quad, onChange }: Props) {
  const boxRef = useRef<HTMLDivElement>(null);
  const dragging = useRef<number | null>(null);

  const toPhoto = (e: React.PointerEvent): Pt => {
    const r = boxRef.current!.getBoundingClientRect();
    return {
      x: Math.min(photoW, Math.max(0, ((e.clientX - r.left) / r.width) * photoW)),
      y: Math.min(photoH, Math.max(0, ((e.clientY - r.top) / r.height) * photoH)),
    };
  };

  const pct = (p: Pt) => ({ left: `${(p.x / photoW) * 100}%`, top: `${(p.y / photoH) * 100}%` });
  const points = quad.map((p) => `${(p.x / photoW) * 100},${(p.y / photoH) * 100}`).join(" ");

  return (
    <div
      ref={boxRef}
      className="relative select-none touch-none mx-auto"
      style={{ aspectRatio: `${photoW} / ${photoH}`, maxHeight: "70vh" }}
      onPointerMove={(e) => {
        if (dragging.current === null) return;
        const next = [...quad] as Quad;
        next[dragging.current] = toPhoto(e);
        onChange(next);
      }}
      onPointerUp={() => (dragging.current = null)}
      onPointerCancel={() => (dragging.current = null)}
    >
      <img src={imageUrl} alt="Your photo" className="absolute inset-0 w-full h-full object-contain" draggable={false} />
      <svg className="absolute inset-0 w-full h-full pointer-events-none" viewBox="0 0 100 100" preserveAspectRatio="none">
        <polygon points={points} fill="rgba(124,106,255,0.12)" stroke="#7c6aff" strokeWidth={0.4} vectorEffect="non-scaling-stroke" />
      </svg>
      {quad.map((p, i) => (
        <div
          key={i}
          role="slider"
          aria-label={["Top-left corner", "Top-right corner", "Bottom-right corner", "Bottom-left corner"][i]}
          aria-valuenow={Math.round(p.x)}
          tabIndex={0}
          className="absolute rounded-full border-2 border-accent bg-accent/30"
          style={{ ...pct(p), width: HANDLE, height: HANDLE, marginLeft: -HANDLE / 2, marginTop: -HANDLE / 2, cursor: "grab" }}
          onPointerDown={(e) => {
            (e.currentTarget.parentElement as HTMLElement).setPointerCapture(e.pointerId);
            dragging.current = i;
          }}
        />
      ))}
    </div>
  );
}
