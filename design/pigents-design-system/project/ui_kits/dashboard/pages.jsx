/* pages.jsx — The five Pigents dashboard screens.
   Mirrors templates/{agents,agent_detail,tasks,audit,messages}.html. */

const { usePageState, usePageMemo } = { usePageState: React.useState, usePageMemo: React.useMemo };

// ============================================================
// Helpers
// ============================================================

function healthBadge(h) {
  // health uses online/offline/idle variants
  return <Badge variant={h}>{h}</Badge>;
}

function lastHeartbeat(a) {
  if (!a.last_heartbeat_at) return "—";
  const seconds = Math.floor((Date.now() - a.last_heartbeat_at.getTime()) / 1000);
  return fmtTimestamp(a.last_heartbeat_at) + ` (${seconds}s ago)`;
}

// ============================================================
// Agents page
// ============================================================

function AgentsPage({ data, onOpenAgent }) {
  return (
    <>
      <table>
        <thead>
          <tr>
            <th>Name</th><th>Role</th><th>Health</th><th>Status</th>
            <th>Last Heartbeat</th><th>Interval</th>
            <th>Tasks (total)</th><th>Tasks (active)</th>
          </tr>
        </thead>
        <tbody>
          {data.agents.map((a) => (
            <tr key={a.id}>
              <td><a href="#" onClick={(e) => { e.preventDefault(); onOpenAgent(a.id); }}><strong>{a.name}</strong></a></td>
              <td>{a.role}</td>
              <td>{healthBadge(a.health)}</td>
              <td><Badge variant={a.status}>{a.status}</Badge></td>
              <td><MonoCell>{lastHeartbeat(a)}</MonoCell></td>
              <td>{a.heartbeat_interval}s</td>
              <td>{a.total_tasks}</td>
              <td>{a.active_tasks}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

// ============================================================
// Agent Detail page
// ============================================================

function AgentDetailPage({ data, agentId, onBack }) {
  const a = data.agents.find((x) => x.id === agentId);
  if (!a) return <p>Agent not found.</p>;
  return (
    <>
      <a className="back-link" href="#" onClick={(e) => { e.preventDefault(); onBack(); }}>← All Agents</a>
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 4 }}>
        <Avatar name={a.name} />
        <div>
          <h1 style={{ margin: 0 }}>{a.name}</h1>
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>{a.role}</p>
        </div>
      </div>

      <div className="stat-row" style={{ marginTop: 20 }}>
        <StatCard label="Local Tokens" value={fmtNum(a.local_tokens)} />
        <StatCard label="Cloud Tokens" value={fmtNum(a.cloud_tokens)} />
        <StatCard label="Total Tokens" value={fmtNum(a.local_tokens + a.cloud_tokens)} />
      </div>

      <h2>Configuration</h2>
      <Card>
        <FormGrid>
          <FormGroup label="Role">
            <input type="text" defaultValue={a.role} />
          </FormGroup>
          <FormGroup label="Heartbeat Interval (s)">
            <input type="number" defaultValue={a.heartbeat_interval} min={5} max={3600} />
          </FormGroup>
          <FormGroup label="Local Context Budget (tokens)" help="Max tokens reserved for instruction-file context on local tasks. Leave blank to use the default (1500).">
            <input type="number" defaultValue={a.local_context_budget ?? ""} placeholder="1500" />
          </FormGroup>
          <FormGroup label="Local Model">
            <select defaultValue={a.local_model || ""}>
              <option value="">— use agent.toml default —</option>
              <option value="qwen2.5:1.5b">Qwen 2.5 1.5B (recommended for Pi 4)</option>
              <option value="qwen2.5:3b">Qwen 2.5 3B</option>
              <option value="llama3.2:1b">Llama 3.2 1B</option>
              <option value="llama3.2:3b">Llama 3.2 3B</option>
              <option value="mistral:7b">Mistral 7B (may be slow on Pi 4)</option>
            </select>
          </FormGroup>
          <FormGroup label="Cloud Model">
            <select defaultValue={a.cloud_model || ""}>
              <option value="">— none —</option>
              <optgroup label="Anthropic">
                <option value="claude-haiku-4-5-20251001">Claude Haiku 4.5</option>
                <option value="claude-sonnet-4-6">Claude Sonnet 4.6</option>
                <option value="claude-opus-4-7">Claude Opus 4.7</option>
              </optgroup>
              <optgroup label="OpenAI">
                <option value="gpt-4o-mini">GPT-4o mini</option>
                <option value="gpt-4o">GPT-4o</option>
              </optgroup>
            </select>
          </FormGroup>
          <FormGroup label="API Key (leave blank to keep)">
            <input type="password" placeholder={a.has_api_key ? "••••••••" : "not set"} />
          </FormGroup>
          <FormGroup label="Enabled Skills (comma-separated)" span={2}
                     help={`Available: ${data.all_skills.join(", ")}`}>
            <input type="text" defaultValue={a.enabled_skills.join(", ")} placeholder="web_search, send_message" />
          </FormGroup>
        </FormGrid>
        <FormActions>
          <Button>Save Changes</Button>
        </FormActions>
      </Card>

      <h2>Bot Identities</h2>
      <BotIdentityCard platform="Slack" identity={a.bot_identities.slack} />
      <BotIdentityCard platform="Telegram" identity={a.bot_identities.telegram} />

      <h2>Memory</h2>
      {a.memory.length === 0 ? (
        <p className="muted" style={{ fontSize: 13 }}>No memory entries.</p>
      ) : (
        <table>
          <thead>
            <tr><th>Namespace</th><th>Key</th><th>Value</th><th>Updated</th><th></th></tr>
          </thead>
          <tbody>
            {a.memory.map((m, i) => (
              <tr key={i}>
                <td><MonoCell>{m.namespace}</MonoCell></td>
                <td><MonoCell>{m.key}</MonoCell></td>
                <td className="mono">{m.value}</td>
                <td><MonoCell>{fmtTime(m.updated_at)}</MonoCell></td>
                <td><ButtonSm>Edit</ButtonSm></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

function BotIdentityCard({ platform, identity }) {
  const status = !identity ? "not configured" : (identity.enabled ? "enabled" : "disabled");
  const variant = !identity ? "offline" : (identity.enabled ? "online" : "offline");
  return (
    <Card>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <span style={{ fontSize: 14, fontWeight: 600 }}>{platform}</span>
        <Badge variant={variant}>{status}</Badge>
      </div>
      <FormGrid>
        <FormGroup label="Bot Token">
          <input type="password" placeholder={identity?.has_bot_token ? "configured — leave blank to keep" : "not set"} />
        </FormGroup>
        {platform === "Slack" && (
          <FormGroup label="App Token (xapp-…)">
            <input type="password" placeholder={identity?.has_app_token ? "configured — leave blank to keep" : "not set"} />
          </FormGroup>
        )}
        <FormGroup label="Enabled">
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13, textTransform: "none", letterSpacing: 0, fontWeight: 400, color: "var(--color-text)" }}>
            <input type="checkbox" defaultChecked={identity?.enabled} /> Enabled
          </label>
        </FormGroup>
      </FormGrid>
      <FormActions>
        <Button>Save {platform}</Button>
        {identity && <Button variant="ghost">Remove</Button>}
      </FormActions>
    </Card>
  );
}

// ============================================================
// Tasks page
// ============================================================

function TasksPage({ data, onCreateTask }) {
  const [filterStatus, setFilterStatus] = usePageState("");
  const [filterAgent, setFilterAgent] = usePageState("");
  const [open, setOpen] = usePageState(false);
  const [newAgent, setNewAgent] = usePageState("");
  const [newPayload, setNewPayload] = usePageState("");

  const visible = usePageMemo(() => {
    return data.tasks.filter((t) => {
      if (filterStatus && t.status !== filterStatus) return false;
      if (filterAgent && t.agent_name !== filterAgent) return false;
      return true;
    });
  }, [data.tasks, filterStatus, filterAgent]);

  const handleCreate = (e) => {
    e.preventDefault();
    if (!newAgent) return;
    onCreateTask({ agent_name: newAgent, payload: newPayload });
    setNewAgent(""); setNewPayload(""); setOpen(false);
  };

  return (
    <>
      <details className="create-panel" open={open} onToggle={(e) => setOpen(e.target.open)}>
        <summary>+ Create Task</summary>
        <Card style={{ marginTop: 10 }}>
          <form onSubmit={handleCreate}>
            <FormGrid>
              <FormGroup label="Assign to Agent">
                <select value={newAgent} onChange={(e) => setNewAgent(e.target.value)} required>
                  <option value="">— select agent —</option>
                  {data.agents.map((a) => <option key={a.id} value={a.name}>{a.name}</option>)}
                </select>
              </FormGroup>
              <FormGroup label="Payload (JSON)" span={2}>
                <textarea rows={4}
                          value={newPayload}
                          onChange={(e) => setNewPayload(e.target.value)}
                          placeholder='{"description": "Summarise the weekly report"}' />
              </FormGroup>
            </FormGrid>
            <FormActions>
              <Button type="submit">Create Task</Button>
            </FormActions>
          </form>
        </Card>
      </details>

      <Filters hasFilters={!!(filterStatus || filterAgent)} onClear={() => { setFilterStatus(""); setFilterAgent(""); }}>
        <select value={filterStatus} onChange={(e) => setFilterStatus(e.target.value)}>
          <option value="">All statuses</option>
          {["pending","in_progress","completed","failed","blocked","cancelled"].map((s) =>
            <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={filterAgent} onChange={(e) => setFilterAgent(e.target.value)}>
          <option value="">All agents</option>
          {data.agents.map((a) => <option key={a.id} value={a.name}>{a.name}</option>)}
        </select>
      </Filters>

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Task ID</th><th>Agent</th><th>Status</th>
              <th>Created</th><th>Started</th><th>Completed</th>
              <th>Attempts</th><th>Result / Error</th>
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 && (
              <tr><td colSpan={8} style={{ textAlign: "center", color: "var(--color-muted)" }}>No tasks found.</td></tr>
            )}
            {visible.map((t) => (
              <tr key={t.id}>
                <td><MonoTrunc maxChars={16}>{t.id}</MonoTrunc></td>
                <td>{t.agent_name || <Dash/>}</td>
                <td><Badge variant={t.status}>{t.status}</Badge></td>
                <td><MonoCell>{fmtTime(t.created_at)}</MonoCell></td>
                <td><MonoCell>{fmtTime(t.started_at)}</MonoCell></td>
                <td><MonoCell>{fmtTime(t.completed_at)}</MonoCell></td>
                <td>{t.attempts}</td>
                <td className="trunc mono" style={{ maxWidth: 320 }} title={t.error || (t.result && t.result.output) || ""}>
                  {t.error ? (
                    <span style={{ color: "var(--color-error)" }}>{t.error}</span>
                  ) : t.result ? (
                    (t.result.output || JSON.stringify(t.result)).slice(0, 80)
                  ) : (
                    <Dash/>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

// ============================================================
// Audit page
// ============================================================

function AuditPage({ data }) {
  const [filterAgent, setFilterAgent] = usePageState("");
  const [filterEvent, setFilterEvent] = usePageState("");

  const eventTypes = usePageMemo(
    () => Array.from(new Set(data.audit.map((e) => e.event_type))).sort(),
    [data.audit]
  );

  const visible = usePageMemo(() => data.audit.filter((e) => {
    if (filterAgent && e.agent_name !== filterAgent) return false;
    if (filterEvent && e.event_type !== filterEvent) return false;
    return true;
  }), [data.audit, filterAgent, filterEvent]);

  const eventVariant = (et) => {
    if (et.includes("failed")) return "failed";
    if (et.includes("completed")) return "completed";
    return "pending";
  };

  return (
    <>
      <Filters hasFilters={!!(filterAgent || filterEvent)} onClear={() => { setFilterAgent(""); setFilterEvent(""); }}>
        <select value={filterAgent} onChange={(e) => setFilterAgent(e.target.value)}>
          <option value="">All agents</option>
          {data.agents.map((a) => <option key={a.id} value={a.name}>{a.name}</option>)}
        </select>
        <select value={filterEvent} onChange={(e) => setFilterEvent(e.target.value)}>
          <option value="">All event types</option>
          {eventTypes.map((et) => <option key={et} value={et}>{et}</option>)}
        </select>
      </Filters>

      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Time</th><th>Agent</th><th>Event</th><th>Details</th></tr>
          </thead>
          <tbody>
            {visible.length === 0 && (
              <tr><td colSpan={4} style={{ textAlign: "center", color: "var(--color-muted)" }}>No audit entries.</td></tr>
            )}
            {visible.map((e, i) => (
              <tr key={i}>
                <td><MonoCell style={{ whiteSpace: "nowrap" }}>{fmtTimestamp(e.recorded_at).replace(" UTC","")}</MonoCell></td>
                <td>{e.agent_name || <Dash/>}</td>
                <td><Badge variant={eventVariant(e.event_type)}>{e.event_type}</Badge></td>
                <td className="trunc mono" style={{ maxWidth: 500 }} title={JSON.stringify(e.details)}>
                  {JSON.stringify(e.details).slice(0, 120)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

// ============================================================
// Messages page
// ============================================================

function MessagesPage({ data }) {
  const [filterDir, setFilterDir] = usePageState("");
  const [filterPlat, setFilterPlat] = usePageState("");

  const visible = usePageMemo(() => data.messages.filter((m) => {
    if (filterDir && m.direction !== filterDir) return false;
    if (filterPlat && (m.platform || "") !== filterPlat) return false;
    return true;
  }), [data.messages, filterDir, filterPlat]);

  return (
    <>
      <Filters hasFilters={!!(filterDir || filterPlat)} onClear={() => { setFilterDir(""); setFilterPlat(""); }}>
        <select value={filterDir} onChange={(e) => setFilterDir(e.target.value)}>
          <option value="">All directions</option>
          <option value="inbound">inbound</option>
          <option value="outbound">outbound</option>
        </select>
        <select value={filterPlat} onChange={(e) => setFilterPlat(e.target.value)}>
          <option value="">All platforms</option>
          <option value="slack">slack</option>
          <option value="telegram">telegram</option>
        </select>
      </Filters>

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Time</th><th>Dir</th><th>Platform</th>
              <th>From</th><th>To</th><th>Message</th><th>Delivered</th>
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 && (
              <tr><td colSpan={7} style={{ textAlign: "center", color: "var(--color-muted)" }}>No messages found.</td></tr>
            )}
            {visible.map((m, i) => (
              <tr key={i}>
                <td><MonoCell>{fmtTime(m.created_at)}</MonoCell></td>
                <td>
                  {m.direction === "inbound"
                    ? <Badge variant="pending">inbound</Badge>
                    : <Badge variant="completed">outbound</Badge>}
                </td>
                <td>{m.platform || "agent"}</td>
                <td>{m.from_agent_name || "human"}</td>
                <td>{m.to_agent_name || "all"}</td>
                <td className="trunc mono" style={{ maxWidth: 300 }} title={m.content.text}>
                  {(m.content.text || "").slice(0, 100)}
                </td>
                <td>
                  {m.delivered_at
                    ? <MonoCell>{fmtTime(m.delivered_at)}</MonoCell>
                    : m.direction === "outbound"
                      ? <span className="muted">pending</span>
                      : <Dash/>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

// ============================================================
// Exports
// ============================================================
Object.assign(window, {
  AgentsPage, AgentDetailPage, TasksPage, AuditPage, MessagesPage,
});
