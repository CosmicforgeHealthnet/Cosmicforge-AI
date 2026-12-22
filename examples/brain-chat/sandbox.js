// CosmicForge sandbox app: a reference client for signed-in chats.
// It shows the whole flow a product app follows (guide.html explains it):
//   1. POST /v1/sessions                       start a chat
//   2. GET  /v1/sessions/{id}/stream           keep open: action progress, catch-up
//   3. POST /v1/sessions/{id}/messages         streams one answer (tools, text, cards)
//   4. POST /v1/confirmations/{card}/confirm   the user's OK; progress arrives on 2.
// Development only: the user signs in as "sandbox:<name>" with X-CF-Product: sandbox.
// A real product sends an assistant token from POST /v1/auth/token instead.

const API = window.location.origin;           // served by the API itself at /demo
const PRODUCT = "sandbox";

const el = (id) => document.getElementById(id);
const thread = el("thread");
const input = el("input");
const sendBtn = el("send");
const stopBtn = el("stop");
const statusEl = el("status");
const emptyEl = el("empty");

let user = null;              // the test user's name
let sessionId = null;         // the open chat
let lastSeq = 0;              // the last event shown in this chat (its SSE id)
let listener = null;          // aborts the chat's live stream
let sending = null;           // aborts waiting for the current answer
let pendingView = null;       // the answer bubble waiting for its message.started
const turns = new Map();      // turn_id -> answer bubble
const cards = new Map();      // card_id -> card view

// ─── requests ─────────────────────────────────────────────────────────────────

function authHeaders(extra = {}) {
  return { Authorization: `Bearer sandbox:${user}`, "X-CF-Product": PRODUCT, ...extra };
}

async function call(method, path, { body, accept = "application/json", headers = {}, signal } = {}) {
  log("request", `${method} ${path}`, body);
  const response = await fetch(API + path, {
    method,
    headers: authHeaders({
      Accept: accept,
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...headers,
    }),
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  log(response.ok ? "response" : "error", `${response.status} ${method} ${path}`);
  if (!response.ok) throw await apiError(response);
  return response;
}

// Every error is {"detail": {"code", "message", "data"}}; message can be shown as it is.
async function apiError(response) {
  let detail = { code: "HTTP_" + response.status, message: `The request failed (${response.status}).` };
  try {
    const body = await response.json();
    if (body.detail && typeof body.detail === "object" && !Array.isArray(body.detail)) detail = body.detail;
  } catch { /* not JSON */ }
  log("error", `${detail.code}: ${detail.message}`, detail.data);
  return Object.assign(new Error(detail.message), {
    status: response.status, code: detail.code, data: detail.data,
  });
}

const json = async (response) => response.json();
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// ─── reading a Server-Sent Events stream (same as app.js) ─────────────────────

async function* readEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = { id: null, type: "message", data: "" };
      for (const line of block.split("\n")) {
        if (line.startsWith(":")) continue;                  // heartbeat comment
        const at = line.indexOf(":");
        const field = line.slice(0, at);
        const text = line.slice(at + 1).replace(/^ /, "");
        if (field === "event") event.type = text;
        else if (field === "data") event.data += text;
        else if (field === "id") event.id = text;
      }
      if (event.data) yield { ...event, data: JSON.parse(event.data) };
    }
  }
}

// ─── one place that handles every chat event, from either connection ─────────
// Chat events are an envelope: {seq, type, session_id, turn_id, workflow_id, data}.
// The answer's POST and the chat's GET can carry the same event: skip any seq already shown.

