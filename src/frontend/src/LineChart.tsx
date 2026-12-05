// Minimal SVG line chart: scales the API's series; draws, never derives, the numbers.
type Series = { name: string; color: string; values: number[] };

export function LineChart({ series, height = 220 }: { series: Series[]; height?: number }) {
  const width = 900;
  const pad = 40;
  const all = series.flatMap((s) => s.values).filter((v) => Number.isFinite(v));
  if (!all.length) return <p>No data.</p>;
  const lo = Math.min(...all);
  const hi = Math.max(...all);
  const n = Math.max(...series.map((s) => s.values.length));
  const x = (i: number) => pad + (i * (width - 2 * pad)) / Math.max(n - 1, 1);
  const y = (v: number) => height - pad - ((v - lo) / (hi - lo || 1)) * (height - 2 * pad);
  return (
    <div>
      <svg viewBox={`0 0 ${width} ${height}`} width="100%" role="img">
        <line x1={pad} y1={height - pad} x2={width - pad} y2={height - pad} stroke="#ccd" />
        <text x={4} y={y(hi) + 4} fontSize="11">{hi.toLocaleString("en-IN", { maximumFractionDigits: 0 })}</text>
        <text x={4} y={y(lo) + 4} fontSize="11">{lo.toLocaleString("en-IN", { maximumFractionDigits: 0 })}</text>
        <text x={pad} y={height - 20} fontSize="11">period 0</text>
        <text x={width - pad - 50} y={height - 20} fontSize="11">period {n - 1}</text>
        {series.map((s) => (
          <polyline key={s.name} fill="none" stroke={s.color} strokeWidth={2}
            points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")} />
        ))}
      </svg>
      <div className="legend">
        {series.map((s) => (
          <span key={s.name} style={{ color: s.color }}>■ {s.name}</span>
        ))}
      </div>
    </div>
  );
}
