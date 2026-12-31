import { renderReport } from "./feedback.js?v=2";

const ACCESS_TOKEN_STORAGE = "rehearse.supabase.access";

const state = {
  ready: false,
  signedIn: false,
  accessToken: "",
  authConfig: null,
  credentialId: "",
  savingSettings: false,
  baseUrl: "",
  modelEndpoints: new Map(),
  sending: false,
  connecting: false,
  typing: false,
  paused: false,
  finalizing: false,
  connectionText: "Ready",
  loadingConversation: false,
  voiceAttempt: 0,
  navigation: 0,
  conversations: [],
  historyRequest: 0,
  archiving: new Set(),
  activeConversationId: null,
  materials: [],
  messages: [],
  ws: null,
  micCtx: null,
  stream: null,
  playbackCtx: null,
  playingOpening: false,
  audioQueue: [],
  queueRunning: false,
  allChunksSent: false,
  replyText: "",
  playbackError: "",
  pendingText: null,
  currentSource: null,
  currentUserText: "",
  liveUserMessage: null,
  liveAssistantMessage: null,
  assistantChunkText: "",
  assistantHasTtsChunks: false,
};

const els = {
  sessionCheck: document.getElementById("session-check"),
  loginPage: document.getElementById("login-page"),
  loginForm: document.getElementById("login-form"),
  loginEmail: document.getElementById("login-email"),
  loginPassword: document.getElementById("login-password"),
  loginStatus: document.getElementById("login-status"),
  signIn: document.getElementById("sign-in"),
  signOut: document.getElementById("sign-out"),
  history: document.getElementById("chat-history"),
  chatPage: document.getElementById("chat-page"),
  settingsPage: document.getElementById("settings-page"),
  settingsTitle: document.getElementById("settings-title"),
  settingsLink: document.getElementById("settings-link"),
  chatLink: document.getElementById("chat-link"),
  list: document.getElementById("conversation-list"),
  conversationRow: document.getElementById("conversation-row"),
  search: document.getElementById("history-search"),
  newConversation: document.getElementById("new-conversation"),
  renameDialog: document.getElementById("rename-dialog"),
  renameForm: document.getElementById("rename-form"),
  renameInput: document.getElementById("rename-input"),
  renameStatus: document.getElementById("rename-status"),
  cancelRename: document.getElementById("cancel-rename"),
  saveRename: document.getElementById("save-rename"),
  connection: document.getElementById("connection-state"),
  messages: document.getElementById("messages"),
  sessionName: document.getElementById("session-name"),
  historyEmpty: document.getElementById("history-empty"),
  historyError: document.getElementById("history-error"),
  closeConversation: document.getElementById("close-conversation"),
  composer: document.getElementById("composer"),
  input: document.getElementById("message-input"),
  send: document.getElementById("send-message"),
  voice: document.getElementById("voice-toggle"),
  pause: document.getElementById("pause-voice"),
  pauseIcon: document.getElementById("pause-icon"),
  mode: document.getElementById("toggle-typing"),
  editor: document.getElementById("typed-answer"),
  keyForm: document.getElementById("model-key-form"),
  baseUrl: document.getElementById("model-base-url"),
  modelEndpoints: document.getElementById("model-endpoints"),
  urlHelp: document.getElementById("model-url-help"),
  keyInput: document.getElementById("model-key"),
  saveSettings: document.getElementById("save-model-settings"),
  clearKey: document.getElementById("clear-model-key"),
  keyHelp: document.getElementById("model-key-help"),
  settingsStatus: document.getElementById("settings-status"),
};

function setConnection(text) {
  state.connectionText = text;
  if (state.paused) text = "Paused";
  const ready = text === "Ready" || text === "Connected";
  const active = ["Listening", "Finalizing", "Thinking", "Speaking", "Paused"].includes(text);
  els.connection.toggleAttribute("data-error", !ready && !active &&
    !["Disconnected", "Connecting microphone"].includes(text));
  els.connection.toggleAttribute("data-active", Boolean(state.ws && (ready || active)));
  els.connection.textContent = ready ? (state.ws ? "Mic on" : "") : text;
}

async function api(path, options = {}) {
  const accessToken = state.accessToken;
  const response = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(accessToken && { Authorization: `Bearer ${accessToken}` }),
      ...options.headers,
    },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.headers.get("X-Rehearse-Login-Required") === "1" &&
        accessToken === state.accessToken) {
      requestSignIn("Sign in to continue.");
    }
    const detail = typeof payload.detail === "string" ? payload.detail : "The request could not be completed.";
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return payload;
}

function savedAccessToken() {
  try {
    return sessionStorage.getItem(ACCESS_TOKEN_STORAGE) || "";
  } catch {
    return "";
  }
}

function setAccessToken(token) {
  state.accessToken = token;
  try {
    if (token) sessionStorage.setItem(ACCESS_TOKEN_STORAGE, token);
    else sessionStorage.removeItem(ACCESS_TOKEN_STORAGE);
  } catch {}
}

function conversationPath(id) {
  return id ? `/conversations/${id}` : "/";
}

function setActiveConversation(id) {
  state.activeConversationId = id;
  const path = conversationPath(id);
  els.chatLink.href = path;
  if (id && window.location.pathname !== path) {
    window.history.pushState(null, "", path);
  }
}

function updateControls() {
  const settingsAvailable = state.signedIn && state.ready && window.isSecureContext;
  const keyAvailable = settingsAvailable && !state.savingSettings && Boolean(state.credentialId);
  els.baseUrl.disabled = els.keyInput.disabled = els.saveSettings.disabled = els.clearKey.disabled =
    !settingsAvailable || state.savingSettings;
  els.clearKey.hidden = !state.credentialId;
  els.input.disabled = !keyAvailable || state.loadingConversation || Boolean(interview?.finished_at);
  updateComposer();
  if (!window.isSecureContext && state.signedIn) setConnection("Open Rehearse over HTTPS to use your API key.");
}

function labelControl(button, label) {
  button.title = label;
  button.setAttribute("aria-label", label);
}

function updateSendButton() {
  els.send.hidden = !state.typing || !els.input.value.trim();
  els.send.disabled = els.send.hidden || els.input.disabled || state.sending;
}

function updateComposer() {
  endInterview.hidden = !interview || Boolean(interview.finished_at);
  endInterview.disabled = state.sending || state.loadingConversation || state.connecting;

  els.newConversation.disabled = state.sending || state.loadingConversation || state.finalizing;
  const connected = Boolean(state.ws && !state.connecting);
  const blocked = els.input.disabled || state.sending;
  els.editor.hidden = !state.typing;
  els.input.placeholder = state.credentialId ? "Type your answer…" : "Add your API key in Settings to start.";
  els.input.readOnly = state.sending;
  els.voice.hidden = els.pause.hidden = state.typing;
  els.voice.disabled = blocked && !state.connecting && !connected;
  labelControl(els.voice, state.connecting ? "Cancel connection" : connected ? "Disconnect microphone" : "Connect microphone");
  els.pause.disabled = !connected || state.finalizing;
  els.pause.toggleAttribute("data-resume", state.paused);
  labelControl(els.pause, state.paused ? "Resume interview" : "Pause interview");
  els.pauseIcon.setAttribute("d", state.paused ? "M7 4l12 8-12 8Z" : "M8 5v14M16 5v14");
  els.mode.disabled = state.sending || state.loadingConversation || state.finalizing;
  els.mode.setAttribute("aria-expanded", String(state.typing));
  labelControl(els.mode, state.typing ? "Switch to voice" : "Type instead");
  updateSendButton();
  updateAnswer();
}

function updateAnswer() {
  answer.hidden = state.typing;
  let words = state.liveUserMessage?.content;
  if (!state.credentialId) words = "Add your API key in Settings to start.";
  else if (!words) {
    if (state.paused) words = "Interview paused.";
    else if (state.playingOpening) words = "Listen to the first question…";
    else if (state.connecting) words = "Connecting…";
    else words = state.ws ? "Start speaking…" : "Tap the microphone to start speaking.";
  }
  if (answer.textContent !== words) {
    answer.textContent = words;
    answer.scrollTop = answer.scrollHeight;
  }
  answer.classList.toggle("hint", !state.liveUserMessage || words === "…");
}

