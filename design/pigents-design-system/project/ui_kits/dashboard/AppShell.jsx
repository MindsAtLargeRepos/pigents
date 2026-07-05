/* AppShell.jsx — sidebar + topbar chrome.
   Mirrors templates/base.html and the live `.layout`/`.sidebar`/`.topbar`
   classes from pigents.css (with one upgrade: this kit uses the richer
   layout from the design-tokens phase, not the stripped-down inline CSS
   in templates/base.html). */

const { useStateShell, useEffectShell } = { useStateShell: React.useState, useEffectShell: React.useEffect };

function Sidebar({ route, onNavigate }) {
  const items = [
    { value: "agents",   label: "Agents" },
    { value: "tasks",    label: "Tasks" },
    { value: "audit",    label: "Audit Log" },
    { value: "messages", label: "Messages" },
  ];
  return (
    <aside className="sidebar">
      <div className="brand">
        Pigents
        {/* Lone accent dot — the only place pink appears in chrome. */}
        <span style={{
          width: 8, height: 8, borderRadius: 9999,
          background: "var(--color-accent)",
          display: "inline-block",
        }} />
      </div>
      <nav>
        {items.map((it) => (
          <a key={it.value}
             href="#"
             className={route === it.value || (route === "agent-detail" && it.value === "agents") ? "active" : ""}
             onClick={(e) => { e.preventDefault(); onNavigate(it.value); }}>
            {it.label}
          </a>
        ))}
      </nav>
      <div className="sidebar-footer">
        v0.1.0 · K3S<br/>
        collective: harbor
      </div>
    </aside>
  );
}

function TopBar({ title }) {
  const [now, setNow] = useStateShell(new Date());
  useEffectShell(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())} UTC`;
  return (
    <header className="topbar">
      <h1 style={{ margin: 0 }}>{title}</h1>
      <span className="clock">{stamp}</span>
    </header>
  );
}

function AppShell({ route, title, onNavigate, children }) {
  return (
    <div className="layout">
      <Sidebar route={route} onNavigate={onNavigate} />
      <div className="main">
        <TopBar title={title} />
        <div className="content">{children}</div>
      </div>
    </div>
  );
}

Object.assign(window, { Sidebar, TopBar, AppShell });