function handle(envelope, source) {
  if (typeof envelope.seq === "number") {
    if (envelope.seq <= lastSeq) return;
    lastSeq = envelope.seq;
  }
  const d = envelope.data || {};
  log(source, `#${envelope.seq} ${envelope.type}`, d);
  switch (envelope.type) {
    case "message.started":
      viewFor(envelope.turn_id, d.user_message);
      break;
    case "tool.started":
      viewFor(envelope.turn_id).tool(d.label || d.tool);
      break;
    case "tool.completed":
    case "tool.failed":
      viewFor(envelope.turn_id).tool(null);
      break;
    case "message.delta":
      viewFor(envelope.turn_id).append(d.text);
      break;
    case "confirmation.required":
      viewFor(envelope.turn_id).card(d);
      break;
    case "message.completed":
      viewFor(envelope.turn_id).finish(d);
      refreshChats();
      break;
    case "error":
      viewFor(envelope.turn_id).fail(d.message);
      break;
    case "workflow.progress":
      cards.get(envelope.workflow_id)?.progress(d.message);
      break;
    case "workflow.completed":
      cards.get(envelope.workflow_id)?.succeeded(d.reference);
      break;
    case "workflow.failed":
      cards.get(envelope.workflow_id)?.failed(d.message);
      break;
    case "confirmation.expired":
      cards.get(d.card_id)?.setStatus("expired", "Expired: ask again for a fresh card.");
      break;
    case "safety.notice":
      setStatus(d.message, "error");
      break;
  }
}

// The answer bubble for a turn: the one we just added for our own message, or a new one
// when the answer came from somewhere else (another device, or after a reload).
function viewFor(turnId, userMessage) {
  if (turnId && turns.has(turnId)) return turns.get(turnId);
  let view = pendingView;
  if (view && !view.turnId) {
    pendingView = null;
  } else {
    if (userMessage) addUser(userMessage);
    view = addAssistant();
  }
  view.turnId = turnId;
  if (turnId) turns.set(turnId, view);
  return view;
}

// ─── the chat's live stream: GET /v1/sessions/{id}/stream ─────────────────────

async function listen(id, signal) {
  let wait = 1000;
  while (!signal.aborted) {
    try {
      const response = await fetch(`${API}/v1/sessions/${id}/stream`, {
        headers: authHeaders({ Accept: "text/event-stream", "Last-Event-ID": String(lastSeq) }),
        signal,
      });
      if (!response.ok) throw await apiError(response);
      log("stream", `connected, Last-Event-ID: ${lastSeq}`);
      wait = 1000;
      for await (const event of readEvents(response)) handle(event.data, "stream");
    } catch (err) {
      if (signal.aborted) return;
      if (err.status === 401 || err.status === 404) return;
      log("error", `stream dropped: ${err.message}; reconnecting`);
    }
    await sleep(wait);
    wait = Math.min(wait * 2, 15000);
  }
}

// Reopening an old chat: show what was said, then skip the stored events silently so the
// live stream only brings what happens from now on.
async function catchUp(id) {
  const response = await call("GET", `/v1/sessions/${id}/stream?after=0&follow=false`, {
    accept: "text/event-stream",
  });
  for await (const event of readEvents(response)) {
    if (typeof event.data.seq === "number") lastSeq = Math.max(lastSeq, event.data.seq);
  }
  log("stream", `caught up to #${lastSeq}`);
}

// ─── chats ────────────────────────────────────────────────────────────────────

async function refreshChats() {
  try {
    const chats = await json(await call("GET", "/v1/sessions"));
    el("chats").replaceChildren(...chats.map((chat) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "chat-item";
      button.textContent = chat.title;
      button.setAttribute("aria-current", chat.session_id === sessionId ? "true" : "false");
      button.onclick = () => openChat(chat.session_id);
      li.append(button);
      return li;
    }));
  } catch { /* shown in the log */ }
}

async function newChat() {
  // The Idempotency-Key makes a retried tap return the same chat instead of a second one.
  const chat = await json(await call("POST", "/v1/sessions", { headers: { "Idempotency-Key": uuid() } }));
  await openChat(chat.session_id, { fresh: true });
  await refreshChats();
}

