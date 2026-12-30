"use strict";

/* Switchboard text page (SB-09).
 *
 * Protocol (switchboard/CONTRACT.md, gateway.py): JSON text frames
 * over /ws. Client sends hello, text {text, client_id} and stop.
 * Server sends state {call, lanes, tasks}, say {id, lane, text},
 * show {lane, text}, card {approval, text}, heard {text, client_id}
 * and error {message}. The device token travels only as a WebSocket
 * subprotocol alongside "switchboard"; it is kept in session storage
 * for this tab only and is never written to any log, URL or page text.
 *
 * Every value from the gateway is inserted as text, never as markup,
 * so words from an AI or a file stay data on this page too.
 *
 * Reconnect: after a drop (including a gateway restart) the page
 * retries with backoff, resends hello, then resends any message that
 * was never answered, with the same client_id, so the gateway can
 * replay its reply instead of making a second task. Frames already
 * shown from that reply are not shown twice.
 */

/* Approval cards (SB-20). A tap tells the gateway which card, as
 * shown, was tapped. The gateway checks and records it once and
 * answers with the address, which this page then opens in the browser;
 * the switchboard executes nothing.
 * The list mirrors approvals.ALLOWED_TARGETS: https scheme, allowed
 * host only (github.com pull requests). */
const APPROVAL_HOSTS = ["github.com"];

function allowedApprovalTarget(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch (err) {
    return false;
  }
  if (parsed.protocol !== "https:") return false;
  if (parsed.username || parsed.password) return false;
  return APPROVAL_HOSTS.includes(parsed.host); // host includes any port
}

function approvalTap(card) {
  if (card.used) {
    addConversation("Approval", "That card was already used."
      + " A tap accepts once.", "error");
    return;
  }
  const detail = card.detail;
  if (!detail || typeof detail.target !== "string" || !detail.target) {
    addConversation("Approval", "This card has no target."
      + " Nothing was opened.", "error");
    return;
  }
  if (detail.expires && Date.now() / 1000 >= detail.expires) {
    card.used = true;
    addConversation("Approval", "That card has expired."
      + " Nothing was opened.", "error");
    renderWaiting();
    return;
  }
  if (!allowedApprovalTarget(detail.target)) {
    addConversation("Approval", "That address is not on the allowed"
      + " list. Nothing was opened.", "error");
    return;
  }
  if (!isConnected()) {
    addConversation("Approval", "Not connected, so the tap was not"
      + " recorded. Nothing was opened.", "error");
    return;
  }
  if (card.tab) return; // tapped already, waiting for the answer
  // The tab is opened inside the tap, or the browser blocks it; it gets
  // its address only when the gateway has accepted the tap.
  card.tab = window.open("", "_blank");
  if (!card.tab) {
    addConversation("Approval", "The browser blocked the new tab. Allow"
      + " pop-ups for this page, then tap again.", "error");
    return;
  }
  card.tab.opener = null;
  socket.send(JSON.stringify({ type: "tap", approval: detail.approval,
    digest: String(detail.digest || "") }));
}

function closeApprovalTab(card) {
  if (card.tab) card.tab.close();
  card.tab = null;
}

// The gateway's answer to a tap: an address to open, or the reason.
function approvalAnswer(frame) {
  const card = cards.find((item) =>
    String(item.approval) === String(frame.approval));
  if (!card || !card.tab) return; // this page did not tap
  card.used = true;
  if (frame.target && frame.target === card.detail.target &&
      allowedApprovalTarget(frame.target)) {
    // Open the real page; Brian acts there under his own sign-in.
    card.tab.location.replace(frame.target);
    card.tab = null;
    addConversation("Approval", "Opened " + frame.target
      + ". Act there under your own sign-in; the switchboard executed"
      + " nothing.", "card");
  } else {
    closeApprovalTab(card);
    addConversation("Approval", String(frame.text ||
      "That approval was refused.") + " Nothing was opened.", "error");
  }
  renderWaiting();
}