function switchMode() {
  state.typing = !state.typing;
  if (state.typing) {
    const draft = state.liveUserMessage?.content;
    if (draft && draft !== "…" && !state.liveAssistantMessage) {
      els.input.value = [els.input.value.trimEnd(), draft].filter(Boolean).join(" ");
    }
    disconnectVoice("Ready");
  } else {
    updateComposer();
  }
  const target = state.typing ? els.input : els.voice;
  (target.disabled ? els.mode : target).focus();
}

function togglePause() {
  const socket = state.ws;
  if (socket?.readyState !== WebSocket.OPEN || els.pause.disabled) return;
  state.paused = !state.paused;
  // Wait for the recognizer to flush the held words before capturing more.
  state.finalizing = state.paused;
  for (const track of state.stream.getAudioTracks()) track.enabled = !state.paused;
  socket.send(JSON.stringify({ type: state.paused ? "pause" : "resume" }));
  const context = state.playbackCtx;
  const playback = state.paused ? context.suspend() : context.resume();
  playback.catch(() => {
    if (state.ws === socket) disconnectVoice("Could not change playback. Reconnect your microphone.");
  });
  updateComposer();
  setConnection(state.connectionText);
}

function normalizeBaseUrl(value) {
  try {
    const url = new URL(value.trim());
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
        url.search || url.hash) return "";
    return url.origin + url.pathname.replace(/\/+$/, "");
  } catch {
    return "";
  }
}

function updateSettingsHelp() {
  const model = state.modelEndpoints.get(normalizeBaseUrl(els.baseUrl.value));
  els.urlHelp.textContent = model
    ? `Model for this endpoint: ${model}`
    : "Choose an endpoint supported by this deployment.";
  if (!window.isSecureContext) {
    els.keyHelp.textContent = "Open Rehearse over HTTPS to use an API key.";
    return;
  }
  const sameEndpoint = normalizeBaseUrl(els.baseUrl.value) === state.baseUrl;
  els.keyHelp.textContent = state.credentialId && sameEndpoint
    ? "Saved for this account. Leave blank to keep the key, or enter a replacement."
    : state.credentialId
      ? "Enter a new key for this endpoint. Saving replaces your previous key."
      : "Your key is encrypted and saved for everyone signed in to this account.";
}

function currentChatPath(path = window.location.pathname) {
  if (path === "/settings" || path === "/settings/") return "/settings";
  return /^\/conversations\/[0-9a-f-]+$/i.test(path) ? path : "/";
}

const historyToggle = document.getElementById("history-toggle");
const mobileMenu = document.querySelector(".mobile-menu");
const historyBody = document.getElementById("history-body");
const shade = document.getElementById("history-shade");
const narrow = window.matchMedia("(max-width: 780px)");
const overlay = window.matchMedia("(max-width: 1119px)");

function setHistoryOpen(open) {
  document.body.classList.toggle("history-open", open);
  historyBody.hidden = !open;
  historyToggle.setAttribute("aria-expanded", String(open));
  mobileMenu.setAttribute("aria-expanded", String(open));
  shade.hidden = !open || !overlay.matches;
  els.chatPage.inert = !shade.hidden;
  els.history.inert = narrow.matches && !open;
}

function closeHistory() {
  setHistoryOpen(false);
  (narrow.matches ? mobileMenu : historyToggle).focus();
}

historyToggle.addEventListener("click", () => {
  if (historyBody.hidden) setHistoryOpen(true);
  else closeHistory();
});
mobileMenu.addEventListener("click", () => {
  setHistoryOpen(true);
  historyToggle.focus();
});
shade.addEventListener("click", closeHistory);
for (const media of [narrow, overlay]) {
  media.addEventListener("change", () => setHistoryOpen(!historyBody.hidden));
}
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !historyBody.hidden &&
      !document.querySelector("dialog[open]") && !event.defaultPrevented) {
    closeHistory();
  }
});

function showPage(focus = false) {
  els.sessionCheck.hidden = true;
  if (setup.open) setup.close();
  const login = !state.signedIn;
  const settings = !login && currentChatPath() === "/settings";
  els.loginPage.hidden = !login;
  els.history.hidden = els.chatPage.hidden = login || settings;
  els.settingsPage.hidden = !settings;
  setHistoryOpen(!login && !settings && (!overlay.matches || !state.activeConversationId));
  document.body.classList.toggle("login-open", login);
  document.body.classList.toggle("settings-open", settings);
  document.title = login ? "Sign in · Rehearse" : settings ? "Settings · Rehearse" : "Rehearse";
  els.keyInput.value = "";
  if (settings) {
    if (els.renameDialog.open) els.renameDialog.close();
    if (state.ws || state.connecting) disconnectVoice("Ready");
    els.baseUrl.value = state.baseUrl;
    els.settingsStatus.textContent = "";
    updateSettingsHelp();
  }
  if (focus) {
    const target = login ? els.loginEmail : settings ? els.settingsTitle
      : state.activeConversationId ? els.sessionName : historyToggle;
    target.focus();
  }
}

function requestSignIn(message = "", returnPath = currentChatPath()) {
  const wasSignedIn = state.signedIn;
  state.signedIn = state.ready = false;
  setAccessToken("");
  state.credentialId = "";
  els.settingsStatus.textContent = "";
  if (!["/login", "/login/"].includes(window.location.pathname)) {
    window.history.replaceState({ returnPath }, "", "/login");
  }
  if (wasSignedIn) {
    for (const controller of uploads.values()) controller.abort();
    if (setup.open) setup.close();
    state.historyRequest += 1;
    state.conversations = [];
    els.search.value = "";
    if (els.renameDialog.open) els.renameDialog.close();
    resetWorkspace();
  }
  els.loginPassword.value = "";
  els.loginStatus.textContent = message;
  els.signIn.disabled = !state.authConfig;
  showPage(true);
}

function navigate(event) {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (window.location.href !== event.currentTarget.href) {
    const entry = event.currentTarget === els.settingsLink
      ? { conversationId: state.activeConversationId } : null;
    window.history.pushState(entry, "", event.currentTarget.href);
  }
  restorePage();
}

const entries = document.getElementById("transcript-entries");
const latest = document.getElementById("transcript-latest");
const promptText = document.getElementById("prompt-text");
const answer = document.getElementById("answer-preview");
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const messageContents = new WeakMap();
let displayedConversation;
let followTranscript = true;

function scrollToLatest() {
  followTranscript = true;
  latest.hidden = true;
  els.messages.scrollTop = els.messages.scrollHeight;
}

els.messages.addEventListener("scroll", () => {
  const { scrollHeight, scrollTop, clientHeight } = els.messages;
  followTranscript = scrollHeight - scrollTop - clientHeight < 24;
  latest.hidden = followTranscript;
});
latest.addEventListener("click", () => {
  scrollToLatest();
  els.messages.focus();
});
new ResizeObserver(() => {
  if (followTranscript) scrollToLatest();
}).observe(els.messages);

function messageNode(message) {
  const existing = messageContents.get(message);
  if (existing) return existing.parentElement;
  const item = document.createElement("article");
  item.className = `message ${message.role}`;
  if (message.id) {
    item.id = "turn-" + message.id;
    item.tabIndex = -1;
  }
  const role = document.createElement("div");
  role.className = "role";
  role.textContent = message.role === "user" ? "You" : "AI interviewer";
  const date = message.created_at ? new Date(message.created_at) : new Date();
  if (Number.isFinite(date.getTime())) {
    const time = document.createElement("time");
    time.className = "message-time";
    time.dateTime = date.toISOString();
    time.title = date.toLocaleString();
    time.textContent = clock.format(date);
    role.append(time);
  }
  const content = document.createElement("div");
  content.className = "message-content";
  content.textContent = message.content;
  messageContents.set(message, content);
  item.append(role, content);
  return item;
}

