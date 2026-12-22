// CosmicForge public assistant: a small reference client for POST /v1/brain/messages.
// It shows how to read a Server-Sent Events response with fetch (EventSource can't POST),
// how to handle each event, how to stop an answer, and how errors arrive.

const API = window.location.origin;           // served by the API itself at /demo
const MAX_HISTORY = 20;                        // the brain accepts at most 20 earlier turns

const el = (id) => document.getElementById(id);
const thread = el("thread");
const input = el("input");
const sendBtn = el("send");
const stopBtn = el("stop");
const statusEl = el("status");
const emptyEl = el("empty");

let history = [];                              // [{role, content}], oldest first
let controller = null;                         // aborts the current answer

// ─── reading a Server-Sent Events stream ──────────────────────────────────────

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

// ─── sending a message ────────────────────────────────────────────────────────

async function ask(text) {
  emptyEl.hidden = true;
  addUser(text);
  const view = addAssistant();
  setBusy(true);
  controller = new AbortController();
  const started = performance.now();
  let written = "";

  try {
    const response = await fetch(`${API}/v1/brain/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
      body: JSON.stringify({ message: text, history: history.slice(-MAX_HISTORY) }),
      signal: controller.signal,
    });
    if (!response.ok) throw await apiError(response);   // 422, 429, 503: plain JSON errors

    for await (const event of readEvents(response)) {
      switch (event.type) {
        case "message.started":
          view.typing();
          break;
        case "message.delta":
          written += event.data.text;
          view.write(written);
          break;
        case "message.completed": {
          const seconds = ((performance.now() - started) / 1000).toFixed(1);
          view.finish(event.data.reply, event.data.sources, `via ${event.data.route} · ${seconds} s`);
          history.push({ role: "user", content: text }, { role: "assistant", content: event.data.reply });
          setStatus("Ready");
          break;
        }
        case "error":
          view.fail(event.data.message, text);
          setStatus("Unavailable", "error");
          break;
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      view.finish(written || "Stopped.", [], "stopped");
      setStatus("Ready");
    } else {
      view.fail(err.message || "Can't reach the assistant. Check your connection.", text);
      setStatus(err.status === 429 ? "Slow down" : "Offline", "error");
    }
  } finally {
    controller = null;
    setBusy(false);
  }
}

async function apiError(response) {
  let message = `The request failed (${response.status}).`;
  try {
    const body = await response.json();
    message = body.detail?.message || message;
    const wait = body.detail?.data?.retry_after_seconds;
    if (wait) message += ` Try again in ${wait} s.`;
  } catch { /* not JSON */ }
  return Object.assign(new Error(message), { status: response.status });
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
  const sources = node.querySelector(".sources");
  const meta = node.querySelector(".meta");
  thread.append(node);
  scrollDown();
  return {
    typing() { /* the template already shows "Writing…" */ },
    write(text) {
      answer.classList.add("streaming");
      answer.replaceChildren(...paragraphs(text));
      scrollDown();
    },
    finish(text, found, note) {
      answer.classList.remove("streaming");
      answer.replaceChildren(...paragraphs(text));
      if (found && found.length) {
        sources.hidden = false;
        sources.replaceChildren(...found.map((s) => {
          const li = document.createElement("li");
          li.textContent = `[${s.id}] ${s.title}`;
          return li;
        }));
      }
      meta.textContent = note;
      scrollDown();
    },
    fail(message, retryText) {
      answer.classList.remove("streaming");
      answer.replaceChildren();
      const box = document.createElement("div");
      box.className = "notice";
      box.textContent = message;
      const retry = document.createElement("button");
      retry.className = "btn-quiet";
      retry.type = "button";
      retry.textContent = "Try again";
      retry.onclick = () => { node.remove(); thread.lastElementChild?.remove(); ask(retryText); };
      box.append(retry);
      answer.append(box);
    },
  };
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

// ─── controls ────────────────────────────────────────────────────────────────

function setBusy(busy) {
  sendBtn.hidden = busy;
  stopBtn.hidden = !busy;
  input.disabled = busy;
  if (busy) setStatus("Answering…", "busy");
  else input.focus();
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

el("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || controller) return;
  input.value = "";
  autosize();
  ask(text);
});

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    el("composer").requestSubmit();
  }
});
input.addEventListener("input", autosize);
stopBtn.addEventListener("click", () => controller?.abort());

el("clear").addEventListener("click", () => {
  controller?.abort();
  history = [];
  thread.replaceChildren();
  emptyEl.hidden = false;
  setStatus("Ready");
  input.focus();
});

document.querySelectorAll(".suggestion").forEach((button) =>
  button.addEventListener("click", () => ask(button.textContent))
);

input.focus();