const TOKEN_KEY = "switchboard-token";
const THEME_KEY = "switchboard-theme";
const BACKOFF_START_MS = 500;
const BACKOFF_MAX_MS = 15000;
const CALL_STATES = ["idle", "listening", "thinking", "speaking"];
const ATTENTION_STATES = ["blocked", "awaiting_approval", "unknown"];

const el = (id) => document.getElementById(id);
const statusEl = el("connection-status");
const callStateEl = el("call-state");
const tokenForm = el("token-form");
const tokenInput = el("token");
const reconnectButton = el("reconnect");
const forgetButton = el("forget-token");
const themeButton = el("theme");
const laneStrip = el("lane-strip");
const lanesEmpty = el("lanes-empty");
const conversationEl = el("conversation");
const conversationEmpty = el("conversation-empty");
const messageForm = el("message-form");
const messageInput = el("message");
const stopButton = el("stop");
const headphonesBox = el("headphones");
const callButton = el("call");
const taskList = el("task-list");
const tasksEmpty = el("tasks-empty");
const waitingList = el("waiting-list");
const waitingEmpty = el("waiting-empty");

let socket = null;
let wantConnected = false;
let reconnectTimer = null;
let backoffMs = BACKOFF_START_MS;
let failedAttempts = 0;
let lanes = [];
let tasks = [];
let cards = []; // approval cards seen, for the waiting list
let pending = []; // messages not yet answered, oldest first
let clientCounter = 0;
const heardClientIds = new Set();
const seenSayIds = new Set();

/* -- call audio (SB-12) ---------------------------------------------
 *
 * The audio module is preloaded early, but the AudioContext is never
 * reached through this promise: it is created and resumed inside the
 * tap that starts the call, synchronously, or phones stay silent.
 */
const audioModulePromise = import("./audio.js").catch(() => null);
let callActive = false;
let served = false; // this page has held the one call before
let callEpoch = 0; // bumped by every start and every end
let callCtx = null;
let callStopMic = null;
let speaker = null;

function storedToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY) || "";
  } catch (err) {
    return "";
  }
}

function setStatus(message, isError) {
  statusEl.textContent = message;
  statusEl.className = isError ? "status error" : "status";
}

function setCallState(state) {
  callStateEl.textContent = state;
  callStateEl.className = "pill " + state;
}

function isConnected() {
  return socket !== null && socket.readyState === WebSocket.OPEN;
}

function updateControls() {
  stopButton.disabled = !isConnected();
  reconnectButton.disabled = isConnected() || !storedToken();
}

function laneName(laneId) {
  if (!laneId) return "";
  const lane = lanes.find((entry) => entry && entry.id === laneId);
  return lane && lane.name ? String(lane.name) : String(laneId);
}

function addConversation(who, text, className) {
  const item = document.createElement("li");
  if (className) item.className = className;
  const whoEl = document.createElement("span");
  whoEl.className = "who";
  whoEl.textContent = who;
  const body = document.createElement("span");
  body.textContent = text;
  item.appendChild(whoEl);
  item.appendChild(body);
  conversationEl.appendChild(item);
  conversationEmpty.hidden = true;
  item.scrollIntoView({ block: "nearest" });
}

function laneStateText(lane) {
  if (!lane.enabled) return "not available yet";
  const parts = [lane.live ? "live" : "async"];
  const mine = tasks.filter((task) => task && task.lane === lane.id);
  const running = mine.filter((task) => task.state === "running").length;
  const queued = mine.filter((task) => task.state === "queued").length;
  if (running) parts.push("working on " + running);
  if (queued) parts.push(queued + " queued");
  if (lane.cost_class === "paid") parts.push("paid");
  return parts.join(" · ");
}

