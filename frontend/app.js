const API_BASE = "http://localhost:8000";
const USER_ID = "local";

const state = {
  conversations: [],
  activeConversationId: null,
  messages: [],
  ws: null,
  micCtx: null,
  stream: null,
  playbackCtx: null,
  audioQueue: [],
  queueRunning: false,
  allChunksSent: false,
  pendingText: null,
  currentSource: null,
  currentUserText: "",
  liveUserMessage: null,
  liveAssistantMessage: null,
  assistantChunkText: "",
  assistantHasTtsChunks: false,
};

const els = {
  list: document.getElementById("conversation-list"),
  search: document.getElementById("history-search"),
  newConversation: document.getElementById("new-conversation"),
  archive: document.getElementById("archive-conversation"),
  title: document.getElementById("conversation-title"),
  connection: document.getElementById("connection-state"),
  messages: document.getElementById("messages"),
  composer: document.getElementById("composer"),
  input: document.getElementById("message-input"),
  voice: document.getElementById("voice-toggle"),
};

function setConnection(text) {
  els.connection.textContent = text;
}

async function api(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

function messageNode(message) {
  const item = document.createElement("article");
  item.className = `message ${message.role}`;
  const role = document.createElement("span");
  role.className = "role";
  role.textContent = message.role === "user" ? "You" : "Assistant";
  const content = document.createElement("div");
  content.textContent = message.content;
  item.append(role, content);
  return item;
}

function updateMessage(message, content) {
  message.content = content;
  renderMessages();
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

function renderMessages() {
  els.messages.replaceChildren();
  if (!state.messages.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Start a new interview conversation by typing below or connecting the microphone.";
    els.messages.append(empty);
    return;
  }
  state.messages
    .filter((message) => message.role === "user" || message.role === "assistant")
    .forEach((message) => els.messages.append(messageNode(message)));
  els.messages.scrollTop = els.messages.scrollHeight;
}

function renderConversationList() {
  const query = els.search.value.trim().toLowerCase();
  const visible = state.conversations.filter((conversation) => {
    const haystack = `${conversation.title} ${conversation.preview || ""}`.toLowerCase();
    return haystack.includes(query);
  });

  els.list.replaceChildren();
  visible.forEach((conversation) => {
    const item = document.createElement("button");
    item.className = "conversation-item";
    if (conversation.id === state.activeConversationId) item.classList.add("active");
    item.type = "button";
    item.dataset.id = conversation.id;

    const title = document.createElement("strong");
    title.textContent = conversation.title;
    const preview = document.createElement("span");
    preview.textContent = conversation.preview || "No messages yet";
    item.append(title, preview);
    els.list.append(item);
  });
}

async function loadConversations() {
  state.conversations = await api(`/api/conversations?user_id=${USER_ID}`);
  renderConversationList();
}

async function loadConversation(conversationId) {
  disconnectVoice();
  const conversation = await api(`/api/conversations/${conversationId}?user_id=${USER_ID}`);
  state.activeConversationId = conversation.id;
  state.messages = conversation.messages || [];
  resetLiveMessages();
  els.title.value = conversation.title;
  renderConversationList();
  renderMessages();
}

function startDraftConversation() {
  disconnectVoice();
  state.activeConversationId = null;
  state.messages = [];
  resetLiveMessages();
  els.title.value = "New conversation";
  els.input.value = "";
  setConnection("Ready");
  renderConversationList();
  renderMessages();
}

async function createConversation() {
  const conversation = await api("/api/conversations", {
    method: "POST",
    body: JSON.stringify({ user_id: USER_ID, title: "New conversation" }),
  });
  state.activeConversationId = conversation.id;
  state.messages = [];
  resetLiveMessages();
  els.title.value = conversation.title;
  renderConversationList();
  renderMessages();
}

async function ensureConversation() {
  if (!state.activeConversationId) await createConversation();
}

async function sendTextMessage(content) {
  await ensureConversation();
  const userMessage = { role: "user", content };
  state.messages.push(userMessage);
  renderMessages();
  els.input.value = "";
  setConnection("Thinking");

  const result = await api(`/api/conversations/${state.activeConversationId}/messages`, {
    method: "POST",
    body: JSON.stringify({ content, user_id: USER_ID }),
  });
  state.messages = state.messages.filter((message) => message !== userMessage);
  state.messages.push(...result.messages);
  if (result.conversation?.title) els.title.value = result.conversation.title;
  setConnection("Ready");
  await loadConversations();
  renderMessages();
}

async function setupMic() {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const ctx = new AudioContext({ sampleRate: 16000 });
  await ctx.audioWorklet.addModule("audio-worklet.js");
  return { stream, ctx };
}

function startMicStream() {
  const source = state.micCtx.createMediaStreamSource(state.stream);
  const node = new AudioWorkletNode(state.micCtx, "pcm-processor");
  node.port.onmessage = (event) => {
    if (state.ws?.readyState === WebSocket.OPEN) state.ws.send(event.data);
  };
  source.connect(node);
}

function stopPlayback() {
  try { state.currentSource?.stop(); } catch {}
  try { state.playbackCtx?.close(); } catch {}
  state.currentSource = null;
  state.playbackCtx = null;
  state.audioQueue = [];
  state.queueRunning = false;
  state.allChunksSent = false;
  state.pendingText = null;
}

async function scheduleAudio(arrayBuffer, text) {
  if (!state.playbackCtx || state.playbackCtx.state === "closed") {
    state.playbackCtx = new AudioContext();
  }
  const decoded = await state.playbackCtx.decodeAudioData(arrayBuffer.slice(0));
  return new Promise((resolve) => {
    const source = state.playbackCtx.createBufferSource();
    source.buffer = decoded;
    source.connect(state.playbackCtx.destination);
    source.onended = () => {
      state.currentSource = null;
      resolve();
    };
    state.currentSource = source;
    appendPlayedAssistantChunk(text);
    source.start();
  });
}

async function drainAudioQueue() {
  if (state.queueRunning) return;
  state.queueRunning = true;
  els.voice.classList.add("speaking");

  while (state.audioQueue.length) {
    const item = state.audioQueue.shift();
    try {
      await scheduleAudio(item.buffer, item.text);
    } catch (error) {
      setConnection(`Playback error: ${error.message}`);
    }
  }

  state.queueRunning = false;
  els.voice.classList.remove("speaking");
  if (state.allChunksSent) {
    try { state.playbackCtx?.close(); } catch {}
    state.playbackCtx = null;
    state.allChunksSent = false;
    setConnection("Ready");
    if (state.ws?.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: "tts_playback_done" }));
    }
  }
}

