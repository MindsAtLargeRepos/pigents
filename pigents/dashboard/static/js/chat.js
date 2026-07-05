/* T-E01 — Dashboard chat: SSE replies, live task status, markdown rendering.
 *
 * Replaces the old 2s poll loop that gave up at 120s. The thinking bubble now
 * stays until the reply arrives (over an EventSource on /chat/stream), a status
 * line shows queued → running → done, and agent replies render as sanitized
 * markdown. Config (agent id/name) comes from window.PIGENTS_CHAT, set inline. */
(function () {
  var cfg = window.PIGENTS_CHAT || {};
  var AGENT_ID = cfg.agentId;
  var AGENT_NAME = cfg.agentName || 'Agent';

  var form = document.getElementById('chat-form');
  var input = document.getElementById('chat-input');
  var sendBtn = document.getElementById('chat-send');
  var history = document.getElementById('chat-history');

  function renderMarkdown(text) {
    // marked.parse → DOMPurify.sanitize. Fall back to escaped plain text if the
    // vendored libs failed to load, so a reply is never lost.
    try {
      if (window.marked && window.DOMPurify) {
        return window.DOMPurify.sanitize(window.marked.parse(String(text)));
      }
    } catch (e) { /* fall through */ }
    return escHtml(text);
  }

  function escHtml(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // Render markdown for server-rendered agent (outbound) history bubbles.
  // textContent gives us the raw markdown back (Jinja HTML-escaped it on the way out).
  document.querySelectorAll('.md-content').forEach(function (el) {
    el.innerHTML = renderMarkdown(el.textContent);
  });

  if (!form) return;

  function nowUtc() {
    return new Date().toISOString().slice(11, 16) + ' UTC';
  }

  function scrollDown() { history.scrollTop = history.scrollHeight; }

  function appendUserBubble(text) {
    var el = document.createElement('div');
    el.style.cssText = 'display:flex;flex-direction:column;align-items:flex-end';
    el.innerHTML =
      '<div style="max-width:72%;padding:var(--space-2) var(--space-3);border-radius:var(--radius-md);' +
      'font-size:13px;line-height:1.4;background:var(--color-brand,#4f46e5);color:#fff">' +
      escHtml(text) + '</div>' +
      '<span style="font-size:11px;color:var(--color-muted);margin-top:2px">You &middot; ' +
      nowUtc() + '</span>';
    history.appendChild(el);
    scrollDown();
  }

  function appendReplyBubble(text, label, time) {
    var el = document.createElement('div');
    el.style.cssText = 'display:flex;flex-direction:column;align-items:flex-start';
    var bubble = document.createElement('div');
    bubble.className = 'md-content';
    bubble.style.cssText = 'max-width:72%;padding:var(--space-2) var(--space-3);' +
      'border-radius:var(--radius-md);font-size:13px;line-height:1.4;' +
      'background:var(--color-surface-raised,#f1f5f9);color:var(--color-text)';
    bubble.innerHTML = renderMarkdown(text);
    var meta = document.createElement('span');
    meta.style.cssText = 'font-size:11px;color:var(--color-muted);margin-top:2px';
    meta.innerHTML = escHtml(label) + ' &middot; ' + escHtml(time || nowUtc());
    el.appendChild(bubble);
    el.appendChild(meta);
    history.appendChild(el);
    scrollDown();
  }

  // Thinking bubble with a status line (queued → running → done).
  function appendThinking() {
    var el = document.createElement('div');
    el.style.cssText = 'display:flex;flex-direction:column;align-items:flex-start';
    var bubble = document.createElement('div');
    bubble.style.cssText = 'max-width:72%;padding:var(--space-2) var(--space-3);border-radius:var(--radius-md);' +
      'font-size:13px;line-height:1.4;font-style:italic;' +
      'background:var(--color-surface-raised,#f1f5f9);color:var(--color-muted)';
    bubble.textContent = 'thinking…';
    var status = document.createElement('span');
    status.style.cssText = 'font-size:11px;color:var(--color-muted);margin-top:2px';
    status.textContent = 'queued';
    el.appendChild(bubble);
    el.appendChild(status);
    history.appendChild(el);
    scrollDown();
    return { el: el, status: status };
  }

  var STATE_LABEL = {
    queued: 'queued', running: 'running', done: 'done',
    failed: 'failed', cancelled: 'cancelled', blocked: 'blocked'
  };

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var text = input.value.trim();
    if (!text) return;
    input.value = '';
    sendBtn.disabled = true;

    var empty = document.getElementById('chat-empty');
    if (empty) empty.remove();

    appendUserBubble(text);

    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    fetch('/api/agents/' + AGENT_ID + '/chat', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        'X-CSRFToken': csrfMeta ? csrfMeta.content : '',
      },
      body: 'text=' + encodeURIComponent(text),
    })
      .then(function (r) { return r.json(); })
      .then(function (data) { startStream(data.message_id); })
      .catch(function () { sendBtn.disabled = false; });
  });

  function startStream(messageId) {
    var thinking = appendThinking();
    var done = false;

    function finish() {
      if (done) return;
      done = true;
      clearInterval(statusTimer);
      if (es) es.close();
      sendBtn.disabled = false;
    }

    // Poll the cheap status endpoint for the queued → running → done line.
    var statusTimer = setInterval(function () {
      if (done) return;
      fetch('/api/agents/' + AGENT_ID + '/chat/status?after=' + messageId)
        .then(function (r) { return r.json(); })
        .then(function (s) {
          if (done) return;
          thinking.status.textContent = STATE_LABEL[s.state] || s.state || 'queued';
        })
        .catch(function () {});
    }, 3000);

    // SSE: reply arrives whenever it arrives — no client-side give-up.
    var es;
    if (window.EventSource) {
      es = new EventSource('/api/agents/' + AGENT_ID + '/chat/stream?after=' + messageId);
      es.addEventListener('reply', function (ev) {
        var d = JSON.parse(ev.data);
        thinking.el.remove();
        appendReplyBubble(d.text, d.label || AGENT_NAME, d.time);
        finish();
      });
      es.addEventListener('done', function () { finish(); });
      es.addEventListener('error', function () {
        // Network blip: EventSource auto-reconnects. Only give up if the server
        // explicitly closed (readyState CLOSED) — keep waiting otherwise.
        if (es.readyState === EventSource.CLOSED) longPollFallback(messageId, thinking, finish);
      });
    } else {
      longPollFallback(messageId, thinking, finish);
    }
  }

  // Fallback when EventSource is unavailable: poll /chat/since with no give-up.
  function longPollFallback(messageId, thinking, finish) {
    var timer = setInterval(function () {
      fetch('/api/agents/' + AGENT_ID + '/chat/since?after=' + messageId)
        .then(function (r) { return r.text(); })
        .then(function (html) {
          if (!html.trim()) return;
          clearInterval(timer);
          thinking.el.remove();
          var tmp = document.createElement('div');
          tmp.innerHTML = html;
          while (tmp.firstChild) history.appendChild(tmp.firstChild);
          history.querySelectorAll('.md-content').forEach(function (el) {
            el.innerHTML = renderMarkdown(el.textContent);
          });
          scrollDown();
          finish();
        })
        .catch(function () {});
    }, 2000);
  }
})();