function renderLanes() {
  laneStrip.replaceChildren();
  lanesEmpty.hidden = lanes.length > 0;
  for (const lane of lanes) {
    if (!lane || !lane.id) continue;
    const name = lane.name ? String(lane.name) : String(lane.id);
    const stateText = laneStateText(lane);
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    const working = tasks.some(
      (task) => task && task.lane === lane.id && task.state === "running");
    button.className = "lane" + (lane.enabled ? "" : " off") +
      (working ? " working" : "");
    button.setAttribute(
      "aria-label", "Address " + name + " (" + stateText + ")");
    const nameEl = document.createElement("span");
    nameEl.className = "lane-name";
    nameEl.textContent = name;
    const stateEl = document.createElement("span");
    stateEl.className = "lane-state";
    stateEl.textContent = stateText;
    button.appendChild(nameEl);
    button.appendChild(stateEl);
    button.addEventListener("click", () => {
      const current = messageInput.value;
      // Choosing another AI replaces the name, it does not add one.
      const named = lanes.map((other) => String(other.name || other.id) + ",")
        .find((start) => current.startsWith(start));
      const rest = named ? current.slice(named.length).trimStart() : current;
      messageInput.value = name + ", " + rest;
      messageInput.focus();
      messageInput.setSelectionRange(
        messageInput.value.length, messageInput.value.length);
    });
    item.appendChild(button);
    laneStrip.appendChild(item);
  }
}

function renderTasks() {
  taskList.replaceChildren();
  tasksEmpty.hidden = tasks.length > 0;
  for (const task of tasks) {
    if (!task) continue;
    const item = document.createElement("li");
    if (ATTENTION_STATES.includes(task.state)) item.className = "attention";
    const title = task.title ? String(task.title) : "(no title)";
    const bits = ["#" + String(task.id), title];
    item.textContent = bits.join(" ");
    const meta = document.createElement("span");
    meta.className = "hint";
    meta.textContent = " — " + laneName(task.lane) + " · " +
      String(task.state || "unknown");
    item.appendChild(meta);
    taskList.appendChild(item);
  }
}

function renderWaiting() {
  waitingList.replaceChildren();
  const entries = [];
  for (const card of cards) {
    if (card.used) continue; // decided or expired: no longer waiting
    entries.push({ text: card.text, attention: true, card: card });
  }
  for (const task of tasks) {
    if (task && ATTENTION_STATES.includes(task.state)) {
      const title = task.title ? String(task.title) : "(no title)";
      entries.push({
        text: "Task #" + String(task.id) + " " + title + " — " +
          laneName(task.lane) + " · " + String(task.state),
        attention: true,
      });
    }
  }
  for (const message of pending) {
    entries.push({
      text: (message.sent ? "Waiting for a reply: " : "Waiting to send: ") +
        message.text,
      attention: false,
    });
  }
  waitingEmpty.hidden = entries.length > 0;
  for (const entry of entries) {
    const item = document.createElement("li");
    if (entry.attention) item.className = "attention";
    item.textContent = entry.text;
    if (entry.card) {
      const tap = document.createElement("button");
      tap.type = "button";
      tap.className = "approval-tap";
      tap.textContent = "Tap to open";
      tap.addEventListener("click", () => approvalTap(entry.card));
      item.appendChild(document.createTextNode(" "));
      item.appendChild(tap);
    }
    waitingList.appendChild(item);
  }
}

function renderAll() {
  renderLanes();
  renderTasks();
  renderWaiting();
}

/* -- sending, one message at a time so replies stay in order ------- */

function makeClientId() {
  clientCounter += 1;
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return "web-" + Date.now().toString(36) + "-" + clientCounter + "-" +
    Math.floor(Math.random() * 0xffffffff).toString(36);
}

function pumpQueue() {
  const next = pending[0];
  if (!next || next.sent || !isConnected()) {
    renderWaiting();
    return;
  }
  socket.send(JSON.stringify({
    type: "text",
    text: next.text,
    client_id: next.clientId,
  }));
  next.sent = true;
  renderWaiting();
}

function finishPending() {
  pending.shift();
  pumpQueue();
}

/* -- frames from the gateway --------------------------------------- */

// Suppress a frame already shown when a reply is replayed after a
// reconnect resend of the same client_id.
function alreadyShown(frame) {
  const current = pending[0];
  if (!current || !current.sent) return false;
  const key = [frame.type, frame.lane || "",
    frame.approval === undefined ? "" : String(frame.approval),
    frame.text || frame.message || ""].join("|");
  if (current.replay && current.seen.has(key)) return true;
  current.seen.add(key);
  return false;
}