const promptLatest = document.getElementById("prompt-latest");
const earlierWords = document.getElementById("prompt-earlier");
const newestWords = document.getElementById("prompt-newest");
const sentences = Intl.Segmenter && new Intl.Segmenter(undefined, { granularity: "sentence" });
let displayedPrompt;
let followPrompt = true;
let lastPromptScroll = 0;

function followReply(smooth = false) {
  followPrompt = true;
  promptLatest.hidden = true;
  promptText.scrollTo({
    top: promptText.scrollHeight,
    behavior: smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ? "smooth" : "instant",
  });
}

promptText.addEventListener("scroll", () => {
  const { scrollTop, scrollHeight, clientHeight } = promptText;
  // Smooth scrolling also fires scroll events. Only moving back breaks following.
  if (scrollHeight - clientHeight - scrollTop < 3) followPrompt = true;
  else if (scrollTop < lastPromptScroll) followPrompt = false;
  lastPromptScroll = scrollTop;
  promptText.classList.toggle("scrolled", scrollTop > 4);
  promptLatest.hidden = followPrompt;
});
promptLatest.addEventListener("click", () => {
  followReply(true);
  promptText.focus({ preventScroll: true });
});
new ResizeObserver(() => {
  if (followPrompt) followReply();
}).observe(promptText);

function showPrompt(turn, text) {
  const changed = displayedPrompt !== turn;
  if (!changed && promptText.textContent === text) return;
  displayedPrompt = turn;

  // Keep the newest sentence bright, including on a saved or typed reply.
  const last = sentences?.segment(text).containing(text.trimEnd().length - 1);
  const split = last?.index ?? 0;
  earlierWords.textContent = text.slice(0, split);
  newestWords.textContent = text.slice(split);
  if (changed || followPrompt) followReply(!changed);
}

function updateCurrentTurn() {
  const interviewer = state.messages.findLast((message) => message.role === "assistant");
  const thinking = state.messages.at(-1)?.pending;
  const prompt = thinking ? "Thinking…" : interviewer?.content || "What would you like to practice?";
  showPrompt(thinking ? state.messages.at(-1) : interviewer, prompt);
  updateAnswer();
}

// Revise the live turn in place so interim words never clear the transcript.
function updateMessage(message, content) {
  if (message.content === content) return;
  message.content = content;
  const node = messageContents.get(message);
  if (node?.isConnected) {
    node.textContent = content;
    updateCurrentTurn();
    if (followTranscript) scrollToLatest();
  }
}

function renderMessages() {
  const turns = state.messages.filter(({ role }) => role === "user" || role === "assistant");
  const changed = displayedConversation !== state.activeConversationId;
  displayedConversation = state.activeConversationId;
  els.messages.hidden = !turns.length;
  document.getElementById("transcript-empty").hidden = Boolean(turns.length);
  // Keep existing nodes in place when a new speaker joins the log.
  turns.forEach((message, index) => {
    const node = messageNode(message);
    const current = entries.children[index];
    if (!current) entries.append(node);
    else if (current !== node) current.replaceWith(node);
  });
  while (entries.childElementCount > turns.length) entries.lastElementChild.remove();
  updateCurrentTurn();
  if (changed || followTranscript || !turns.length) scrollToLatest();
}

function startLiveMessage(role, content = "") {
  const message = { role, content };
  state.messages.push(message);
  renderMessages();
  return message;
}

function resetLiveMessages() {
  state.liveUserMessage = null;
  state.liveAssistantMessage = null;
  state.assistantChunkText = "";
  state.assistantHasTtsChunks = false;
  state.currentUserText = "";
}

function appendPlayedAssistantChunk(text) {
  if (!text) return;
  if (!state.liveAssistantMessage) state.liveAssistantMessage = startLiveMessage("assistant");
  state.assistantChunkText = [state.assistantChunkText, text].filter(Boolean).join(" ");
  updateMessage(state.liveAssistantMessage, state.assistantChunkText);
}

function renderConversationList() {
  const selected = state.conversations.find((item) => item.id === state.activeConversationId);
  els.sessionName.textContent = selected?.title || (state.activeConversationId ? "New conversation" : "");
  const query = els.search.value.trim().toLowerCase();
  const visible = state.conversations.filter((conversation) => {
    const haystack = `${conversation.title} ${conversation.preview || ""}`.toLowerCase();
    return haystack.includes(query);
  });

  const rows = document.createDocumentFragment();
  for (const conversation of visible) {
    const row = els.conversationRow.content.firstElementChild.cloneNode(true);
    const item = row.querySelector(".conversation-item");
    const rename = row.querySelector(".rename-conversation");
    const archive = row.querySelector(".archive-conversation");
    const active = conversation.id === state.activeConversationId;
    row.classList.toggle("active", active);
    if (active) item.setAttribute("aria-current", "true");
    rename.disabled = archive.disabled = state.archiving.has(conversation.id);
    if (!archive.disabled) {
      item.href = conversationPath(conversation.id);
      item.addEventListener("click", navigate);
    }
    item.querySelector("strong").textContent = conversation.title;
    item.querySelector("span").textContent = conversation.finished_at
      ? "Interview feedback" : conversation.preview || "No messages yet";
    rename.setAttribute("aria-label", `Rename ${conversation.title}`);
    archive.setAttribute("aria-label", `Archive ${conversation.title}`);
    rename.addEventListener("click", () => openRenameDialog(conversation));
    archive.addEventListener("click", () => archiveConversation(conversation.id));
    rows.append(row);
  }
  els.list.replaceChildren(rows);
  els.historyEmpty.hidden = visible.length > 0;
  els.historyEmpty.textContent = query ? "No matching conversations." : "No conversations yet.";
}

async function loadConversations() {
  const request = ++state.historyRequest;
  const conversations = await api("/api/conversations");
  if (request !== state.historyRequest) return;
  state.conversations = conversations;
  renderConversationList();
}

function openRenameDialog(conversation) {
  if (els.saveRename.disabled || state.archiving.has(conversation.id)) return;
  els.renameForm.dataset.id = conversation.id;
  els.renameInput.value = conversation.title;
  els.renameStatus.textContent = "";
  els.renameDialog.showModal();
  els.renameInput.select();
}

async function archiveConversation(conversationId) {
  if (state.archiving.has(conversationId)) return;
  state.archiving.add(conversationId);
  renderConversationList();
  try {
    await api(`/api/conversations/${conversationId}`, {
      method: "PATCH",
      body: JSON.stringify({ archived: true }),
    });
    state.conversations = state.conversations.filter((item) => item.id !== conversationId);
    if (state.activeConversationId === conversationId && !state.loadingConversation) {
      closeConversation();
    }
    await loadConversations().catch(() => {});
  } catch (error) {
    setConnection(error.message);
  } finally {
    state.archiving.delete(conversationId);
    renderConversationList();
  }
}

async function loadConversation(conversationId) {
  const navigation = ++state.navigation;
  els.historyError.hidden = true;
  state.loadingConversation = true;
  disconnectVoice();
  try {
    const conversation = await api(`/api/conversations/${conversationId}`);
    if (navigation !== state.navigation || state.archiving.has(conversationId)) return;
    if (state.activeConversationId !== conversationId) {
      els.input.value = "";
    }
    setActiveConversation(conversation.id);
    state.messages = conversation.messages || [];
    selectInterview(conversation);
    setMaterials(conversation.materials || []);
    resetLiveMessages();
    renderConversationList();
    renderMessages();
    setConnection("Ready");
    if (overlay.matches) setHistoryOpen(false);
    els.sessionName.focus();
  } catch (error) {
    if (navigation !== state.navigation || !state.signedIn) return;
    window.history.replaceState(null, "", conversationPath(state.activeConversationId));
    els.historyError.textContent = error.message;
    els.historyError.hidden = false;
    setHistoryOpen(true);
  } finally {
    if (navigation === state.navigation) {
      state.loadingConversation = false;
      updateControls();
    }
  }
}

