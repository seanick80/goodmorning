import { useCallback, useState } from "react";
import { useNetwork } from "../../hooks/useNetwork";
import NetworkHistory from "./NetworkHistory";
import historyStyles from "./NetworkHistory.module.css";
import StaleIndicator from "../StaleIndicator";
import WidgetCard from "../WidgetCard";
import styles from "./NetworkWidget.module.css";

function Sparkline({ history }) {
  if (!history || history.length < 2) return <span />;

  const width = 64;
  const height = 16;
  const rtts = history.map((h) => h.rtt_ms).filter((v) => v != null);
  const max = Math.max(...rtts, 1);
  const x = (i) => (i / (history.length - 1)) * width;
  const y = (v) => height - 1 - (v / max) * (height - 2);

  // Lift the pen across unreachable samples so drops show as gaps.
  let path = "";
  let penDown = false;
  history.forEach((h, i) => {
    if (h.rtt_ms == null) {
      penDown = false;
      return;
    }
    path += `${penDown ? "L" : "M"}${x(i).toFixed(1)},${y(h.rtt_ms).toFixed(1)}`;
    penDown = true;
  });

  return (
    <svg className={styles.sparkline} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
      <path className={styles.sparklinePath} d={path} />
      {history.map((h, i) =>
        h.loss_pct > 0 ? (
          <rect key={i} className={styles.lossMark} x={x(i) - 0.75} y={height - 3} width={1.5} height={3} />
        ) : null
      )}
    </svg>
  );
}

function formatMetric(target) {
  if (target.rtt_ms == null) return "down";
  const ms = `${Math.round(target.rtt_ms)} ms`;
  return target.loss_pct > 0 ? `${ms} · ${Math.round(target.loss_pct)}% loss` : ms;
}

function minutesAgo(iso) {
  return Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
}

function TargetRow({ target, wifi }) {
  return (
    <li className={styles.row} data-testid={`network-row-${target.target}`}>
      <span className={`${styles.dot} ${styles[target.status]}`} aria-label={target.status} />
      <span className={styles.label}>
        {target.label}
        {wifi?.node && (
          <span className={styles.detail}>
            {wifi.device === "TV" ? "" : `${wifi.device} `}via {wifi.node}
            {wifi.signal != null && ` · ${wifi.signal}%`}
          </span>
        )}
      </span>
      <span className={styles.metric}>{formatMetric(target)}</span>
      <Sparkline history={target.history} />
    </li>
  );
}

function RoamAlert({ wifi }) {
  const last = wifi.roams[wifi.roams.length - 1];
  return (
    <div className={styles.alert} role="alert">
      {last && `${wifi.device} switched ${last.from} → ${last.to} ${minutesAgo(last.at)} min ago`}
      {wifi.flapping && ` · ${wifi.roam_count_hour} switches in the last hour`}
    </div>
  );
}

function HistoryButton({ onClick }) {
  return (
    <button
      type="button"
      className={historyStyles.open}
      onClick={onClick}
      aria-label="Show network history"
      title="Show history"
    >
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 3v18h18" />
        <path d="M7 15l4-5 3 3 5-7" />
      </svg>
    </button>
  );
}

export default function NetworkWidget() {
  const { data, isLoading, isError } = useNetwork();
  const [historyOpen, setHistoryOpen] = useState(false);
  const closeHistory = useCallback(() => setHistoryOpen(false), []);

  if (isLoading) {
    return (
      <WidgetCard title="Network">
        <div className={styles.loading}>Checking network...</div>
      </WidgetCard>
    );
  }

  if (isError || !data?.targets?.length) {
    return (
      <WidgetCard title="Network">
        <div className={styles.error}>No network data yet</div>
      </WidgetCard>
    );
  }

  const { targets } = data;
  const wifi = data.wifi ?? [];
  const wifiByTarget = Object.fromEntries(wifi.map((w) => [w.target, w]));
  const alerting = wifi.filter((w) => w.recent_roam || w.flapping);
  const lan = targets.filter((t) => t.kind === "lan");
  const internet = targets.filter((t) => t.kind !== "lan");
  const latest = targets.reduce((a, t) => (t.checked_at > a ? t.checked_at : a), "");
  const cardClass = alerting.some((w) => w.flapping)
    ? styles.flapping
    : alerting.length
      ? styles.flash
      : "";

  return (
    <WidgetCard
      title="Network"
      titleExtra={
        <>
          <StaleIndicator fetchedAt={latest} thresholdMinutes={3} />
          <HistoryButton onClick={() => setHistoryOpen(true)} />
        </>
      }
      className={cardClass}
    >
      {alerting.map((w) => (
        <RoamAlert key={w.target} wifi={w} />
      ))}
      <ul className={styles.rows}>
        {lan.map((t) => (
          <TargetRow key={t.target} target={t} wifi={wifiByTarget[t.target]} />
        ))}
      </ul>
      {internet.length > 0 && <div className={styles.divider}>Streaming</div>}
      <ul className={styles.rows}>
        {internet.map((t) => (
          <TargetRow key={t.target} target={t} />
        ))}
      </ul>
      {historyOpen && <NetworkHistory onClose={closeHistory} />}
    </WidgetCard>
  );
}