function handleFrame(frame) {
  if (!frame || typeof frame.type !== "string") return;

  if (frame.type === "state") {
    served = true;
    failedAttempts = 0;
    backoffMs = BACKOFF_START_MS;
    if (CALL_STATES.includes(frame.call)) setCallState(frame.call);
    // "Hang up", once goodbye has been said, ends the call here too:
    // the microphone goes off. A named idle is not that moment.
    if (callActive && frame.call === "idle" && !frame.action) endCall(true);
    if (Array.isArray(frame.lanes)) lanes = frame.lanes;
    if (Array.isArray(frame.tasks)) {
      tasks = frame.tasks;
      renderAll();
      // A state carrying the task list after our message was heard
      // is the end of that reply: the message is answered, so it is
      // never resent and the next waiting message may go.
      const current = pending[0];
      if (current && current.sent && current.heard) finishPending();
    } else {
      renderLanes();
    }
    return;
  }

  if (frame.type === "heard") {
    const current = pending.find(
      (message) => message.clientId === frame.client_id) || pending[0];
    if (current) current.heard = true;
    if (frame.client_id && heardClientIds.has(frame.client_id)) return;
    if (frame.client_id) heardClientIds.add(frame.client_id);
    addConversation("You", String(frame.text || ""), "you");
    return;
  }

  if (frame.type === "cut") {
    // Interrupted: the sound already sent here must stop as well.
    if (speaker) speaker.stop();
    return;
  }

  if (frame.type === "say") {
    if (frame.id !== null && frame.id !== undefined) {
      if (seenSayIds.has(frame.id)) return;
      seenSayIds.add(frame.id);
    }
    if (frame.text) {
      addConversation(laneName(frame.lane) || "Switchboard",
        String(frame.text), "");
    }
    return;
  }

  if (frame.type === "show") {
    if (!frame.text || alreadyShown(frame)) return;
    const held = frame.data && frame.data.held;
    addConversation(
      held ? "Held — who is it for?" : (laneName(frame.lane) || "Switchboard"),
      String(frame.text), "");
    return;
  }

  if (frame.type === "open") {
    approvalAnswer(frame);
    return;
  }

  if (frame.type === "card") {
    if (alreadyShown(frame)) return;
    const text = frame.text
      ? String(frame.text)
      : "Approval " + String(frame.approval) + " is waiting.";
    // The card detail (action, target, expires, state) travels in the
    // frame's data; it is data to check, never a command to run.
    const data = frame.data && typeof frame.data === "object"
      ? frame.data : null;
    const detail = data && String(data.approval) === String(frame.approval)
      ? data : null;
    const existing = cards.find((card) =>
      String(card.approval) === String(frame.approval));
    if (existing) {
      // Together: the list must say what a tap would accept.
      if (detail) { existing.detail = detail; existing.text = text; }
    } else {
      cards.push({ approval: frame.approval, text: text, detail: detail,
        used: false });
    }
    addConversation("Approval waiting", text, "card");
    renderWaiting();
    return;
  }

  if (frame.type === "error") {
    if (alreadyShown(frame)) {
      const refused = pending[0];
      if (refused && refused.sent && !refused.heard) finishPending();
      return;
    }
    addConversation("Switchboard",
      String(frame.message || "Something went wrong."), "error");
    // An error before the message was heard means it was refused
    // (for example too long): do not resend it forever.
    const current = pending[0];
    if (current && current.sent && !current.heard) finishPending();
  }
}

/* -- connection, with backoff reconnect ---------------------------- */

function scheduleReconnect(busy) {
  if (reconnectTimer !== null) return;
  const delay = backoffMs;
  backoffMs = Math.min(backoffMs * 2, BACKOFF_MAX_MS);
  const seconds = Math.max(1, Math.round(delay / 1000));
  let message = (busy
    ? "Another page or device has the call. Trying again in "
    : "Disconnected. Reconnecting in ") + seconds +
    (seconds === 1 ? " second…" : " seconds…");
  if (failedAttempts >= 3 && !busy) {
    message += " If this keeps failing, check the gateway is running" +
      " and the token is the one it was started with.";
  }
  setStatus(message, true);
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, delay);
}

