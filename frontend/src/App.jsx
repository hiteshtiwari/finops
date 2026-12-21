import React, { useEffect, useMemo, useState } from "react";
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, Tooltip, Legend, CartesianGrid, ResponsiveContainer,
} from "recharts";

const COLORS = ["#2f6fed", "#e8590c", "#2b8a3e", "#9c36b5", "#c92a2a", "#0b7285", "#a68b00", "#5f3dc4", "#868e96"];
let currencyCode = "USD"; // set per render from the currency toggle
const money = (n) => (n == null ? "-" : n.toLocaleString(undefined, { style: "currency", currency: currencyCode, maximumFractionDigits: 0 }));
const pct = (n) => (n == null ? "new" : `${n > 0 ? "+" : ""}${n.toFixed(0)}%`);
const iso = (d) => d.toISOString().slice(0, 10);
const addDays = (s, n) => { const d = new Date(s + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return iso(d); };

async function api(path, params = {}) {
  const q = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (Array.isArray(v)) v.forEach((x) => q.append(k, x));
    else if (v) q.set(k, v);
  });
  const r = await fetch(`/api/${path}?${q}`);
  if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
  return r.json();
}

// First day of the day/week/month bucket containing s (weeks start Monday).
const bucketStart = (s, g) => {
  if (g === "week") return addDays(s, -((new Date(s + "T00:00:00Z").getUTCDay() + 6) % 7));
  if (g === "month") return s.slice(0, 8) + "01";
  return s;
};
const bucketEnd = (s, g) => {
  if (g === "week") return addDays(s, 6);
  if (g === "month") { const d = new Date(s + "T00:00:00Z"); return iso(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0))); }
  return s;
};
// ISO-8601 week of a Monday: the week belongs to the year that contains its Thursday.
const weekName = (monday) => {
  const thu = new Date(addDays(monday, 3) + "T00:00:00Z");
  const year = thu.getUTCFullYear();
  const week = Math.floor((thu - Date.UTC(year, 0, 1)) / (7 * 864e5)) + 1;
  return `Wk-${week} of ${year}`;
};
const GRANULARITY ={ day: "Daily", week: "Weekly", month: "Monthly" };
const compact = (v) => Intl.NumberFormat(undefined, { notation: "compact" }).format(v);

function Delta({ v, p }) {
  if (v == null) return <span className="muted">no history</span>;
  const cls = v > 0 ? "up" : v < 0 ? "down" : "";
  return <span className={cls}>{v > 0 ? "+" : ""}{money(v)} ({pct(p)})</span>;
}