async function connectVoice() {
  await ensureConversation();
  if (!navigator.mediaDevices) {
    setConnection("Microphone is unavailable in this browser context");
    return;
  }

  const mic = await setupMic();
  state.stream = mic.stream;
  state.micCtx = mic.ctx;
  state.ws = new WebSocket(`ws://localhost:8000/ws/conversations/${state.activeConversationId}/voice`);
  state.ws.binaryType = "arraybuffer";

  state.ws.onopen = () => {
    els.voice.classList.add("connected");
    setConnection("Connected");
    startMicStream();
  };

  state.ws.onmessage = async (event) => {
    if (event.data instanceof ArrayBuffer) {
      state.audioQueue.push({ buffer: event.data, text: state.pendingText });
      state.pendingText = null;
      drainAudioQueue();
      return;
    }

    const msg = JSON.parse(event.data);
    if (msg.type === "config") setConnection("Connected");
    if (msg.type === "vad" && msg.event === "speech_started") {
      els.voice.classList.add("speaking");
      resetLiveMessages();
      state.liveUserMessage = startLiveMessage("user", "...");
      setConnection("Listening");
    }
    if (msg.type === "vad" && msg.event === "speech_ended") {
      els.voice.classList.remove("speaking");
      setConnection("Finalizing");
    }
    if (msg.type === "interim") {
      if (!state.liveUserMessage) state.liveUserMessage = startLiveMessage("user");
      updateMessage(state.liveUserMessage, msg.text || "...");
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
      await loadConversations();
    }
    if (msg.type === "tts_stream_end") {
      state.allChunksSent = true;
      if (!state.queueRunning && !state.audioQueue.length) {
        state.ws.send(JSON.stringify({ type: "tts_playback_done" }));
        setConnection("Ready");
      }
    }
    if (msg.type === "error") setConnection(msg.message);
  };

  state.ws.onclose = () => {
    els.voice.classList.remove("connected", "speaking");
    setConnection("Disconnected");
  };
}

function disconnectVoice() {
  state.ws?.close();
  state.stream?.getTracks().forEach((track) => track.stop());
  state.micCtx?.close();
  state.ws = null;
  state.stream = null;
  state.micCtx = null;
  stopPlayback();
  els.voice.classList.remove("connected", "speaking");
  setConnection("Disconnected");
}

els.newConversation.addEventListener("click", startDraftConversation);
els.search.addEventListener("input", renderConversationList);
els.list.addEventListener("click", (event) => {
  const item = event.target.closest(".conversation-item");
  if (item) loadConversation(item.dataset.id);
});
els.voice.addEventListener("click", () => {
  if (state.ws?.readyState === WebSocket.OPEN) disconnectVoice();
  else connectVoice().catch((error) => setConnection(error.message));
});
els.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  const content = els.input.value.trim();
  if (content) sendTextMessage(content).catch((error) => setConnection(error.message));
});
els.title.addEventListener("change", async () => {
  if (!state.activeConversationId) return;
  await api(`/api/conversations/${state.activeConversationId}?user_id=${USER_ID}`, {
    method: "PATCH",
    body: JSON.stringify({ title: els.title.value.trim() || "New conversation" }),
  });
  await loadConversations();
});
els.archive.addEventListener("click", async () => {
  if (!state.activeConversationId) return;
  disconnectVoice();
  await api(`/api/conversations/${state.activeConversationId}?user_id=${USER_ID}`, {
    method: "PATCH",
    body: JSON.stringify({ archived: true }),
  });
  state.activeConversationId = null;
  state.messages = [];
  resetLiveMessages();
  els.title.value = "New conversation";
  await loadConversations();
  renderMessages();
});

loadConversations()
  .then(() => {
    if (state.conversations[0]) return loadConversation(state.conversations[0].id);
    startDraftConversation();
  })
  .catch((error) => setConnection(error.message));