function connect() {
  if (!wantConnected || socket !== null) return;
  const token = storedToken();
  if (!token) {
    setStatus("Not connected. Enter the device token to connect.", true);
    updateControls();
    return;
  }
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  const scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
  const url = scheme + window.location.host + "/ws";
  let ws;
  try {
    ws = new WebSocket(url, ["switchboard", token]);
  } catch (err) {
    // A token with spaces or similar cannot travel as a subprotocol.
    // Say so plainly, without repeating the token anywhere.
    wantConnected = false;
    setCallState("disconnected");
    setStatus("That token cannot be used in a browser connection." +
      " Use the long random value the gateway was started with.", true);
    updateControls();
    return;
  }
  socket = ws;
  ws.binaryType = "arraybuffer";
  setCallState("connecting");
  setStatus("Connecting…", false);
  updateControls();

  ws.addEventListener("open", () => {
    if (socket !== ws) return;
    setStatus("Connected.", false);
    updateControls();
    sayHello();
    // Resend anything unanswered with its original client_id.
    pumpQueue();
  });

  ws.addEventListener("message", (event) => {
    if (socket !== ws) return;
    if (event.data instanceof ArrayBuffer) {
      // Streamed 44.1 kHz PCM16 for the last "say": play it, no gaps.
      if (speaker) speaker.playPcm16(event.data);
      return;
    }
    if (typeof event.data !== "string") return;
    let frame;
    try {
      frame = JSON.parse(event.data);
    } catch (err) {
      return;
    }
    handleFrame(frame);
  });

  ws.addEventListener("close", (event) => {
    if (socket !== ws) return;
    socket = null;
    // The socket closing ends the call, even while the browser is
    // still asking for the microphone: the epoch guard in startCall
    // then releases the microphone and resets the button.
    if (callActive) endCall(false);
    cards.forEach(closeApprovalTab); // no answer will come now
    failedAttempts += 1;
    const current = pending[0];
    if (current && current.sent) {
      current.sent = false;
      current.replay = true; // its reply may be replayed; dedupe it
    }
    setCallState("disconnected");
    updateControls();
    renderWaiting();
    if (!wantConnected) {
      setStatus("Disconnected.", false);
      return;
    }
    if (event.code === 1013 && !served) {
      // One active call: another tab or phone holds it, so wait for
      // Reconnect now. A page that was connected keeps trying: after a
      // change of network it is its own old connection in the way.
      wantConnected = false;
      setStatus("Another call is already active. Close that page," +
        " then choose Reconnect now.", true);
      updateControls();
      return;
    }
    scheduleReconnect(event.code === 1013);
  });

  // A close event always follows; it carries everything we can say.
  ws.addEventListener("error", () => {});
}

function dropSocket() {
  const old = socket;
  socket = null; // so the close handler will not run: tidy up here
  if (callActive) endCall(false);
  cards.forEach(closeApprovalTab);
  const current = pending[0];
  if (current && current.sent) {
    current.sent = false;
    current.replay = true;
  }
  if (old) old.close();
}

/* -- controls ------------------------------------------------------- */

tokenForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const entered = tokenInput.value.trim();
  if (entered) {
    try {
      sessionStorage.setItem(TOKEN_KEY, entered);
    } catch (err) {
      setStatus("This browser would not keep the token for the tab.", true);
      return;
    }
    tokenInput.value = "";
    tokenInput.placeholder = "Token saved for this tab — type to replace";
  } else if (!storedToken()) {
    setStatus("Enter the device token first.", true);
    tokenInput.focus();
    return;
  } else if (isConnected()) {
    setStatus("Already connected. Type a message below.", false);
    messageInput.focus();
    return;
  }
  wantConnected = true;
  failedAttempts = 0;
  backoffMs = BACKOFF_START_MS;
  dropSocket();
  connect();
});

reconnectButton.addEventListener("click", () => {
  wantConnected = true;
  backoffMs = BACKOFF_START_MS;
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  connect();
});