export default function App() {
  const [dims, setDims] = useState(null);
  const [f, setF] = useState({ vertical: "", tenant: "", subscription_name: "", service: "" });
  const [days, setDays] = useState(30);
  const [groupBy, setGroupBy] = useState("service");
  const [error, setError] = useState("");
  const [series, setSeries] = useState([]);
  const [bars, setBars] = useState([]);
  const [cmp, setCmp] = useState([]);
  const [hikes, setHikes] = useState({ hikes: [] });
  const [hikeDims, setHikeDims] = useState("vertical,service");
  const [currency, setCurrency] = useState("local");
  const [granularity, setGranularity] = useState("day");
  const [tagKey, setTagKey] = useState("");
  const [tagVal, setTagVal] = useState("");
  currencyCode = currency === "usd" ? "USD" : dims?.currencies?.[0] || "USD";
  const tagKeys = Object.keys(dims?.tags || {});
  const tagParam = tagKey && tagVal ? [`${tagKey}=${tagVal}`] : [];
  const groupOptions = ["service", "vertical", "tenant", "subscription_name", "resource_group", "meter_category", ...tagKeys.map((k) => `tag:${k}`)];

  useEffect(() => { api("dimensions").then(setDims).catch((e) => setError(e.message)); }, []);
  const end = dims?.date_range?.[1];
  const start = end ? addDays(end, -(days - 1)) : null;

  useEffect(() => {
    if (!end) return;
    const run = async () => {
      try {
        setError("");
        const win = days;
        const [s, b, c, h] = await Promise.all([
          // widen to the start of the first week/month so that bucket isn't cut off by the range
          api("timeseries", { start: bucketStart(start, granularity), end, granularity, group_by: groupBy, ...f, tag: tagParam, currency }),
          api("breakdown", { group_by: groupBy, start, end, ...f, tag: tagParam, currency }),
          api("compare", { group_by: groupBy, a_start: addDays(start, -win), a_end: addDays(start, -1), b_start: start, b_end: end, ...f, tag: tagParam, currency }),
          api("hikes", { group_by: hikeDims.split(","), ...f, tag: tagParam, currency }),
        ]);
        setSeries(s); setBars(b); setCmp(c); setHikes(h);
      } catch (e) { setError(e.message); }
    };
    run();
  }, [end, days, groupBy, hikeDims, f.vertical, f.tenant, f.subscription_name, f.service, tagKey, tagVal, currency, granularity]);

  const dataDays = end
    ? Math.max(1, Math.round((new Date(end) - new Date(start > dims.date_range[0] ? start : dims.date_range[0])) / 864e5) + 1)
    : 1;
  const total = useMemo(() => bars.reduce((a, x) => a + x.cost, 0), [bars]);
  const cmpTotals = useMemo(() => {
    const cur = cmp.reduce((a, x) => a + x.current, 0), base = cmp.reduce((a, x) => a + x.baseline, 0);
    return { cur, base, delta: cur - base, pct: base ? ((cur - base) / base) * 100 : null };
  }, [cmp]);
  const seriesKeys = series[0] ? Object.keys(series[0]).filter((k) => k !== "date") : [];
  // Label buckets and mark the ones that don't have data for every day.
  const periodLabel = (d) => {
    if (granularity === "day") return d;
    const partial = d < dims.date_range[0] || bucketEnd(d, granularity) > end;
    const name = granularity === "week" ? weekName(d) : d.slice(0, 7);
    return partial ? `${name} (${granularity === "week" ? "WTD" : "MTD"})` : name;
  };

  const sel = (key, label) => (
    <select value={f[key]} onChange={(e) => setF({ ...f, [key]: e.target.value })}>
      <option value="">All {label}</option>
      {(dims?.[key] || []).map((v) => <option key={v}>{v}</option>)}
    </select>
  );

  return (
    <>
      <header>
        <h1>finOps - Azure cost</h1>
        <span className="muted">{dims?.date_range?.[0]} to {end}</span>
        <div className="filters">
          {sel("vertical", "verticals")}{sel("tenant", "tenants")}
          {sel("subscription_name", "subscriptions")}{sel("service", "services")}
          <select value={currency} onChange={(e) => setCurrency(e.target.value)} title={dims?.currencies?.length > 1 ? "Multiple billing currencies - totals in local mode are mixed; use USD" : ""}>
            <option value="local">{dims?.currencies?.join("/") || "Local"} (billing)</option>
            <option value="usd" disabled={dims && !dims.has_usd}>USD</option>
          </select>
          <select value={days} onChange={(e) => setDays(+e.target.value)}>
            {[7, 14, 30, 60, 90, 180, 365].map((d) => <option key={d} value={d}>Last {d} days</option>)}
          </select>
          <select value={granularity} onChange={(e) => setGranularity(e.target.value)} aria-label="Aggregation">
            {Object.entries(GRANULARITY).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <select value={tagKey} onChange={(e) => { setTagKey(e.target.value); setTagVal(""); }}>
            <option value="">Tag filter: none</option>
            {tagKeys.map((k) => <option key={k}>{k}</option>)}
          </select>
          {tagKey && (
            <select value={tagVal} onChange={(e) => setTagVal(e.target.value)}>
              <option value="">Any {tagKey}</option>
              {(dims.tags[tagKey] || []).map((v) => <option key={v}>{v}</option>)}
            </select>
          )}
          <select value={groupBy} onChange={(e) => setGroupBy(e.target.value)}>
            {groupOptions.map((d) => <option key={d}>{d}</option>)}
          </select>
        </div>
      </header>
      <main>
        {error && <div className="card span12 up">{error}</div>}
        <div className="card kpi span4"><h2>Spend ({days}d)</h2><div className="v">{money(total)}</div><div className="s">{money(total / dataDays)} / day over {dataDays} days with data</div></div>
        <div className="card kpi span4"><h2>vs previous {days}d</h2><div className="v"><Delta v={cmpTotals.delta} p={cmpTotals.pct} /></div><div className="s">baseline {money(cmpTotals.base)}</div></div>
        <div className="card kpi span4"><h2>Active hikes</h2><div className="v">{hikes.hikes.length}</div><div className="s">as of {hikes.as_of || "-"}</div></div>

        <div className="card span12"><h2>{GRANULARITY[granularity]} cost by {groupBy}</h2>
          <ResponsiveContainer width="100%" height={300}>
            {granularity === "day" ? (
              <LineChart data={series}><CartesianGrid stroke="#eee" /><XAxis dataKey="date" fontSize={11} /><YAxis fontSize={11} tickFormatter={compact} />
                <Tooltip formatter={(v) => money(v)} /><Legend />
                {seriesKeys.map((k, i) => <Line key={k} dataKey={k} dot={false} stroke={COLORS[i % COLORS.length]} strokeWidth={2} />)}
              </LineChart>
            ) : (
              <BarChart data={series}><CartesianGrid stroke="#eee" vertical={false} /><XAxis dataKey="date" fontSize={11} tickFormatter={periodLabel} /><YAxis fontSize={11} tickFormatter={compact} />
                <Tooltip formatter={(v) => money(v)} labelFormatter={periodLabel} /><Legend />
                {seriesKeys.map((k, i) => <Bar key={k} dataKey={k} stackId="cost" maxBarSize={80} fill={COLORS[i % COLORS.length]} />)}
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>

        <div className="card span6"><h2>Top {groupBy} (period total)</h2>
          <ResponsiveContainer width="100%" height={320}>
            <BarChart data={bars.slice(0, 12)} layout="vertical" margin={{ left: 60 }}>
              <XAxis type="number" fontSize={11} tickFormatter={(v) => Intl.NumberFormat(undefined, { notation: "compact" }).format(v)} /><YAxis type="category" dataKey={groupBy} fontSize={11} width={140} />
              <Tooltip formatter={(v) => money(v)} /><Bar dataKey="cost" fill="#2f6fed" />
            </BarChart>
          </ResponsiveContainer>
        </div>

        <div className="card span6"><h2>Period comparison by {groupBy}</h2>
          <table><thead><tr><th>{groupBy}</th><th className="n">Previous</th><th className="n">Current</th><th className="n">Change</th></tr></thead>
            <tbody>{cmp.slice(0, 12).map((r) => (
              <tr key={r[groupBy]}><td>{r[groupBy]}</td><td className="n">{money(r.baseline)}</td><td className="n">{money(r.current)}</td><td className="n"><Delta v={r.delta} p={r.pct} /></td></tr>
            ))}</tbody></table>
        </div>

        <div className="card span12"><h2>Cost hikes
          <select value={hikeDims} onChange={(e) => setHikeDims(e.target.value)}>
            <option value="vertical,service">vertical + service</option>
            <option value="tenant,service">tenant + service</option>
            <option value="subscription_name,service">subscription + service</option>
            {tagKeys.map((k) => <option key={k} value={`tag:${k},service`}>{`tag:${k} + service`}</option>)}
          </select>
          <span className="muted">&ge;{hikes.thresholds?.min_pct}% and &ge;{money(hikes.thresholds?.min_abs)}</span></h2>
          <table><thead><tr>{hikeDims.split(",").map((d) => <th key={d}>{d}</th>)}<th className="n">Today</th><th className="n">vs yesterday</th><th className="n">vs last week</th><th className="n">7d vs prior 7d</th></tr></thead>
            <tbody>{hikes.hikes.map((r, i) => (
              <tr key={i}>{hikeDims.split(",").map((d) => <td key={d}>{r[d]}</td>)}<td className="n">{money(r.today)}</td>
                <td className="n"><Delta v={r.dod_delta} p={r.dod_pct} /></td><td className="n"><Delta v={r.wow_delta} p={r.wow_pct} /></td><td className="n"><Delta v={r.w7_delta} p={r.w7_pct} /></td></tr>
            ))}{!hikes.hikes.length && <tr><td colSpan={7} className="muted">No hikes above threshold.</td></tr>}</tbody></table>
        </div>

        <AdfCard start={start} end={end} currency={currency} />
        <Agent />
      </main>
    </>
  );
}

const ADF_GROUPS = { pipeline: "Pipeline", activity: "Activity", activity_type: "Activity type", meter: "Billing meter", date: "Day" };

// Data Factory cost per pipeline/activity. Azure bills ADF per meter only, so this is the real billed
// cost spread over each activity's logged usage ("(unallocated)" = factory-level cost).
function AdfCard({ start, end, currency }) {
  const [group, setGroup] = useState("pipeline");
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!end) return;
    api("adf/breakdown", { group_by: group, start, end, currency }).then((r) => { setRows(r); setErr(""); }).catch((e) => setErr(e.message));
  }, [group, start, end, currency]);
  const total = rows.reduce((a, r) => a + r.cost, 0);
  return (
    <div className="card span12">
      <h2>Data Factory cost by
        <select value={group} onChange={(e) => setGroup(e.target.value)}>
          {Object.entries(ADF_GROUPS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <span className="muted">total {money(total)}</span></h2>
      {err && <div className="up">{err}</div>}
      <table><thead><tr><th>{ADF_GROUPS[group]}</th><th className="n">Cost</th><th className="n">Share</th>
        {group !== "meter" && <><th className="n">Runs</th><th className="n">Cost / run</th></>}</tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={r[group]}><td>{r[group]}</td><td className="n">{r.cost.toLocaleString(undefined, { style: "currency", currency: currencyCode, maximumFractionDigits: 2 })}</td>
            <td className="n">{r.share_pct}%</td>
            {group !== "meter" && <><td className="n">{r.runs ?? "-"}</td>
              <td className="n">{r.cost_per_run == null ? "-" : r.cost_per_run.toLocaleString(undefined, { style: "currency", currency: currencyCode, maximumFractionDigits: 3 })}</td></>}</tr>
        ))}{!rows.length && <tr><td colSpan={5} className="muted">No Data Factory activity in this period.</td></tr>}</tbody></table>
      <div className="muted" style={{ marginTop: 8 }}>Run logs are kept by Azure for 45 days, so earlier days only show factory-level meters.</div>
    </div>
  );
}

function Agent() {
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async (q) => {
    const next = [...msgs, { role: "user", content: q }];
    setMsgs(next); setText(""); setBusy(true);
    try {
      const r = await fetch("/api/agent/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ messages: next }) });
      const j = await r.json();
      setMsgs([...next, { role: "assistant", content: r.ok ? j.reply : `Error: ${j.detail}` }]);
    } catch (e) { setMsgs([...next, { role: "assistant", content: `Error: ${e.message}` }]); }
    setBusy(false);
  };
  return (
    <div className="card span12 chat"><h2>Cost agent</h2>
      <div className="msgs">{msgs.map((m, i) => <div key={i} className={`msg ${m.role}`}>{m.content}</div>)}
        {!msgs.length && <span className="muted">Try: "Which services increased in cost for each business vertical in the last week?"</span>}</div>
      <div className="row">
        <input value={text} placeholder="Ask about a cost hike..." onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && text && !busy && send(text)} />
        <button disabled={busy || !text} onClick={() => send(text)}>{busy ? "Analyzing..." : "Ask"}</button>
      </div>
    </div>
  );
}