async function openChat(id, { fresh = false } = {}) {
  listener?.abort();
  sending?.abort();
  sessionId = id;
  lastSeq = 0;
  turns.clear();
  cards.clear();
  thread.replaceChildren();
  emptyEl.hidden = !(fresh);
  if (!fresh) {
    const messages = await json(await call("GET", `/v1/sessions/${id}/messages`));
    for (const m of messages) {
      if (m.role === "user") addUser(m.content);
      else addAssistant().finish({ reply: m.content, cards: [] }, "earlier");
    }
    emptyEl.hidden = messages.length > 0;
    await catchUp(id);
  }
  listener = new AbortController();
  listen(id, listener.signal);
  setStatus(`Signed in as sandbox:${user}`);
  refreshChats();
  input.focus();
}

// ─── sending a message: POST /v1/sessions/{id}/messages ──────────────────────

async function send(text) {
  if (!sessionId) await newChat();
  emptyEl.hidden = true;
  addUser(text);
  const view = addAssistant();
  pendingView = view;
  setBusy(true);
  sending = new AbortController();
  const started = performance.now();
  try {
    const response = await call("POST", `/v1/sessions/${sessionId}/messages`, {
      body: { message: text },
      accept: "text/event-stream",
      headers: { "Idempotency-Key": uuid() },   // a new key per tap; reuse it on a retry
      signal: sending.signal,
    });
    for await (const event of readEvents(response)) handle(event.data, "answer");
    view.timing(((performance.now() - started) / 1000).toFixed(1));
  } catch (err) {
    if (err.name === "AbortError") {
      view.note("Stopped waiting. The answer still finishes on the server and arrives on the live stream.");
    } else {
      view.fail(err.message || "Can't reach the assistant. Check your connection.");
    }
  } finally {
    if (pendingView === view) pendingView = null;
    sending = null;
    setBusy(false);
  }
}

// ─── confirmation cards ───────────────────────────────────────────────────────