function closeConversation() {
  window.history.pushState(null, "", "/");
  resetWorkspace();
  setHistoryOpen(true);
  (els.list.querySelector(".conversation-item[href]") || els.newConversation).focus();
}

els.closeConversation.addEventListener("click", closeConversation);

function resetWorkspace(conversation = null) {
  els.historyError.hidden = true;
  state.navigation += 1;
  state.loadingConversation = false;
  disconnectVoice();
  setActiveConversation(conversation?.id ?? null);
  state.messages = conversation?.messages || [];
  if (conversation) {
    state.conversations.unshift({ ...conversation, materials: undefined });
    els.search.value = "";
  }
  selectInterview(conversation);
  setMaterials(conversation?.materials || []);
  resetLiveMessages();
  els.input.value = "";
  updateSendButton();
  setConnection("Ready");
  renderConversationList();
  renderMessages();
}

async function ensureConversation(navigation) {
  if (state.activeConversationId) return state.activeConversationId;
  const conversation = await api("/api/conversations", {
    method: "POST",
    body: JSON.stringify({ title: "New conversation" }),
  });
  if (navigation !== state.navigation) return null;
  setActiveConversation(conversation.id);
  state.messages = [];
  resetLiveMessages();
  renderConversationList();
  renderMessages();
  return conversation.id;
}

async function sendTextMessage(content) {
  if (els.send.disabled || interview?.finished_at) return;
  const navigation = state.navigation;
  const credentialId = state.credentialId;
  const baseUrl = state.baseUrl;
  const userMessage = { role: "user", content, pending: true };
  state.sending = true;
  updateControls();
  try {
    const conversationId = await ensureConversation(navigation);
    if (!conversationId || credentialId !== state.credentialId || baseUrl !== state.baseUrl) return;
    state.messages.push(userMessage);
    els.input.value = "";
    updateSendButton();
    renderMessages();
    setConnection("Thinking");
    const result = await api(`/api/conversations/${conversationId}/messages`, {
      method: "POST",
      headers: { "X-Rehearse-Credential": credentialId, "X-OpenAI-Base-URL": baseUrl },
      body: JSON.stringify({ content }),
    });
    if (navigation === state.navigation && conversationId === state.activeConversationId) {
      state.messages = state.messages.filter((message) => message !== userMessage);
      state.messages.push(...result.messages);
      setConnection("Ready");
      renderMessages();
    }
    await loadConversations().catch(() => {
      if (navigation === state.navigation) setConnection("Message sent. History could not refresh.");
    });
  } catch (error) {
    if (navigation === state.navigation) {
      state.messages = state.messages.filter((message) => message !== userMessage);
      if (!els.input.value) els.input.value = content;
      setConnection(error.message);
      renderMessages();
    }
  } finally {
    state.sending = false;
    updateControls();
  }
}

async function setupMic() {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  let ctx;
  try {
    ctx = new AudioContext({ sampleRate: 16000 });
    await ctx.audioWorklet.addModule("/audio-worklet.js");
    return { stream, ctx };
  } catch (error) {
    releaseMic(stream, ctx);
    throw error;
  }
}

function releaseMic(stream, ctx) {
  stream?.getTracks().forEach((track) => track.stop());
  ctx?.close().catch(() => {});
}

function startMicStream(socket) {
  const source = state.micCtx.createMediaStreamSource(state.stream);
  const node = new AudioWorkletNode(state.micCtx, "pcm-processor");
  node.port.onmessage = (event) => {
    if (state.ws === socket && !state.paused && !state.playingOpening &&
        !waitingForSpeech && socket.readyState === WebSocket.OPEN) {
      socket.send(event.data);
    }
  };
  source.connect(node);
}

function stopPlayback() {
  try { state.currentSource?.stop(); } catch {}
  try { state.playbackCtx?.close(); } catch {}
  state.currentSource = null;
  state.playbackCtx = null;
  state.playingOpening = false;
  state.audioQueue = [];
  state.queueRunning = false;
  state.allChunksSent = false;
  state.replyText = "";
  state.playbackError = "";
  state.pendingText = null;
}

async function scheduleAudio(arrayBuffer, text, socket) {
  const context = state.playbackCtx;
  const decoded = await context.decodeAudioData(arrayBuffer.slice(0));
  if (state.ws !== socket) return;
  if (!state.paused && context.state !== "running") {
    throw new Error("Browser paused audio. Reconnect the microphone to enable playback.");
  }
  return new Promise((resolve) => {
    const source = context.createBufferSource();
    source.buffer = decoded;
    source.connect(context.destination);
    source.onended = () => {
      if (state.currentSource === source) state.currentSource = null;
      resolve();
    };
    // The new interview's audio clock starts on click. Setup and synthesis count toward the pause.
    source.start(state.playingOpening ? Math.max(context.currentTime, 2.5) : 0);
    state.currentSource = source;
    if (!state.playingOpening) appendPlayedAssistantChunk(text);
  });
}

async function drainAudioQueue(socket) {
  if (state.queueRunning) return;
  state.queueRunning = true;
  els.voice.classList.add("speaking");

  while (state.ws === socket && state.audioQueue.length) {
    const item = state.audioQueue.shift();
    try {
      await scheduleAudio(item.buffer, item.text, socket);
    } catch (error) {
      if (state.ws === socket) {
        state.playbackError = "Playback failed. Check sound permissions and reconnect the microphone.";
        console.warn("Voice playback failed", error.name, error.message);
      }
    }
  }

  if (state.ws !== socket) return;
  state.queueRunning = false;
  els.voice.classList.remove("speaking");
  finishPlayback(socket);
}

function finishPlayback(socket) {
  if (!state.allChunksSent || state.queueRunning || state.audioQueue.length) return;
  const playbackFailed = Boolean(state.playbackError);
  state.allChunksSent = false;
  state.playingOpening = false;
  state.liveUserMessage = null;
  updateAnswer();
  if (state.playbackError) {
    if (state.replyText && state.liveAssistantMessage) {
      updateMessage(state.liveAssistantMessage, state.replyText);
    }
    setConnection(state.playbackError);
  } else {
    setConnection("Ready");
  }
  state.replyText = "";
  state.playbackError = "";
  if (socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "tts_playback_done", failed: playbackFailed }));
  }
}

// Resume on the user gesture, before creating the conversation or requesting the mic.
function unlockPlayback() {
  const playback = new AudioContext();
  playback.resume().catch((error) => {
    if (state.playbackCtx === playback) disconnectVoice("Cannot start audio: " + error.message);
  });
  return playback;
}

async function connectVoice(openingPlayback = null) {
  if (!navigator.mediaDevices) {
    setConnection("Microphone is unavailable in this browser context");
    return;
  }
  const navigation = state.navigation;
  const attempt = ++state.voiceAttempt;
  const credentialId = state.credentialId;
  const baseUrl = state.baseUrl;
  state.connecting = true;
  updateControls();
  setConnection("Connecting microphone");
  try {
    state.playbackCtx = openingPlayback ?? unlockPlayback();
    const conversationId = await ensureConversation(navigation);
    if (!conversationId || attempt !== state.voiceAttempt) return;
    const mic = await setupMic();
    if (attempt !== state.voiceAttempt) {
      releaseMic(mic.stream, mic.ctx);
      return;
    }
    state.stream = mic.stream;
    state.micCtx = mic.ctx;
    const url = new URL(`/ws/conversations/${conversationId}/voice`, window.location.href);
    url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(url);
    savedVoiceTurn = false;
    state.ws = socket;
    configureVoiceSocket(socket, credentialId, baseUrl, state.accessToken, Boolean(openingPlayback));
  } catch (error) {
    if (attempt === state.voiceAttempt) disconnectVoice(error.message);
  }
}

