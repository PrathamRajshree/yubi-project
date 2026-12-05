import { useState } from "react";
import { api, Json } from "./api";

// Scenario names are listed by the API's 422 message too; this list only seeds the checkboxes.
const SCENARIOS = [
  "equity_crash",
  "rate_shock",
  "single_name_gap",
  "halt",
  "spread_widening",
  "mandate_tightening",
];

const ROWS: [string, (r: Json) => unknown][] = [
  ["trade-induced breaches", (r) => r.compliance.trade_induced_breaches],
  ["unsuitable trades", (r) => r.compliance.unsuitable_trades],
  ["passive drift events", (r) => r.compliance.passive_drift_events],
  ["uncured breaches", (r) => r.compliance.uncured_breaches],
  ["ledger mismatches", (r) => r.compliance.ledger_mismatches],
  ["vol ceiling breaches (re-checked)", (r) => r.compliance.vol_ceiling_breaches],
  ["verifier clean", (r) => String(r.compliance.verifier_clean)],
  ["baskets / rejected", (r) => `${r.activity.baskets} / ${r.activity.rejected}`],
  ["cure baskets", (r) => r.activity.cure_baskets],
  ["median invested ratio", (r) => r.portfolio_median.invested_ratio],
  ["median total return", (r) => r.portfolio_median.total_return],
  ["median max drawdown", (r) => r.portfolio_median.max_drawdown],
  ["median ann. vol", (r) => r.portfolio_median.ann_vol],
  ["run hash", (r) => String(r.run_hash).slice(0, 12)],
];

export function Stress() {
  const [picked, setPicked] = useState<string[]>(["equity_crash"]);
  const [seed, setSeed] = useState("42");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Json | null>(null);
  const [err, setErr] = useState("");
  const toggle = (s: string) =>
    setPicked(picked.includes(s) ? picked.filter((x) => x !== s) : [...picked, s]);
  const run = () => {
    setBusy(true);
    setErr("");
    api
      .stress({ scenarios: picked, seed: Number(seed), periods: 24 })
      .then(setRes, (e) => setErr(String(e)))
      .finally(() => setBusy(false));
  };
  return (
    <>
      <section>
        <h2>Stress test: scenario vs unstressed twin (same seed, same engine)</h2>
        {SCENARIOS.map((s) => (
          <label key={s} style={{ marginRight: "1rem" }}>
            <input type="checkbox" checked={picked.includes(s)} onChange={() => toggle(s)} /> {s}
          </label>
        ))}
        <p>
          seed <input value={seed} size={6} onChange={(e) => setSeed(e.target.value)} />{" "}
          <button disabled={busy || !picked.length} onClick={run}>
            {busy ? "Running two 50 × 24 simulations…" : "Run"}
          </button>
        </p>
        {err && <p className="err">{err}</p>}
      </section>
      {res && (
        <section>
          <h2>
            {res.scenarios.join(" + ")} (shock lands before period {res.shock_period})
          </h2>
          <table>
            <thead>
              <tr><th>metric</th><th className="n">base</th><th className="n">stressed</th></tr>
            </thead>
            <tbody>
              {ROWS.map(([name, f]) => (
                <tr key={name}>
                  <td>{name}</td>
                  <td className="n">{String(f(res.base))}</td>
                  <td className="n">{String(f(res.stressed))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}
