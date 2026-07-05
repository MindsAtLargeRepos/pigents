/* ui.jsx — Atomic primitives for the Pigents dashboard UI kit.
   All styling lives in ../../pigents.css; these components are thin
   semantic wrappers around the live design-system classes. */

// Note: top-level destructure of React hooks is avoided because all Babel
// blocks in index.html share one scope after transpilation. Each file uses
// React.useX directly to prevent identifier collisions.

// ---- Badge --------------------------------------------------------------
function Badge({ variant = "neutral", children }) {
  return <span className={`badge badge-${variant}`}>{children}</span>;
}

// ---- Card ---------------------------------------------------------------
function Card({ children, style }) {
  return <div className="card" style={style}>{children}</div>;
}

function StatCard({ label, value }) {
  return (
    <div className="stat-card">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
    </div>
  );
}

// ---- Buttons ------------------------------------------------------------
function Button({ variant = "primary", children, onClick, type = "button", style }) {
  return (
    <button type={type} className={`btn btn-${variant}`} onClick={onClick} style={style}>
      {children}
    </button>
  );
}

function ButtonSm({ children, onClick, style }) {
  return <button className="btn-sm" onClick={onClick} style={style}>{children}</button>;
}

// ---- Avatar -------------------------------------------------------------
function Avatar({ name, color }) {
  const initials = (name || "").slice(0, 2).toUpperCase();
  const style = color ? { background: color } : undefined;
  return <span className="avatar" style={style}>{initials}</span>;
}

// ---- Mono helpers -------------------------------------------------------
function MonoCell({ children, title, style }) {
  return <span className="mono" title={title} style={style}>{children}</span>;
}

function MonoTrunc({ children, maxChars = 16 }) {
  const s = String(children ?? "");
  const short = s.length > maxChars ? s.slice(0, maxChars) : s;
  return <span className="mono trunc" title={s}>{short}</span>;
}

// ---- Filter bar ---------------------------------------------------------
function Filters({ children, onClear, hasFilters }) {
  return (
    <form className="filters" onSubmit={(e) => e.preventDefault()}>
      {children}
      <button type="submit">Filter</button>
      {hasFilters && (
        <a href="#" onClick={(e) => { e.preventDefault(); onClear && onClear(); }}
           style={{ fontSize: 13, color: "var(--color-muted)" }}>Clear</a>
      )}
    </form>
  );
}

// ---- Form primitives ----------------------------------------------------
function FormGroup({ label, help, span, children }) {
  return (
    <div className="form-group" style={span ? { gridColumn: `span ${span}` } : undefined}>
      <label>{label}</label>
      {children}
      {help && <span className="help">{help}</span>}
    </div>
  );
}

function FormGrid({ children, style }) {
  return <div className="form-grid" style={style}>{children}</div>;
}

function FormActions({ children }) {
  return <div className="form-actions">{children}</div>;
}

// ---- Empty cell helpers ------------------------------------------------
const Dash = () => <span className="muted">—</span>;

function fmtTime(d, withSeconds = false) {
  if (!d) return "—";
  const pad = (n) => String(n).padStart(2, "0");
  const mm = pad(d.getMonth() + 1);
  const dd = pad(d.getDate());
  const hh = pad(d.getHours());
  const mi = pad(d.getMinutes());
  const ss = withSeconds ? `:${pad(d.getSeconds())}` : "";
  return `${mm}-${dd} ${hh}:${mi}${ss}`;
}

function fmtTimestamp(d) {
  if (!d) return "—";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())} UTC`;
}

function fmtNum(n) {
  return Number(n || 0).toLocaleString("en-US");
}

// ---- Tabs (used on Agent Detail) ---------------------------------------
function Tabs({ tabs, value, onChange }) {
  return (
    <div className="tabs">
      {tabs.map((t) => (
        <button key={t.value}
                className={`tab ${value === t.value ? "active" : ""}`}
                onClick={() => onChange(t.value)}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

// ---- Export to window so other files can use them ---------------------
Object.assign(window, {
  Badge, Card, StatCard, Button, ButtonSm, Avatar,
  MonoCell, MonoTrunc, Filters, FormGroup, FormGrid, FormActions,
  Dash, Tabs, fmtTime, fmtTimestamp, fmtNum,
});