function configureVoiceSocket(socket, credentialId, baseUrl, accessToken, speakOpening) {
  let errorMessage = "";
  socket.binaryType = "arraybuffer";
  socket.onopen = () => {
    if (state.ws === socket) {
      socket.send(JSON.stringify({
        type: "model_key", credential_id: credentialId, base_url: baseUrl, access_token: accessToken,
        speak_opening: speakOpening,
      }));
    }
    accessToken = "";
  };
  socket.onmessage = async (event) => {
    if (state.ws !== socket) return;
    if (event.data instanceof ArrayBuffer) {
      if (waitingForSpeech) return;
      state.audioQueue.push({ buffer: event.data, text: state.pendingText });
      state.pendingText = null;
      drainAudioQueue(socket);
      return;
    }

    const msg = JSON.parse(event.data);
    if (msg.type === "turn_saved") {
      savedVoiceTurn = true;
      savedInterviewerText = msg.text;
      if (waitingForSpeech) {
        prepareLastAnswer(els.input.value.trim());
        return;
      }
    }
    if (waitingForSpeech && msg.type === "finish_ready") {
      const preview = state.liveUserMessage?.content;
      const draft = msg.check_text && preview && preview !== "…" ? preview : msg.text;
      prepareLastAnswer([els.input.value.trim(), draft].filter(Boolean).join(" "), msg.check_text);
      return;
    }
    if (waitingForSpeech && (msg.type === "turn_error" || msg.type === "error")) {
      prepareLastAnswer(finalDraft(), true);
      return;
    }
    if (msg.type === "sign_in_required") {
      requestSignIn("Sign in to continue.");
      return;
    }
    if (msg.type === "config") {
      try {
        state.playingOpening = Boolean(msg.speak_opening);
        startMicStream(socket);
        state.connecting = false;
        updateControls();
        els.voice.classList.add("connected");
        setConnection(state.playingOpening ? "Thinking" : "Connected");
      } catch (error) {
        disconnectVoice(error.message);
      }
    }
    if (msg.type === "vad" && msg.event === "speech_started") {
      savedVoiceTurn = false;
      els.voice.classList.add("speaking");
      if (!msg.continuation || !state.liveUserMessage) {
        resetLiveMessages();
        state.liveUserMessage = startLiveMessage("user", "…");
      }
      updateAnswer();
      setConnection("Listening");
    }
    if (msg.type === "vad" && msg.event === "speech_ended") {
      els.voice.classList.remove("speaking");
      state.finalizing = true;
      updateComposer();
      setConnection("Finalizing");
    }
    if (msg.type === "interim") {
      savedVoiceTurn = false;
      if (!state.liveUserMessage) state.liveUserMessage = startLiveMessage("user");
      updateMessage(state.liveUserMessage, msg.text || "…");
    }
    if (msg.type === "transcript") {
      state.currentUserText = msg.text;
      if (!state.liveUserMessage) state.liveUserMessage = startLiveMessage("user");
      updateMessage(state.liveUserMessage, msg.text);
    }
    if (msg.type === "llm_start") {
      state.assistantChunkText = "";
      state.assistantHasTtsChunks = false;
      state.liveAssistantMessage = startLiveMessage("assistant", "Thinking...");
      setConnection("Thinking");
    }
    if (msg.type === "tts_chunk_start") {
      state.pendingText = msg.text;
      state.assistantHasTtsChunks = true;
      setConnection("Speaking");
    }
    if (msg.type === "llm_done") {
      state.finalizing = false;
      updateComposer();
      state.replyText = msg.text;
      if (!state.liveUserMessage && state.currentUserText) {
        state.liveUserMessage = startLiveMessage("user", state.currentUserText);
      }
      if (state.liveUserMessage && state.currentUserText) {
        updateMessage(state.liveUserMessage, state.currentUserText);
      }
      if (!state.liveAssistantMessage) {
        state.liveAssistantMessage = startLiveMessage("assistant", msg.text);
      } else if (!state.assistantChunkText && !state.assistantHasTtsChunks) {
        updateMessage(state.liveAssistantMessage, msg.text);
      }
      state.currentUserText = "";
      renderMessages();
      await loadConversations().catch(() => {});
    }
    if (msg.type === "tts_stream_end") {
      if (msg.audio_incomplete || msg.total_chunks === 0) {
        state.playbackError = "Speech output was unavailable. The full reply is in the transcript.";
      }
      state.allChunksSent = true;
      finishPlayback(socket);
    }
    if (msg.type === "voice_paused") {
      state.finalizing = false;
      updateComposer();
    }
    if (msg.type === "turn_error") {
      state.finalizing = false;
      state.messages = state.messages.filter(
        (message) => message !== state.liveUserMessage && message !== state.liveAssistantMessage,
      );
      resetLiveMessages();
      updateComposer();
      els.voice.classList.remove("speaking");
      renderMessages();
    }
    if (msg.type === "error" || msg.type === "turn_error") {
      errorMessage = msg.message;
      if (state.paused) {
        disconnectVoice(errorMessage);
        return;
      }
      setConnection(errorMessage);
    }
  };

  socket.onclose = () => {
    accessToken = "";
    if (state.ws === socket && waitingForSpeech) prepareLastAnswer(finalDraft(), true);
    else if (state.ws === socket) disconnectVoice(errorMessage || "Disconnected");
  };
}

function disconnectVoice(message = "Disconnected") {
  const socket = state.ws;
  savedVoiceTurn = false;
  state.paused = state.finalizing = false;
  // A disconnected partial turn was never saved to this conversation.
  if (state.liveUserMessage && !state.liveAssistantMessage) {
    state.messages = state.messages.filter((item) => item !== state.liveUserMessage);
    state.liveUserMessage = null;
    renderMessages();
  }
  resetLiveMessages();
  state.voiceAttempt += 1;
  state.connecting = false;
  state.ws = null;
  socket?.close();
  releaseMic(state.stream, state.micCtx);
  state.stream = null;
  state.micCtx = null;
  stopPlayback();
  els.voice.classList.remove("connected", "speaking");
  updateControls();
  setConnection(message);
}

els.settingsLink.addEventListener("click", navigate);
els.chatLink.addEventListener("click", navigate);
async function restorePage() {
  if (!state.signedIn) {
    requestSignIn();
    return;
  }
  const path = currentChatPath();
  if (path === "/settings") {
    // Keep the return link intact across a settings refresh without fetching the transcript.
    state.navigation += 1;
    state.loadingConversation = false;
    const returnId = window.history.state?.conversationId;
    const previous = state.conversations.find((item) => item.id === returnId);
    els.chatLink.href = conversationPath(previous?.id || state.activeConversationId);
  } else {
    const selected = state.conversations.find((item) => conversationPath(item.id) === path);
    if (!selected) {
      if (window.location.pathname !== "/") window.history.replaceState(null, "", "/");
      resetWorkspace();
    } else if (selected.id !== state.activeConversationId || state.loadingConversation) {
      await loadConversation(selected.id);
      if (!state.signedIn || path !== currentChatPath()) return;
    }
  }
  showPage(true);
}

window.addEventListener("popstate", () => {
  if (els.sessionCheck.hidden) restorePage();
});