function renderCard(card, container) {
  if (cards.has(card.card_id)) return cards.get(card.card_id);
  const node = el("tpl-card").content.firstElementChild.cloneNode(true);
  const q = (s) => node.querySelector(s);
  q(".card-title").textContent = card.title;
  q(".card-lines").replaceChildren(...card.lines.flatMap((line) => {
    const dt = document.createElement("dt"); dt.textContent = line.label;
    const dd = document.createElement("dd"); dd.textContent = line.value;
    return [dt, dd];
  }));
  q(".card-amount").textContent = card.amount ? card.amount.display : "";
  const progress = q(".card-progress");
  const confirmBtn = q(".card-confirm");
  const cancelBtn = q(".card-cancel");
  const expiry = q(".card-expiry");
  let timer = null;

  const view = {
    setStatus(status, text) {
      node.dataset.status = status;
      q(".card-badge").textContent = {
        pending: "Needs your OK", confirmed: "Confirmed", executing: "Working…",
        succeeded: "Done", failed: "Not done", unknown: "Checking…",
        cancelled: "Cancelled", expired: "Expired", void: "Replaced",
      }[status] || status;
      const open = status === "pending";
      confirmBtn.hidden = cancelBtn.hidden = !open;
      if (!open) { clearInterval(timer); expiry.hidden = true; }
      if (text) { progress.hidden = false; progress.textContent = text; }
    },
    progress(text) { view.setStatus("executing", text); },
    succeeded(reference) { view.setStatus("succeeded", reference ? `Done. Reference: ${reference}` : "Done."); },
    failed(message) { view.setStatus("failed", message || "The service refused it. Nothing was done."); },
    apply(latest) {                       // a card returned by GET or POST /v1/confirmations
      const run = latest.execution;
      if (!run) return view.setStatus(latest.status);
      if (run.status === "succeeded") view.succeeded(run.reference);
      else if (run.status === "failed") view.failed(run.message);
      else view.setStatus(run.status, run.message);
      return run.status;
    },
  };

  const tick = () => {
    const left = Math.round((new Date(card.expires_at) - Date.now()) / 1000);
    if (left <= 0) return view.setStatus("expired", "Expired: ask again for a fresh card.");
    expiry.textContent = `Expires in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  };
  if (card.status === "pending") { tick(); timer = setInterval(tick, 1000); }

  confirmBtn.onclick = async () => {
    confirmBtn.disabled = cancelBtn.disabled = true;
    view.setStatus("confirmed", "Sending…");
    try {
      // Safe to repeat: confirming the same card twice runs the action once.
      const latest = await json(await call("POST", `/v1/confirmations/${card.card_id}/confirm`));
      const status = view.apply(latest);
      if (status === "executing" || status === "unknown") poll(card.card_id, view);
    } catch (err) {
      if (err.code === "CARD_CHANGED" && err.data?.card) {
        view.setStatus("void", "The price or details changed. Review the new card below.");
        renderCard(err.data.card, container);
      } else {
        view.setStatus("pending", err.message);
        confirmBtn.disabled = cancelBtn.disabled = false;
      }
    }
  };
  cancelBtn.onclick = async () => {
    confirmBtn.disabled = cancelBtn.disabled = true;
    try {
      view.apply(await json(await call("POST", `/v1/confirmations/${card.card_id}/cancel`)));
    } catch (err) {
      view.setStatus(node.dataset.status, err.message);
      confirmBtn.disabled = cancelBtn.disabled = false;
    }
  };

  cards.set(card.card_id, view);
  container.append(node);
  if (card.status !== "pending") view.apply(card);
  scrollDown();
  return view;
}

// "executing" or "unknown": never confirm again; ask for the card until it settles. The
// live stream usually brings workflow.completed first.
async function poll(cardId, view) {
  for (let i = 0; i < 40; i++) {
    await sleep(3000);
    try {
      const status = view.apply(await json(await call("GET", `/v1/confirmations/${cardId}`)));
      if (status === "succeeded" || status === "failed") return;
    } catch { return; }
  }
}

// ─── rendering ────────────────────────────────────────────────────────────────

function addUser(text) {
  const node = el("tpl-user").content.firstElementChild.cloneNode(true);
  node.querySelector(".bubble").textContent = text;
  thread.append(node);
  scrollDown();
}

function addAssistant() {
  const node = el("tpl-assistant").content.firstElementChild.cloneNode(true);
  const answer = node.querySelector(".answer");
  const toolStatus = node.querySelector(".tool-status");
  const cardBox = node.querySelector(".cards");
  const meta = node.querySelector(".meta");
  let written = "";
  thread.append(node);
  scrollDown();
  const view = {
    turnId: null,
    tool(label) {
      toolStatus.hidden = !label;
      toolStatus.textContent = label ? `${label}…` : "";
    },
    append(text) {
      written += text;
      answer.classList.add("streaming");
      answer.replaceChildren(...paragraphs(written));
      scrollDown();
    },
    card(card) { renderCard(card, cardBox); },
    finish(done, note) {
      view.tool(null);
      answer.classList.remove("streaming");
      answer.replaceChildren(...paragraphs(done.reply || written));
      for (const card of done.cards || []) renderCard(card, cardBox);
      const used = (done.tool_calls || []).map((call) => call.tool).join(", ");
      meta.textContent = [note, used && `tools: ${used}`].filter(Boolean).join(" · ");
      scrollDown();
    },
    timing(seconds) {
      meta.textContent = [meta.textContent, `${seconds} s`].filter(Boolean).join(" · ");
    },
    note(text) {
      const p = document.createElement("p");
      p.className = "hint";
      p.textContent = text;
      node.append(p);
    },
    fail(message) {
      view.tool(null);
      answer.classList.remove("streaming");
      const box = document.createElement("div");
      box.className = "notice";
      box.textContent = message;
      answer.replaceChildren(box);
    },
  };
  return view;
}

// Plain text to safe paragraphs, with **bold** and `code`. No HTML from the server is
// ever inserted as markup.
function paragraphs(text) {
  return text.split(/\n{2,}/).map((part) => {
    const p = document.createElement("p");
    for (const piece of part.split(/(\*\*[^*]+\*\*|`[^`]+`|\n)/)) {
      if (!piece) continue;
      if (piece === "\n") p.append(document.createElement("br"));
      else if (piece.startsWith("**") && piece.endsWith("**")) {
        const b = document.createElement("strong"); b.textContent = piece.slice(2, -2); p.append(b);
      } else if (piece.startsWith("`") && piece.endsWith("`")) {
        const c = document.createElement("code"); c.textContent = piece.slice(1, -1); p.append(c);
      } else p.append(piece);
    }
    return p;
  });
}

