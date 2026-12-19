import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchNetworkHistory } from "../../api/network";
import styles from "./NetworkHistory.module.css";

export const AUTO_CLOSE_MS = 20_000;

const RANGES = [
  { hours: 24, label: "24 hours" },
  { hours: 168, label: "7 days" },
];

const COLOURS = {
  router: "#60a5fa",
  satellite: "#a78bfa",
  tv: "#f472b6",
  cloudflare: "#94a3b8",
  netflix: "#f87171",
  disney: "#38bdf8",
  prime: "#facc15",
  cpu: "#fb923c",
};

const W = 640;
const H = 150;
const PAD = { left: 40, right: 8, top: 8, bottom: 22 };

function niceMax(values, floor) {
  const max = Math.max(floor, ...values.filter((v) => v != null));
  const step = 10 ** Math.floor(Math.log10(max));
  return Math.ceil(max / step) * step;
}

function timeLabel(date, hours) {
  return hours > 24
    ? date.toLocaleDateString([], { weekday: "short", day: "numeric" })
    : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function LineChart({ title, unit, lines, losses, start, bucketMinutes, hours, max }) {
  const n = lines[0]?.values.length ?? 0;
  if (n < 2) return null;

  const top = max ?? niceMax(lines.flatMap((l) => l.values), 10);
  const x = (i) => PAD.left + (i / (n - 1)) * (W - PAD.left - PAD.right);
  const y = (v) => PAD.top + (1 - v / top) * (H - PAD.top - PAD.bottom);
  const at = (i) => new Date(new Date(start).getTime() + i * bucketMinutes * 60_000);

  // Lift the pen across empty buckets so gaps in data show as gaps.
  const path = (values) => {
    let d = "";
    let penDown = false;
    values.forEach((v, i) => {
      if (v == null) {
        penDown = false;
        return;
      }
      d += `${penDown ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      penDown = true;
    });
    return d;
  };

  const ticks = [0, Math.round(n / 2), n - 1];

  return (
    <figure className={styles.chart} aria-label={title}>
      <figcaption className={styles.chartTitle}>
        <strong>
          {title} · {unit}
        </strong>
        {lines.map((l) => (
          <span key={l.key} className={styles.legendItem}>
            <span className={styles.swatch} style={{ background: l.colour }} />
            {l.label}
          </span>
        ))}
      </figcaption>
      <svg className={styles.svg} viewBox={`0 0 ${W} ${H}`} role="img">
        {[0, 0.5, 1].map((f) => (
          <g key={f}>
            <line className={styles.grid} x1={PAD.left} x2={W - PAD.right} y1={y(top * f)} y2={y(top * f)} />
            <text className={styles.axis} x={PAD.left - 6} y={y(top * f) + 4} textAnchor="end">
              {Math.round(top * f)}
            </text>
          </g>
        ))}
        {ticks.map((i, k) => (
          <text
            key={i}
            className={styles.axis}
            x={x(i)}
            y={H - 6}
            textAnchor={k === 0 ? "start" : k === 2 ? "end" : "middle"}
          >
            {timeLabel(at(i), hours)}
          </text>
        ))}
        {losses?.map((lost, i) =>
          lost ? (
            <rect key={i} className={styles.lossMark} x={x(i) - 1} y={H - PAD.bottom - 4} width={2} height={4}>
              <title>Packet loss</title>
            </rect>
          ) : null
        )}
        {lines.map((l) => (
          <path key={l.key} className={styles.line} d={path(l.values)} stroke={l.colour} />
        ))}
      </svg>
    </figure>
  );
}

function Charts({ data }) {
  const pick = (kind) =>
    data.series
      .filter((s) => (kind === "lan" ? s.kind === "lan" : s.kind !== "lan"))
      .map((s) => ({ key: s.target, label: s.label, colour: COLOURS[s.target] ?? "#e5e7eb", values: s.rtt_ms, loss: s.loss_pct }));
  const anyLoss = (lines) =>
    lines[0]?.values.map((_, i) => lines.some((l) => (l.loss[i] ?? 0) > 0)) ?? [];

  const home = pick("lan");
  const internet = pick("internet");
  const common = { start: data.start, bucketMinutes: data.bucket_minutes, hours: data.hours };
  const hasCpu = data.router_cpu.some((v) => v != null);

  return (
    <>
      <LineChart title="Home network" unit="ms" lines={home} losses={anyLoss(home)} {...common} />
      <LineChart title="Streaming" unit="ms" lines={internet} losses={anyLoss(internet)} {...common} />
      {hasCpu && (
        <LineChart
          title="Router CPU"
          unit="%"
          lines={[{ key: "cpu", label: "CPU", colour: COLOURS.cpu, values: data.router_cpu }]}
          max={100}
          {...common}
        />
      )}
      <p className={styles.note}>
        Averages over {data.bucket_minutes} minutes. Red marks show packet loss. Gaps are times with
        no data.
      </p>
    </>
  );
}

export default function NetworkHistory({ onClose }) {
  const [hours, setHours] = useState(24);
  const { data, isLoading, isError } = useQuery({
    queryKey: ["network-history", hours],
    queryFn: () => fetchNetworkHistory(hours),
  });

  // Restarts when the range changes, so a viewer who switches gets the full time.
  useEffect(() => {
    const id = setTimeout(onClose, AUTO_CLOSE_MS);
    return () => clearTimeout(id);
  }, [onClose, hours]);

  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return createPortal(
    <div className={styles.backdrop} onClick={onClose}>
      <div
        className={styles.dialog}
        role="dialog"
        aria-modal="true"
        aria-label="Network history"
        onClick={(e) => e.stopPropagation()}
      >
        <div className={styles.header}>
          <h2>Network history</h2>
          <div className={styles.range}>
            {RANGES.map((r) => (
              <button key={r.hours} type="button" aria-pressed={hours === r.hours} onClick={() => setHours(r.hours)}>
                {r.label}
              </button>
            ))}
          </div>
          <button type="button" className={styles.close} onClick={onClose} aria-label="Close network history">
            {"\u2715"}
          </button>
        </div>
        {isLoading && <p className={styles.status}>Loading history...</p>}
        {isError && <p className={styles.status}>Could not load history.</p>}
        {data && <Charts data={data} />}
      </div>
    </div>,
    document.body
  );
}