els.loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (els.signIn.disabled || !state.authConfig) return;
  els.signIn.disabled = true;
  els.loginStatus.textContent = "Signing in…";
  const { url, publishable_key: publishableKey } = state.authConfig;
  try {
    const response = await fetch(`${url}/auth/v1/token?grant_type=password`, {
      method: "POST",
      redirect: "error",
      headers: { "Content-Type": "application/json", apikey: publishableKey },
      body: JSON.stringify({
        email: els.loginEmail.value.trim(), password: els.loginPassword.value,
      }),
    });
    els.loginPassword.value = "";
    const session = await response.json().catch(() => ({}));
    if (!response.ok || typeof session.access_token !== "string") {
      throw new Error(response.status === 429
        ? "Too many sign-in attempts. Try again shortly."
        : "Sign-in failed. Check the email and password you received.");
    }
    setAccessToken(session.access_token);
    await openSession();
  } catch (error) {
    els.loginStatus.textContent = error.message;
  } finally {
    els.loginPassword.value = "";
    els.signIn.disabled = false;
  }
});
els.signOut.addEventListener("click", () => {
  const token = state.accessToken;
  const { url, publishable_key: publishableKey } = state.authConfig;
  requestSignIn("Signed out.", "/");
  fetch(`${url}/auth/v1/logout?scope=local`, {
    method: "POST",
    redirect: "error",
    headers: { Authorization: `Bearer ${token}`, apikey: publishableKey },
  }).catch(() => {});
});
els.baseUrl.addEventListener("input", () => {
  els.settingsStatus.textContent = "";
  updateSettingsHelp();
});
async function persistModelSettings(settings) {
  const token = state.accessToken;
  state.savingSettings = true;
  updateControls();
  els.settingsStatus.textContent = settings ? "Saving…" : "Clearing…";
  try {
    const result = await api("/api/model-settings", settings
      ? { method: "PUT", body: JSON.stringify(settings) }
      : { method: "DELETE" });
    if (token !== state.accessToken) return;
    state.credentialId = result.credential_id || "";
    if (settings) state.baseUrl = result.base_url;
    els.baseUrl.value = state.baseUrl;
    els.keyInput.value = "";
    disconnectVoice("Ready");
    updateSettingsHelp();
    els.settingsStatus.textContent = settings ? "Settings saved to your account." : "API key cleared.";
  } catch (error) {
    if (token === state.accessToken) els.settingsStatus.textContent = error.message;
  } finally {
    state.savingSettings = false;
    updateControls();
  }
}

els.keyForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (els.saveSettings.disabled) return;
  const baseUrl = normalizeBaseUrl(els.baseUrl.value);
  if (!state.modelEndpoints.has(baseUrl)) {
    els.settingsStatus.textContent = "Choose a base URL supported by this Rehearse server.";
    els.baseUrl.focus();
    return;
  }
  const key = els.keyInput.value.trim();
  if (!key && state.credentialId && baseUrl === state.baseUrl) {
    els.settingsStatus.textContent = "Your API key is already saved for this endpoint.";
    return;
  }
  if (!/^[!-~]{1,4096}$/.test(key)) {
    els.settingsStatus.textContent = "Enter an API key for this endpoint.";
    els.keyInput.focus();
    return;
  }
  persistModelSettings({ base_url: baseUrl, key });
});
els.clearKey.addEventListener("click", () => {
  if (!els.clearKey.disabled && state.credentialId) persistModelSettings(null);
});

// Finalize the transcript separately so evaluation failures can be retried.
const finishDialog = document.getElementById("finish-dialog");
const finishForm = document.getElementById("finish-form");
const lastAnswer = document.getElementById("last-answer");
const endInterview = document.getElementById("end-interview");
const reportPanel = document.getElementById("interview-report");
const retryFeedback = document.getElementById("retry-feedback");
let interview = null;
let waitingForSpeech = false;
let savingFinish = false;
let finishTimeout;
let reviewPoll;
let savedVoiceTurn = false;
let savedInterviewerText = "";

function selectInterview(conversation) {
  clearTimeout(reviewPoll);
  clearTimeout(finishTimeout);
  waitingForSpeech = false;
  savedVoiceTurn = false;
  if (finishDialog.open) finishDialog.close();
  lastAnswer.value = "";
  interview = conversation?.interview_type ? conversation : null;
  els.chatPage.classList.toggle("no-selection", !conversation);
  document.querySelector(".interview-grid").hidden = !conversation;
  const completed = Boolean(interview?.finished_at);
  els.chatPage.classList.toggle("report-open", completed);
  document.querySelector(".current-turn").hidden = completed;
  document.getElementById("saved-transcript").hidden = completed;
  document.getElementById("transcript-link").hidden = completed;
  document.getElementById("composer").hidden = completed;
  reportPanel.hidden = !completed;
  if (completed) latest.hidden = true;
  document.getElementById("transcript-title").textContent = completed ? "Transcript" : "Live transcript";
  if (completed) {
    els.input.value = "";
    window.scrollTo(0, 0);
    renderReport(interview.feedback, state.messages,
      interview.feedback || interview.reviewing ? "" : "Feedback is unavailable. Retry with your saved transcript.");
    if (interview.reviewing && !interview.feedback) pollReport(interview);
  } else {
    document.getElementById("report-body").replaceChildren();
  }
  updateControls();
}

function pollReport(target) {
  clearTimeout(reviewPoll);
  reviewPoll = setTimeout(async () => {
    if (target !== interview || target.feedback) return;
    try {
      const fresh = await api(`/api/conversations/${target.id}`);
      if (target !== interview || target.feedback) return;
      if (fresh.reviewing) return pollReport(target);
      target.reviewing = false;
      target.feedback = fresh.feedback;
      renderReport(target.feedback, state.messages,
        target.feedback ? "" : "The review stopped. Your answers are saved.");
    } catch (error) {
      if (target === interview) {
        target.reviewing = false;
        renderReport(null, state.messages, error.message);
      }
    }
  }, 3000);
}

async function reviewInterview(target) {
  if (target !== interview || target.feedback || target.reviewing) return;
  target.reviewing = true;
  renderReport(null, state.messages);
  try {
    const report = await api(`/api/conversations/${target.id}/feedback`, {
      method: "POST",
      headers: { "X-Rehearse-Credential": state.credentialId, "X-OpenAI-Base-URL": state.baseUrl },
    });
    if (target !== interview) return;
    target.feedback = report;
    renderReport(report, state.messages);
  } catch (error) {
    if (target !== interview) return;
    if (error.status === 409 && error.message.includes("in progress")) pollReport(target);
    else renderReport(null, state.messages, error.message);
  } finally {
    target.reviewing = false;
  }
}

function setFinishBusy(busy) {
  for (const element of finishForm.elements) element.disabled = busy;
}

function prepareLastAnswer(text, check = false) {
  clearTimeout(finishTimeout);
  waitingForSpeech = false;
  if (savedVoiceTurn && savedInterviewerText && state.liveAssistantMessage) {
    updateMessage(state.liveAssistantMessage, savedInterviewerText);
  }
  disconnectVoice("Ready");
  lastAnswer.value = text;
  const include = Boolean(text || check);
  lastAnswer.hidden = document.getElementById("last-label").hidden = !include;
  document.getElementById("discard-answer").hidden = !include;
  document.getElementById("confirm-end").textContent = include ? "Submit and finish" : "End interview";
  document.getElementById("finish-note").textContent = check
    ? "We couldn’t confirm the full recording. Correct your final answer or discard it."
    : include ? "Review this answer before saving it. You won’t get another question."
      : "This closes the transcript and requests feedback from your selected AI provider.";
  setFinishBusy(false);
  if (include) lastAnswer.focus();
  else document.getElementById("confirm-end").focus();
}

function finalDraft() {
  const words = state.liveUserMessage?.content;
  const spoken = words && words !== "…" && !state.liveAssistantMessage && !savedVoiceTurn
    ? words : "";
  return [els.input.value.trim(), spoken].filter(Boolean).join(" ");
}

endInterview.addEventListener("click", () => {
  if (!interview || interview.finished_at || endInterview.disabled || finishDialog.open) return;
  document.getElementById("finish-error").hidden = true;
  finishDialog.showModal();
  if (state.ws?.readyState !== WebSocket.OPEN || savedVoiceTurn || state.playingOpening) {
    prepareLastAnswer(finalDraft());
    return;
  }
  waitingForSpeech = true;
  setFinishBusy(true);
  lastAnswer.hidden = document.getElementById("last-label").hidden = true;
  document.getElementById("finish-note").textContent = "Finishing transcription…";
  for (const track of state.stream.getAudioTracks()) track.enabled = false;
  stopPlayback();
  state.ws.send(JSON.stringify({ type: "finish" }));
  finishTimeout = setTimeout(() => {
    if (waitingForSpeech) prepareLastAnswer(finalDraft(), true);
  }, 15000);
});

