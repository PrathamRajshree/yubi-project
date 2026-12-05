import { useEffect, useState } from "react";
import { api, Json } from "./api";
import { LineChart } from "./LineChart";
import { Stress } from "./Stress";

const fmt = (x: unknown, d = 4) => (typeof x === "number" ? x.toFixed(d) : String(x ?? "-"));
const money = (x: unknown) =>
  typeof x === "number" ? x.toLocaleString("en-IN", { maximumFractionDigits: 0 }) : "-";

function useHash(): string {
  const [h, setH] = useState(window.location.hash || "#/");
  useEffect(() => {
    const f = () => setH(window.location.hash || "#/");
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return h;
}

function useLoad<T>(fn: () => Promise<T>, deps: unknown[]): [T | null, string] {
  const [v, setV] = useState<T | null>(null);
  const [e, setE] = useState("");
  useEffect(() => {
    setV(null);
    fn().then(setV, (x) => setE(String(x)));
  }, deps);
  return [v, e];
}

export function App() {
  const hash = useHash();
  const [runs, runsErr] = useLoad(api.runs, []);
  const [runId, setRunId] = useState("");
  useEffect(() => {
    if (runs && runs.length && !runId) setRunId(runs[0].id);
  }, [runs]);
  const page = hash.split("/")[1] || "";
  return (
    <>
      <header>
        <strong>PortfoGuard</strong>
        <a href="#/" className={page === "" ? "on" : ""}>Overview</a>
        <a href="#/compliance" className={page === "compliance" ? "on" : ""}>Compliance</a>
        <a href="#/stress" className={page === "stress" ? "on" : ""}>Stress</a>
        <select value={runId} onChange={(e) => setRunId(e.target.value)}>
          {(runs ?? []).map((r) => (
            <option key={r.id} value={r.id}>
              {r.label} seed {r.seed} {r.allocator} {(r.scenarios ?? []).join("+")} ({r.status})
            </option>
          ))}
        </select>
      </header>
      <main>
        {runsErr && <p className="err">{runsErr}</p>}
        {runs && !runs.length && <p>No runs yet. Run <code>make run</code> first.</p>}
        {runId && page === "" && <Overview runId={runId} />}
        {runId && page === "client" && <Client runId={runId} cid={hash.split("/")[2]} />}
        {runId && page === "compliance" && <Compliance runId={runId} />}
        {page === "stress" && <Stress />}
      </main>
    </>
  );
}

function Kpi({ l, v, tone }: { l: string; v: unknown; tone?: "good" | "bad" }) {
  return (
    <div className={`kpi ${tone ?? ""}`}>
      <div className="v">{String(v ?? "-")}</div>
      <div className="l">{l}</div>
    </div>
  );
}

const zeroTone = (n: unknown) => (n === 0 ? "good" : "bad");

function Overview({ runId }: { runId: string }) {
  const [s, err] = useLoad(() => api.summary(runId), [runId]);
  const [ports] = useLoad(() => api.portfolios(runId), [runId]);
  if (err) return <p className="err">{err}</p>;
  if (!s) return <p>Loading…</p>;
  const rep = s.report ?? {};
  const c = rep.compliance ?? {};
  const m = rep.portfolio_median ?? {};
  return (
    <>
      <div className="kpis">
        <Kpi l="trade-induced breaches" v={c.trade_induced_breaches} tone={zeroTone(c.trade_induced_breaches)} />
        <Kpi l="unsuitable trades" v={c.unsuitable_trades} tone={zeroTone(c.unsuitable_trades)} />
        <Kpi l="ledger mismatches" v={c.ledger_mismatches} tone={zeroTone(c.ledger_mismatches)} />
        <Kpi l="uncured breaches" v={c.uncured_breaches} tone={zeroTone(c.uncured_breaches)} />
        <Kpi l="passive drift events (cured)" v={c.passive_drift_events} />
        <Kpi l="median invested ratio" v={fmt(m.invested_ratio, 3)} />
        <Kpi l="median tracking error" v={fmt(m.tracking_error, 4)} />
        <Kpi l="median total return" v={fmt(m.total_return, 4)} />
      </div>
      <section>
        <h2>Assets under management vs frictionless strategic benchmark</h2>
        <LineChart
          series={[
            { name: "portfolio NAV", color: "#2f6fde", values: s.aum.map((r: Json) => r.nav) },
            { name: "benchmark", color: "#9aa3b2", values: s.aum.map((r: Json) => r.bench_nav) },
          ]}
        />
      </section>
      <section>
        <h2>Run</h2>
        <p>
          hash <code>{s.run.run_hash}</code> · verifier clean:{" "}
          <span className={c.verifier_clean ? "ok" : "err"}>{String(c.verifier_clean)}</span>
        </p>
      </section>
      <section>
        <h2>Portfolios</h2>
        <table>
          <thead>
            <tr>
              <th>client</th><th className="n">NAV</th><th className="n">return</th>
              <th className="n">bench</th><th className="n">invested</th>
              <th className="n">TE</th><th className="n">max DD</th>
              <th className="n">passive</th><th className="n">uncured</th>
            </tr>
          </thead>
          <tbody>
            {(ports ?? []).map((p) => (
              <tr key={p.client_id}>
                <td><a href={`#/client/${p.client_id}`}>{p.name}</a></td>
                <td className="n">{money(p.final_nav)}</td>
                <td className="n">{fmt(p.total_return)}</td>
                <td className="n">{fmt(p.bench_return)}</td>
                <td className="n">{fmt(p.invested_ratio, 3)}</td>
                <td className="n">{fmt(p.tracking_error)}</td>
                <td className="n">{fmt(p.max_drawdown)}</td>
                <td className="n">{p.passive}</td>
                <td className="n">{p.uncured}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

function Client({ runId, cid }: { runId: string; cid: string }) {
  const [p, err] = useLoad(() => api.portfolio(runId, cid), [runId, cid]);
  if (err) return <p className="err">{err}</p>;
  if (!p) return <p>Loading…</p>;
  const mandate = p.mandates[p.mandates.length - 1]?.mandate ?? {};
  return (
    <>
      <h1 style={{ fontSize: "1.2rem" }}>{p.name}</h1>
      <div className="kpis">
        <Kpi l="capital" v={money(p.capital)} />
        <Kpi l="cash" v={money(p.cash)} />
        <Kpi l="risk score" v={mandate.risk_score} />
        <Kpi l="horizon (months)" v={mandate.horizon_months} />
      </div>
      <section>
        <h2>NAV vs benchmark</h2>
        <LineChart
          series={[
            { name: "NAV", color: "#2f6fde", values: p.performance.map((r: Json) => r.nav) },
            { name: "benchmark", color: "#9aa3b2", values: p.performance.map((r: Json) => r.bench_nav) },
          ]}
        />
      </section>
      <section>
        <h2>Mandate limits</h2>
        <code>{JSON.stringify(mandate.limits)}</code>
        <p>banned sectors: {(mandate.banned_sectors ?? []).join(", ") || "none"} · allowed classes:{" "}
          {(mandate.allowed_classes ?? []).join(", ")}</p>
      </section>
      <section>
        <h2>Holdings</h2>
        <table>
          <thead><tr><th>instrument</th><th>class</th><th>sector</th><th className="n">rating</th><th className="n">qty</th></tr></thead>
          <tbody>
            {p.holdings.map((h: Json) => (
              <tr key={h.instrument_id}>
                <td>{h.instrument_id}</td><td>{h.asset_class}</td><td>{h.sector}</td>
                <td className="n">{h.risk_rating}</td><td className="n">{h.qty}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        <h2>Breach events</h2>
        <table>
          <thead><tr><th className="n">period</th><th>class</th><th>rule</th><th className="n">excess</th></tr></thead>
          <tbody>
            {p.breaches.map((b: Json, i: number) => (
              <tr key={i}><td className="n">{b.period}</td><td>{b.class}</td><td>{b.rule_key}</td><td className="n">{fmt(b.excess, 5)}</td></tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        <h2>Decisions</h2>
        <table>
          <thead><tr><th className="n">period</th><th>purpose</th><th>verdict</th><th>cure</th><th>rules</th></tr></thead>
          <tbody>
            {p.decisions.map((d: Json, i: number) => (
              <tr key={i}>
                <td className="n">{d.period}</td><td>{d.purpose}</td>
                <td className={d.verdict === "APPROVE" ? "ok" : "err"}>{d.verdict}</td>
                <td>{String(d.cure_mode)}</td>
                <td><code>{d.rule_results.filter((r: Json) => !r.passed).map((r: Json) => r.code).join(", ")}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        <h2>Agent exchange</h2>
        <p>
          Allocation proposes, risk reviews (and may challenge), allocation revises at most twice,
          compliance has the final veto. Daily-monitor breaches appear on non-decision days.
        </p>
        <table>
          <thead><tr><th className="n">period</th><th className="n">day</th><th>agent</th><th>message</th><th>content</th></tr></thead>
          <tbody>
            {(p.agent_messages ?? []).map((m: Json, i: number) => (
              <tr key={i}>
                <td className="n">{m.period}</td><td className="n">{m.day}</td><td>{m.agent}</td>
                <td className={m.kind === "verdict" ? (m.body.approved ? "ok" : "err") : m.body.accepted === false ? "err" : ""}>
                  {m.kind}
                </td>
                <td><code>{summarise(m)}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        <h2>Trades</h2>
        <table>
          <thead><tr><th className="n">period</th><th>instrument</th><th>side</th><th className="n">qty</th><th className="n">price</th><th className="n">cost</th></tr></thead>
          <tbody>
            {p.trades.map((t: Json, i: number) => (
              <tr key={i}>
                <td className="n">{t.period}</td><td>{t.instrument_id}</td><td>{t.side}</td>
                <td className="n">{t.qty}</td><td className="n">{fmt(t.price, 2)}</td><td className="n">{fmt(t.cost, 2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

// One line per agent message: what was proposed, objected to or decided.
function summarise(m: Json): string {
  const b = m.body;
  const lines = (ls: Json[] | undefined) => (ls ?? []).map((l: Json[]) => `${l[1]} ${l[2]} ${l[0]}`).join(", ");
  if (m.kind === "proposal") {
    const r = b.revision ?? {};
    return `#${b.attempt}: ${lines(b.lines) || "nothing"}  (vol x${r.vol_scale ?? 1}, step ${r.step ?? 1}${r.freeze?.length ? `, frozen ${r.freeze.join(" ")}` : ""})`;
  }
  if (m.kind === "review")
    return b.accepted ? `#${b.attempt}: accepted` : `#${b.attempt}: ${b.objections.map((o: Json) => `${o.code} ${o.subject}`).join("; ")}`;
  if (m.kind === "verdict") return b.approved ? "approved" : `rejected: ${b.failed_codes.join(", ")}`;
  if (m.kind === "cure") return `sell-only: ${lines(b.lines)}`;
  if (m.kind === "breach") return Object.keys(b).join(", ");
  return b.reason ?? JSON.stringify(b);
}

function Compliance({ runId }: { runId: string }) {
  const [rej, err] = useLoad(() => api.rejections(runId), [runId]);
  const [ver, setVer] = useState<Json | string | null>(null);
  const [res, setRes] = useState<Json | string | null>(null);
  const [form, setForm] = useState({ client_id: "C001", instrument_id: "EQ-TECH-B", side: "BUY", qty: "1000000" });
  const submit = () => {
    const key = `ui-${form.client_id}-${form.instrument_id}-${form.side}-${form.qty}`;
    api
      .order(runId, key, {
        client_id: form.client_id,
        lines: [{ instrument_id: form.instrument_id, side: form.side, qty: Number(form.qty) }],
      })
      .then(setRes, (e) => setRes(String(e)));
  };
  return (
    <>
      <section>
        <h2>Submit a manual (possibly hostile) order</h2>
        <p>Goes through the same lock, compliance kernel and audit chain as the simulation.</p>
        {(["client_id", "instrument_id", "side", "qty"] as const).map((k) => (
          <label key={k} style={{ marginRight: "0.75rem" }}>
            {k}{" "}
            <input value={form[k]} size={12} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
          </label>
        ))}
        <button onClick={submit}>Submit order</button>
        {res && (
          <pre>{typeof res === "string" ? res : JSON.stringify(res, null, 1)}</pre>
        )}
      </section>
      <section>
        <h2>Independent verifier</h2>
        <button onClick={() => api.verify(runId).then(setVer, (e) => setVer(String(e)))}>Re-verify run</button>
        {ver && <pre>{typeof ver === "string" ? ver : JSON.stringify(ver, null, 1)}</pre>}
      </section>
      {err && <p className="err">{err}</p>}
      {rej && (
        <>
          <section>
            <h2>Rejections by rule</h2>
            <table>
              <thead><tr><th>rule</th><th className="n">count</th></tr></thead>
              <tbody>
                {rej.by_rule.map((r: Json) => (
                  <tr key={r.code}><td>{r.code}</td><td className="n">{r.n}</td></tr>
                ))}
              </tbody>
            </table>
          </section>
          <section>
            <h2>Rejected baskets (first 200)</h2>
            <table>
              <thead><tr><th>client</th><th className="n">period</th><th>purpose</th><th>failed rules</th></tr></thead>
              <tbody>
                {rej.items.map((i: Json, k: number) => (
                  <tr key={k}>
                    <td>{i.client_id}</td><td className="n">{i.period}</td><td>{i.purpose}</td>
                    <td><code>{i.rule_results.filter((r: Json) => !r.passed).map((r: Json) => `${r.code} ${r.detail}`).join("; ")}</code></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </>
      )}
    </>
  );
}