// ─── event log ────────────────────────────────────────────────────────────────

function log(kind, text, data) {
  const list = el("events");
  const li = document.createElement("li");
  li.className = `ev ev-${kind}`;
  const head = document.createElement("div");
  const time = new Date().toLocaleTimeString([], { hour12: false });
  head.textContent = `${time}  ${kind.padEnd(8)} ${text}`;
  li.append(head);
  if (data && Object.keys(data).length) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "data";
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(data, null, 2);
    details.append(summary, pre);
    li.append(details);
  }
  list.append(li);
  while (list.children.length > 400) list.firstElementChild.remove();
  list.scrollTop = list.scrollHeight;
}

// ─── controls ────────────────────────────────────────────────────────────────

function setBusy(busy) {
  sendBtn.hidden = busy;
  stopBtn.hidden = !busy;
  input.disabled = busy;
  if (busy) setStatus("Answering…", "busy");
  else { setStatus(`Signed in as sandbox:${user}`); input.focus(); }
}

function setStatus(text, state = "idle") {
  statusEl.textContent = text;
  statusEl.dataset.state = state;
}

function scrollDown() {
  const chat = el("chat");
  chat.scrollTop = chat.scrollHeight;
}

function autosize() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
}

function remember(name) {
  try { name ? localStorage.setItem("sandbox-user", name) : localStorage.removeItem("sandbox-user"); }
  catch { /* storage blocked */ }
}

async function signIn(name) {
  user = name;
  el("signin-error").hidden = true;
  try {
    await call("GET", "/v1/sessions");               // checks the sign-in works
  } catch (err) {
    user = null;
    el("signin-error").hidden = false;
    el("signin-error").textContent = err.code === "UNKNOWN_PRODUCT"
      ? "The sandbox isn't set up on this server (run products.registry dev-setup)."
      : err.message;
    return;
  }
  remember(name);
  el("signin").hidden = true;
  el("workspace").hidden = false;
  el("signout").hidden = false;
  sessionId = null;
  thread.replaceChildren();
  emptyEl.hidden = false;
  setStatus(`Signed in as sandbox:${user}`);
  await refreshChats();
  input.focus();
}

function signOut() {
  listener?.abort();
  sending?.abort();
  user = sessionId = null;
  remember(null);
  el("workspace").hidden = true;
  el("signout").hidden = true;
  el("signin").hidden = false;
  setStatus("Signed out");
  el("name").focus();
}

el("signin-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const name = el("name").value.trim();
  if (/^[A-Za-z0-9]{1,40}$/.test(name)) signIn(name);
});
el("signout").addEventListener("click", signOut);
el("new-chat").addEventListener("click", () => newChat().catch(() => {}));

el("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || sending) return;
  input.value = "";
  autosize();
  send(text);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    el("composer").requestSubmit();
  }
});
input.addEventListener("input", autosize);
stopBtn.addEventListener("click", () => sending?.abort());

document.querySelectorAll(".suggestion").forEach((button) =>
  button.addEventListener("click", () => { if (!sending) send(button.textContent); })
);

el("log-toggle").addEventListener("click", (e) => {
  const open = el("eventlog").hidden;
  el("eventlog").hidden = !open;
  e.currentTarget.setAttribute("aria-pressed", String(open));
});
el("log-clear").addEventListener("click", () => el("events").replaceChildren());

let saved = null;
try { saved = localStorage.getItem("sandbox-user"); } catch { /* storage blocked */ }
if (saved) { el("name").value = saved; signIn(saved); } else el("name").focus();
