// In-memory mock data for the Pigents dashboard UI kit.
// Values invented to be plausible; this is a visual demo, not a real backend.

window.PigentsData = (() => {
  const now = new Date();
  const minutesAgo = (m) => new Date(now.getTime() - m * 60_000);
  const secondsAgo = (s) => new Date(now.getTime() - s * 1000);

  const agents = [
    {
      id: "a5f3-9b1c-4d2e",
      name: "dennis",
      role: "coordinator",
      health: "online",
      status: "online",
      heartbeat_interval: 60,
      last_heartbeat_at: secondsAgo(12),
      total_tasks: 142,
      active_tasks: 3,
      local_tokens: 1_243_891,
      cloud_tokens: 47_022,
      local_model: "qwen2.5:1.5b",
      cloud_model: "claude-sonnet-4-6",
      cloud_provider: "anthropic",
      has_api_key: true,
      local_context_budget: 1500,
      enabled_skills: ["web_search", "send_message", "schedule_task"],
      memory: [
        { namespace: "personal", key: "preferred_local_model", value: "qwen2.5:1.5b", updated_at: minutesAgo(13) },
        { namespace: "personal", key: "active_goal", value: "weekly summary report by friday", updated_at: minutesAgo(28) },
        { namespace: "shared",   key: "collective_motto",  value: "agents serve the collective and each other", updated_at: minutesAgo(2880) },
      ],
      bot_identities: {
        slack:    { enabled: true,  has_bot_token: true,  has_app_token: true },
        telegram: { enabled: true,  has_bot_token: true },
      },
    },
    {
      id: "b8c1-2f4a-7e9d",
      name: "mac",
      role: "general",
      health: "online",
      status: "online",
      heartbeat_interval: 60,
      last_heartbeat_at: secondsAgo(45),
      total_tasks: 89,
      active_tasks: 1,
      local_tokens: 612_004,
      cloud_tokens: 8_230,
      local_model: "qwen2.5:1.5b",
      cloud_model: "claude-haiku-4-5-20251001",
      cloud_provider: "anthropic",
      has_api_key: true,
      local_context_budget: null,
      enabled_skills: ["web_search"],
      memory: [
        { namespace: "personal", key: "wake_count_today", value: "47", updated_at: minutesAgo(4) },
      ],
      bot_identities: {
        telegram: { enabled: false, has_bot_token: true },
      },
    },
    {
      id: "c4d7-e201-89af",
      name: "charlie",
      role: "general",
      health: "idle",
      status: "online",
      heartbeat_interval: 120,
      last_heartbeat_at: minutesAgo(4),
      total_tasks: 64,
      active_tasks: 0,
      local_tokens: 412_337,
      cloud_tokens: 0,
      local_model: "llama3.2:1b",
      cloud_model: null,
      cloud_provider: null,
      has_api_key: false,
      local_context_budget: 1500,
      enabled_skills: [],
      memory: [],
      bot_identities: {},
    },
    {
      id: "d9a2-3b7f-c1e8",
      name: "ada",
      role: "researcher",
      health: "offline",
      status: "offline",
      heartbeat_interval: 60,
      last_heartbeat_at: minutesAgo(38),
      total_tasks: 21,
      active_tasks: 0,
      local_tokens: 88_120,
      cloud_tokens: 1_402,
      local_model: "qwen2.5:1.5b",
      cloud_model: "gpt-4o-mini",
      cloud_provider: "openai",
      has_api_key: true,
      local_context_budget: 1500,
      enabled_skills: ["web_search"],
      memory: [],
      bot_identities: {},
    },
  ];

  const tasks = [
    { id: "t-9a1c-44d3-bf02", agent_name: "dennis",  status: "in_progress", created_at: minutesAgo(3),  started_at: minutesAgo(2), completed_at: null, attempts: 1, result: null, error: null, payload: { description: "Summarise weekly report and post to #general" } },
    { id: "t-2f7e-91ab-c530", agent_name: "dennis",  status: "completed",   created_at: minutesAgo(14), started_at: minutesAgo(14), completed_at: minutesAgo(12), attempts: 1, result: { output: "Posted 432-word summary to #general — see slack thread." }, error: null, payload: {} },
    { id: "t-b803-12c4-9ef1", agent_name: "mac",     status: "in_progress", created_at: minutesAgo(6),  started_at: minutesAgo(5), completed_at: null, attempts: 1, result: null, error: null, payload: { description: "Check on raspberry pi cluster temps" } },
    { id: "t-44e9-1a8d-7c20", agent_name: "mac",     status: "completed",   created_at: minutesAgo(31), started_at: minutesAgo(30), completed_at: minutesAgo(28), attempts: 1, result: { output: "All three nodes nominal. Master 48.2C, worker 1 51.0C, worker 2 49.8C." }, error: null, payload: {} },
    { id: "t-1c5a-bd02-ff8e", agent_name: "charlie", status: "pending",     created_at: minutesAgo(1),  started_at: null, completed_at: null, attempts: 0, result: null, error: null, payload: { description: "Index docs/ folder and store summaries" } },
    { id: "t-7f31-2b40-aec1", agent_name: "ada",     status: "failed",      created_at: minutesAgo(42), started_at: minutesAgo(42), completed_at: minutesAgo(41), attempts: 3, result: null, error: "ollama: connection refused (host 10.0.4.22)", payload: {} },
    { id: "t-9b80-c521-4dfa", agent_name: "dennis",  status: "blocked",     created_at: minutesAgo(58), started_at: null, completed_at: null, attempts: 0, result: null, error: null, payload: { description: "Awaiting input from human operator" } },
    { id: "t-0e44-1798-2bbc", agent_name: "charlie", status: "completed",   created_at: minutesAgo(180),started_at: minutesAgo(179), completed_at: minutesAgo(176), attempts: 1, result: { output: "Wrote 22 entries to memory namespace 'docs'." }, error: null, payload: {} },
    { id: "t-fa01-bb73-3e29", agent_name: "mac",     status: "cancelled",   created_at: minutesAgo(220),started_at: null, completed_at: null, attempts: 0, result: null, error: null, payload: {} },
  ];

  const audit = [
    { recorded_at: secondsAgo(20),  agent_name: "dennis",  event_type: "task_started",   details: { task_id: "t-9a1c-44d3-bf02" } },
    { recorded_at: minutesAgo(2),   agent_name: "dennis",  event_type: "task_completed", details: { task_id: "t-2f7e-91ab-c530", tokens_used: 1834 } },
    { recorded_at: minutesAgo(5),   agent_name: "mac",     event_type: "task_started",   details: { task_id: "t-b803-12c4-9ef1" } },
    { recorded_at: minutesAgo(5),   agent_name: "dennis",  event_type: "escalated_to_cloud", details: { model: "claude-sonnet-4-6", reason: "self-assessment threshold" } },
    { recorded_at: minutesAgo(12),  agent_name: "dennis",  event_type: "heartbeat",      details: {} },
    { recorded_at: minutesAgo(28),  agent_name: "mac",     event_type: "task_completed", details: { task_id: "t-44e9-1a8d-7c20", tokens_used: 502 } },
    { recorded_at: minutesAgo(41),  agent_name: "ada",     event_type: "task_failed",    details: { task_id: "t-7f31-2b40-aec1", error: "ollama: connection refused (host 10.0.4.22)" } },
    { recorded_at: minutesAgo(176), agent_name: "charlie", event_type: "task_completed", details: { task_id: "t-0e44-1798-2bbc" } },
  ];

  const messages = [
    { created_at: secondsAgo(45), direction: "inbound",  platform: "slack",    from_agent_name: "human",  to_agent_name: "dennis", content: { text: "what's the temp on the pi cluster?" }, delivered_at: secondsAgo(45) },
    { created_at: secondsAgo(30), direction: "outbound", platform: "slack",    from_agent_name: "dennis", to_agent_name: "human",  content: { text: "checking — back in ~30s" }, delivered_at: secondsAgo(28) },
    { created_at: minutesAgo(2),  direction: "outbound", platform: "slack",    from_agent_name: "mac",    to_agent_name: "human",  content: { text: "all nodes nominal. master 48.2C, worker 1 51.0C, worker 2 49.8C." }, delivered_at: minutesAgo(2) },
    { created_at: minutesAgo(13), direction: "inbound",  platform: "telegram", from_agent_name: "human",  to_agent_name: "ada",    content: { text: "summarise the new RFC" }, delivered_at: minutesAgo(13) },
    { created_at: minutesAgo(28), direction: "outbound", platform: null,       from_agent_name: "dennis", to_agent_name: "mac",    content: { text: "delegating cluster check — please respond by :30" }, delivered_at: minutesAgo(28) },
    { created_at: minutesAgo(58), direction: "inbound",  platform: "slack",    from_agent_name: "human",  to_agent_name: null,     content: { text: "anyone able to fix the index task?" }, delivered_at: null },
  ];

  const all_skills = ["web_search", "send_message", "schedule_task", "read_file", "ping_host"];

  return { agents, tasks, audit, messages, all_skills, now };
})();