forgetButton.addEventListener("click", () => {
  wantConnected = false;
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  try {
    sessionStorage.removeItem(TOKEN_KEY);
  } catch (err) { /* nothing kept, nothing to remove */ }
  tokenInput.value = "";
  tokenInput.placeholder = "";
  dropSocket();
  setCallState("disconnected");
  setStatus("Token forgotten for this tab. Enter it to connect again.", false);
  updateControls();
  renderWaiting();
});

messageForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = messageInput.value.trim();
  if (!text) {
    setStatus("Type a message first — a name first, for example" +
      " “Pi, check the build”.", true);
    messageInput.focus();
    return;
  }
  pending.push({
    clientId: makeClientId(),
    text: text,
    sent: false,
    heard: false,
    replay: false,
    seen: new Set(),
  });
  messageInput.value = "";
  if (!isConnected() && !storedToken()) {
    setStatus("Message waiting. Enter the device token to connect" +
      " and it will send.", true);
  }
  pumpQueue();
  messageInput.focus();
});

messageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    messageForm.requestSubmit();
  }
});

// With headphones the switchboard cannot hear itself, so it listens
// for more than stop words while it speaks.
function sayHello() {
  if (!isConnected()) return;
  socket.send(JSON.stringify(
    { type: "hello", headphones: headphonesBox.checked }));
}

headphonesBox.addEventListener("change", sayHello);

stopButton.addEventListener("click", () => {
  if (speaker) speaker.stop(); // drop queued speech at once
  if (isConnected()) {
    socket.send(JSON.stringify({ type: "stop" }));
  }
});

/* -- the call: microphone in, streamed speech out (SB-12) ---------- */

function micErrorText(err) {
  const name = err && err.name ? String(err.name) : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "The browser refused the microphone. Allow microphone access " +
      "for this page, then tap Start call again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No microphone was found. Plug one in, or open this page in " +
      "a browser with a microphone.";
  }
  if (name === "NotReadableError" || name === "AbortError") {
    return "The microphone is busy in another app. Close it and tap " +
      "Start call again.";
  }
  return "The microphone could not be started. Check the microphone " +
    "settings and try again.";
}

async function endCall(sendStop) {
  // Bumping the epoch ends any start still waiting for the browser:
  // a second tap, or the socket closing mid-prompt.
  callEpoch += 1;
  const wasActive = callActive;
  callActive = false;
  releaseWakeLock(); // the screen may sleep once the call is over
  if (sendStop && isConnected()) {
    socket.send(JSON.stringify({ type: "audio_stop" }));
  }
  if (callStopMic) { callStopMic(); callStopMic = null; }
  if (speaker) { speaker.stop(); speaker = null; }
  const ctx = callCtx;
  callCtx = null;
  if (ctx) {
    try { await ctx.close(); } catch (err) { /* already closed */ }
  }
  if (wasActive) {
    callButton.textContent = "Start call";
    setCallState(isConnected() ? "idle" : "disconnected");
    if (isConnected()) setStatus("Connected.", false);
  }
  updateControls();
}

callButton.addEventListener("click", () => {
  if (callActive) {
    // Second tap ends the call, even while the browser is still
    // asking for the microphone.
    endCall(true);
    return;
  }
  if (!isConnected()) {
    setStatus("Connect with the device token first, then tap Start call.",
      true);
    return;
  }
  // Sound starts inside the tap: create and resume the context here,
  // synchronously, before any await or promise, or phones stay silent.
  let ctx;
  try {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    ctx = new Ctor();
    ctx.resume();
  } catch (err) {
    setStatus("This browser cannot record or play audio.", true);
    return;
  }
  // Keep the screen awake for the length of the call. Asked, not
  // awaited: the tap's sound must start synchronously, and the
  // helper guards itself when the browser has no wake lock.
  requestWakeLock();
  startCall(ctx);
});