function keepInterview() {
  if (savingFinish || waitingForSpeech) return;
  if (!lastAnswer.hidden) {
    state.typing = true;
    els.input.value = lastAnswer.value;
  }
  finishDialog.close();
  updateControls();
  (state.typing ? els.input : els.voice).focus();
}
document.getElementById("keep-interview").addEventListener("click", keepInterview);
finishDialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  keepInterview();
});
finishForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (savingFinish || waitingForSpeech || !interview || interview.finished_at) return;
  const selected = interview;
  const discard = event.submitter?.value === "discard";
  const answer = lastAnswer.hidden || discard ? "" : lastAnswer.value.trim();
  const errorBox = document.getElementById("finish-error");
  if (answer.length > lastAnswer.maxLength) {
    errorBox.hidden = false;
    errorBox.textContent = "Shorten your final answer to 32,000 characters or fewer.";
    return;
  }
  if (!lastAnswer.hidden && !answer && !discard) {
    errorBox.hidden = false;
    errorBox.textContent = "Enter your answer or choose Discard draft and finish.";
    return;
  }
  savingFinish = true;
  setFinishBusy(true);
  errorBox.hidden = true;
  try {
    const saved = await api(`/api/conversations/${selected.id}/finish`, {
      method: "POST", body: JSON.stringify({ answer }),
    });
    if (interview !== selected) return;
    els.input.value = "";
    state.messages = saved.messages;
    resetLiveMessages();
    renderMessages();
    selectInterview(saved);
    setMaterials([]);
    document.getElementById("report-heading").focus();
    loadConversations().catch(() => {});
    if (!saved.feedback && !saved.reviewing) reviewInterview(saved);
  } catch (error) {
    if (selected === interview) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  } finally {
    savingFinish = false;
    setFinishBusy(false);
  }
});
retryFeedback.addEventListener("click", () => reviewInterview(interview));


const setup = document.getElementById("interview-dialog");
const setupForm = document.getElementById("interview-form");
const setupHeading = document.getElementById("interview-heading");
const interviewType = document.getElementById("interview-type");
const sessionFiles = document.getElementById("session-files");
const picker = document.getElementById("choose-materials");
const fileInput = document.getElementById("interview-files");
const attachments = document.getElementById("attachments");
const setupError = document.getElementById("interview-error");
let pendingFiles = [];
let startingInterview = false;

let statusTimer;
let materialsVersion = 0;
let editingMaterials = false;
const uploads = new Map();

function setMaterials(files) {
  clearTimeout(statusTimer);
  const version = ++materialsVersion;
  const conversationId = state.activeConversationId;
  state.materials = files;
  const ready = files.filter((item) => item.status === "ready").length;
  const failed = files.filter((item) => item.status === "failed").length;
  const pending = files.length - ready - failed;
  sessionFiles.hidden = Boolean(interview?.finished_at) || !files.length && !(conversationId && state.conversations.some(
    (item) => item.id === conversationId && item.interview_type
  ));
  const label = sessionFiles.querySelector("span");
  if (!files.length) label.textContent = "Add files";
  else if (pending) label.textContent = ready ? `${ready} of ${files.length} ready` : `Processing ${pending}…`;
  else label.textContent = ready ? `${ready} ready` : "Files";
  if (failed) {
    const prefix = ready || pending ? label.textContent + " · " : "";
    label.textContent = prefix + failed + " failed";
  }
  sessionFiles.title = pending ? "You can keep answering while files process." : "Interview materials";
  if (setup.open && editingMaterials && !startingInterview) {
    let changed = false;
    for (const file of pendingFiles) {
      const updated = file.id && files.find((item) => item.id === file.id);
      if (updated && updated.status !== file.status) {
        Object.assign(file, updated);
        changed = true;
      }
    }
    if (changed) renderFiles();
  }
  if (pending) {
    statusTimer = setTimeout(async () => {
      try {
        const rows = await api(`/api/conversations/${conversationId}/materials`);
        if (version === materialsVersion) setMaterials(rows);
      } catch (error) {
        if (version !== materialsVersion || error.status === 401) return;
        if (error.status === 404) return setMaterials([]);
        label.textContent = "Checking files…";
        statusTimer = setTimeout(() => {
          if (version === materialsVersion) setMaterials(files);
        }, 4000);
      }
    }, 2000);
  }
}

function beginUploads(conversationId, registered, files) {
  registered.forEach((item, index) => uploadFile(conversationId, item, files[index]));
}

async function uploadFile(conversationId, item, file) {
  const controller = new AbortController();
  uploads.set(item.id, controller);
  const timeout = setTimeout(() => controller.abort(), 120000);
  try {
    await api(`/api/conversations/${conversationId}/materials/${item.id}`, {
      method: "PUT", headers: { "Content-Type": "application/octet-stream" },
      body: file, signal: controller.signal,
    });
  } catch (error) {
    if (conversationId !== state.activeConversationId || error.status === 409) return;
    const updated = state.materials.map((row) => row.id === item.id && row.status === "uploading"
      ? { ...row, status: "failed", error: "Upload interrupted. Retry this file." } : row);
    setMaterials(updated);
  } finally {
    clearTimeout(timeout);
    uploads.delete(item.id);
  }
}

function fileDescription({ name, size }) {
  return { name, size };
}

async function saveMaterials() {
  const id = state.activeConversationId;
  const files = pendingFiles.filter((item) => !item.id);
  const removed = state.materials.filter((item) => !pendingFiles.some((file) => file.id === item.id));
  if (!files.length && !removed.length) {
    setup.close();
    return;
  }
  const result = await api(`/api/conversations/${id}/materials`, {
    method: "PATCH",
    body: JSON.stringify({ add: files.map(fileDescription), remove: removed.map((file) => file.id) }),
  });
  if (id !== state.activeConversationId) return;
  for (const file of removed) uploads.get(file.id)?.abort();
  setup.close();
  setMaterials(result.materials);
  beginUploads(id, result.added, files);
}

function retryMaterial(file, index) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = fileInput.accept;
  input.addEventListener("change", () => {
    const replacement = input.files[0];
    if (!replacement || !setup.open || pendingFiles[index] !== file) return;
    pendingFiles.splice(index, 1);
    const count = pendingFiles.length;
    addMaterials([replacement]);
    if (count === pendingFiles.length) {
      pendingFiles.splice(index, 0, file);
      renderFiles();
    } else {
      showSetupError("");
    }
  });
  input.click();
}

function showSetupError(message) {
  setupError.textContent = message;
  setupError.hidden = !message;
}

function renderFiles() {
  for (const link of attachments.querySelectorAll("a")) URL.revokeObjectURL(link.href);
  attachments.replaceChildren();
  for (const [index, file] of pendingFiles.entries()) {
    const row = document.createElement("li");
    const info = document.createElement("div");
    const name = document.createElement(file.id ? "span" : "a");
    if (!file.id) {
      name.href = URL.createObjectURL(file);
      name.download = file.name;
    }
    name.textContent = file.name;
    const detail = document.createElement("small");
    const size = file.size >= 1048576
      ? (file.size / 1048576).toFixed(1) + " MB" : Math.ceil(file.size / 1024) + " KB";
    const labels = { ready: "Ready", uploading: "Uploading…", processing: "Processing…" };
    detail.textContent = file.error || labels[file.status] || size;
    info.append(name, detail);
    row.append(info);
    if (file.status === "failed") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Retry";
      retry.className = "retry-file";
      retry.setAttribute("aria-label", "Retry " + file.name);
      retry.addEventListener("click", () => retryMaterial(file, index));
      row.append(retry);
    }
    const remove = document.getElementById("remove-file").content.firstElementChild.cloneNode(true);
    labelControl(remove, "Remove " + file.name);
    remove.addEventListener("click", () => {
      pendingFiles.splice(index, 1);
      showSetupError("");
      renderFiles();
      picker.focus();
    });
    row.append(remove);
    attachments.append(row);
  }
  picker.querySelector("strong").textContent = pendingFiles.length ? "Add more files" : "Add files";
}