async function startCall(ctx) {
  callActive = true;
  callCtx = ctx;
  const epoch = ++callEpoch;
  // Any later await ends here unless nothing took the call over.
  const stale = () => epoch !== callEpoch || !callActive;

  callButton.textContent = "Stop call";
  updateControls();
  setStatus("Starting the call…", false);

  // The gateway is told before the microphone starts sending.
  if (isConnected()) {
    socket.send(JSON.stringify({ type: "audio_start" }));
  }

  const audio = await audioModulePromise;
  if (stale()) return; // whoever ended this call has cleaned up
  if (!audio) {
    await endCall(true);
    setStatus("Audio files could not load. Reload the page and try again.",
      true);
    return;
  }
  speaker = audio.createSpeaker(ctx);

  let stopMic;
  try {
    stopMic = await audio.startMicrophone(ctx, {
      onPcm: (samples) => {
        if (stale() || !isConnected()) return;
        socket.send(samples);
      },
    });
  } catch (err) {
    if (stale()) return;
    await endCall(true);
    setStatus(micErrorText(err), true);
    return;
  }

  // The prompt is answered: the tap may meanwhile have been stopped,
  // or the socket may have closed while the browser asked. Only this
  // call's microphone is released: a newer call may be running.
  if (stale()) { stopMic(); return; }
  callStopMic = stopMic;
  if (!isConnected()) {
    await endCall(false);
    setStatus("The connection closed while the microphone was starting. " +
      "Reconnect, then tap Start call again.", true);
    return;
  }
  setCallState("listening");
  setStatus("On a call. The microphone is on.", false);
}

function effectiveDark() {
  const theme = document.documentElement.getAttribute("data-theme");
  if (theme === "dark") return true;
  if (theme === "light") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function paintThemeButton() {
  const dark = effectiveDark();
  themeButton.textContent = dark ? "Light mode" : "Dark mode";
  themeButton.setAttribute("aria-pressed", dark ? "true" : "false");
}

themeButton.addEventListener("click", () => {
  const next = effectiveDark() ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    sessionStorage.setItem(THEME_KEY, next);
  } catch (err) { /* theme simply will not stick */ }
  paintThemeButton();
});

/* -- phone app (SB-21) ---------------------------------------------
 *
 * Installable page, screen awake during the call, and plain words
 * when the switchboard cannot be reached. The manifest link is added
 * at runtime so the page markup keeps exactly its two resource
 * files; the service worker (sw.js) caches the page files only,
 * never a message, and never the /ws socket.
 */

let wakeLock = null;

async function requestWakeLock() {
  // Some browsers have no wake lock at all: the call still works,
  // the screen may simply sleep. Denied or failing degrades too.
  if (!("wakeLock" in navigator) || wakeLock) return;
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => { wakeLock = null; });
  } catch (err) {
    wakeLock = null; // unavailable here; nothing to say, nothing to do
  }
}

function releaseWakeLock() {
  if (!wakeLock) return;
  const lock = wakeLock;
  wakeLock = null;
  lock.release().catch(() => { /* already released */ });
}

function registerPageApp() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => {
      // Offline caching simply will not happen; the page still works.
    });
  }
}

window.addEventListener("offline", () => {
  setStatus("You are offline — the switchboard cannot be reached." +
    " Messages typed now wait below and send when it returns.", true);
});

registerPageApp();

window.addEventListener("online", () => {
  if (isConnected()) setStatus("Connected.", false);
  if (wantConnected && socket === null) {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    connect();
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  // The browser drops the wake lock when the page is hidden: take
  // it again while the call is still active.
  if (callActive) requestWakeLock();
  if (wantConnected && socket === null && reconnectTimer === null) {
    connect();
  }
});

/* -- start ---------------------------------------------------------- */

try {
  const savedTheme = sessionStorage.getItem(THEME_KEY);
  if (savedTheme === "dark" || savedTheme === "light") {
    document.documentElement.setAttribute("data-theme", savedTheme);
  }
} catch (err) { /* follow the system theme */ }
paintThemeButton();
renderAll();
updateControls();

if (storedToken()) {
  tokenInput.placeholder = "Token saved for this tab — type to replace";
  wantConnected = true;
  connect();
} else {
  setCallState("disconnected");
  setStatus("Not connected. Enter the device token to connect.", false);
}