function addMaterials(files) {
  const errors = [];
  for (const file of files) {
    if (pendingFiles.length >= 5) {
      errors.push("You can attach up to five files per interview.");
      break;
    } else if (file.name.length > 200 || /[\\/\x00-\x1F\x7F]/.test(file.name)) {
      errors.push("Use a simple filename of up to 200 characters.");
    } else if (!/\.(pdf|docx|md|markdown|txt)$/i.test(file.name)) {
      errors.push(`${file.name}: choose a PDF, DOCX, MD or TXT file.`);
    } else if (file.size > 10 * 1024 * 1024) {
      errors.push(`${file.name} exceeds 10 MB.`);
    } else if (!file.size) {
      errors.push(`${file.name} is empty.`);
    } else if (pendingFiles.some((item) => item.name === file.name &&
        item.size === file.size && (item.id || item.lastModified === file.lastModified))) {
      errors.push(`${file.name} is already attached.`);
    } else {
      pendingFiles.push(file);
    }
  }
  showSetupError(errors.join(" "));
  renderFiles();
}

function openInterviewSetup(editing = false) {
  setupForm.reset();
  attachments.scrollTop = 0;
  editingMaterials = editing;
  pendingFiles = editing ? state.materials.map((row) => ({ ...row })) : [];
  setupHeading.textContent = editing ? "Interview materials" : "New interview";
  document.getElementById("interview-options").hidden = editing;
  for (const button of setupForm.querySelectorAll("[type=submit]")) {
    button.hidden = editing !== (button.value === "done");
  }
  showSetupError("");
  renderFiles();
  setup.showModal();
  setupHeading.focus({ preventScroll: true });
}

picker.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  addMaterials(fileInput.files);
  fileInput.value = "";
});
picker.addEventListener("dragover", (event) => {
  event.preventDefault();
  picker.classList.add("dragging");
});
picker.addEventListener("dragleave", () => picker.classList.remove("dragging"));
setup.addEventListener("dragover", (event) => event.preventDefault());
setup.addEventListener("drop", (event) => {
  event.preventDefault();
  picker.classList.remove("dragging");
  if (!startingInterview && picker.contains(event.target)) addMaterials(event.dataTransfer.files);
});

els.newConversation.addEventListener("click", () => openInterviewSetup());
sessionFiles.addEventListener("click", () => openInterviewSetup(true));
document.getElementById("close-interview").addEventListener("click", () => setup.close());
setup.addEventListener("cancel", (event) => {
  if (startingInterview) event.preventDefault();
});
setup.addEventListener("click", (event) => {
  if (event.target !== setup || startingInterview) return;
  const bounds = setup.getBoundingClientRect();
  if (event.clientX < bounds.left || event.clientX > bounds.right ||
      event.clientY < bounds.top || event.clientY > bounds.bottom) setup.close();
});
setup.addEventListener("close", () => {
  pendingFiles = [];
  editingMaterials = false;
  renderFiles();
  picker.classList.remove("dragging");
  fileInput.value = "";
});

setupForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const mode = event.submitter?.value;
  if (startingInterview || !mode) return;
  const files = [...pendingFiles];
  const navigation = state.navigation;
  startingInterview = true;
  for (const control of setupForm.elements) control.disabled = true;
  setupForm.setAttribute("aria-busy", "true");
  showSetupError("");
  let openingPlayback = null;
  try {
    if (mode === "done") return await saveMaterials();
    if (mode === "voice" && state.credentialId && navigator.mediaDevices) {
      openingPlayback = unlockPlayback();
    }
    const conversation = await api("/api/conversations", {
      method: "POST",
      body: JSON.stringify({ interview_type: interviewType.value, materials: files.map(fileDescription) }),
    });
    if (!setup.open || navigation !== state.navigation) return;
    setup.close();
    if (overlay.matches) setHistoryOpen(false);
    state.typing = mode === "text";
    resetWorkspace(conversation);
    beginUploads(conversation.id, conversation.materials || [], files);
    const target = state.typing ? els.input : els.voice;
    (target.disabled ? els.sessionName : target).focus();
    if (!state.typing && !els.voice.disabled) connectVoice(openingPlayback);
  } catch (error) {
    showSetupError(error.message);
  } finally {
    if (openingPlayback && state.playbackCtx !== openingPlayback && openingPlayback.state !== "closed") {
      openingPlayback.close().catch(() => {});
    }
    startingInterview = false;
    setupForm.removeAttribute("aria-busy");
    for (const control of setupForm.elements) control.disabled = false;
  }
});

els.input.addEventListener("input", updateSendButton);
els.mode.addEventListener("click", switchMode);
els.pause.addEventListener("click", togglePause);
els.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!els.send.disabled) els.composer.requestSubmit();
  }
});
els.search.addEventListener("input", renderConversationList);
els.voice.addEventListener("click", () => {
  if (state.ws || state.connecting) disconnectVoice("Ready");
  else if (!els.voice.disabled) connectVoice();
});
els.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  const content = els.input.value.trim();
  if (state.typing && content && !interview?.finished_at) sendTextMessage(content);
});
els.cancelRename.addEventListener("click", () => els.renameDialog.close());
els.renameDialog.addEventListener("cancel", (event) => {
  if (els.saveRename.disabled) event.preventDefault();
});
els.renameForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const conversationId = els.renameForm.dataset.id;
  if (!conversationId || els.saveRename.disabled) return;
  const title = els.renameInput.value.trim();
  if (!title) {
    els.renameStatus.textContent = "Enter a conversation title.";
    els.renameInput.focus();
    return;
  }
  els.renameInput.disabled = els.saveRename.disabled = els.cancelRename.disabled = true;
  try {
    const updated = await api(`/api/conversations/${conversationId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    });
    const conversation = state.conversations.find((item) => item.id === conversationId);
    if (conversation) conversation.title = updated.title;
    if (els.renameDialog.open) els.renameDialog.close();
    renderConversationList();
    await loadConversations().catch(() => {});
  } catch (error) {
    els.renameStatus.textContent = error.message;
  } finally {
    els.renameInput.disabled = els.saveRename.disabled = els.cancelRename.disabled = false;
  }
});

async function openSession() {
  const { base_url: baseUrl, endpoints, credential_id: credentialId } = await api("/api/session");
  state.credentialId = credentialId || "";
  els.modelEndpoints.replaceChildren();
  if (!baseUrl || !endpoints) throw new Error("Restart Rehearse to load the new model settings.");
  state.baseUrl = baseUrl;
  state.modelEndpoints = new Map(Object.entries(endpoints));
  for (const [url, model] of state.modelEndpoints) {
    const option = document.createElement("option");
    option.value = url;
    option.label = model;
    els.modelEndpoints.append(option);
  }
  await loadConversations();
  state.signedIn = state.ready = true;
  els.loginStatus.textContent = "";
  if (["/login", "/login/"].includes(window.location.pathname)) {
    const destination = window.history.state?.returnPath || "/";
    window.history.replaceState(null, "", currentChatPath(destination));
  }
  await restorePage();
  if (!state.signedIn) return;
  els.baseUrl.value = state.baseUrl;
  updateSettingsHelp();
  updateControls();
}

async function initialize() {
  state.accessToken = savedAccessToken();
  state.authConfig = await api("/api/auth-config");
  if (state.accessToken) await openSession();
  else requestSignIn();
}

const retrySession = els.sessionCheck.querySelector("button");
retrySession.addEventListener("click", () => window.location.reload());

initialize().catch((error) => {
  const { hostname, port, protocol, origin } = window.location;
  const localHost = ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
  // The previous local setup served the page from a static server on port 8080.
  if (error.status === 404 && localHost && port === "8080" && protocol === "http:") {
    const appUrl = new URL(origin);
    appUrl.port = "8000";
    window.location.replace(appUrl.href);
    return;
  }
  if (state.accessToken) {
    els.sessionCheck.querySelector("span").textContent = "Couldn’t open Rehearse. Check your connection.";
    retrySession.hidden = false;
    return;
  }
  showPage();
  els.loginStatus.textContent = error.status === 404
    ? "Restart Rehearse to load Supabase sign-in."
    : error.message;
  els.signIn.disabled = !state.authConfig;
});
