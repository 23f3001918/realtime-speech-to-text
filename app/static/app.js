const recordButton = document.querySelector("#record-button");
const stopButton = document.querySelector("#stop-button");
const transcript = document.querySelector("#transcript");
const recordingStatus = document.querySelector("#recording-status");
const connectionStatus = document.querySelector("#connection-status");
const historyList = document.querySelector("#history-list");
const historySearch = document.querySelector("#history-search");
const microphoneLevel = document.querySelector("#microphone-level");
const microphoneHint = document.querySelector("#microphone-hint");

let socket;
let mediaStream;
let audioContext;
let audioWorkletNode;
let source;
let audioBatchFrames = [];
let audioBatchSampleCount = 0;
let finalReceived = false;
let audioDetected = false;
let isStopping = false;
let activePlaybackButton = null;
let playbackRequestId = 0;
let historySearchTimeout;
const speechPlaybackSupported =
  "speechSynthesis" in window &&
  typeof window.SpeechSynthesisUtterance === "function";

function loadSpeechVoices() {
  const synthesis = window.speechSynthesis;
  const currentVoices = synthesis.getVoices();
  if (currentVoices.length > 0) return Promise.resolve(currentVoices);

  return new Promise((resolve) => {
    let timeoutId;
    const finish = () => {
      synthesis.removeEventListener("voiceschanged", onVoicesChanged);
      window.clearTimeout(timeoutId);
      resolve(synthesis.getVoices());
    };
    const onVoicesChanged = () => {
      if (synthesis.getVoices().length > 0) finish();
    };

    synthesis.addEventListener("voiceschanged", onVoicesChanged);
    timeoutId = window.setTimeout(finish, 1000);
    if (synthesis.getVoices().length > 0) finish();
  });
}

function resetPlaybackButton(button) {
  button.textContent = "🔊 Play";
  button.classList.remove("is-speaking");
  button.setAttribute("aria-label", "Play transcription aloud");
  button.setAttribute("aria-pressed", "false");
}

function cancelTranscriptSpeech() {
  playbackRequestId += 1;
  window.speechSynthesis.cancel();
  if (activePlaybackButton) resetPlaybackButton(activePlaybackButton);
  activePlaybackButton = null;
}

async function toggleTranscriptSpeech(button, text, message) {
  if (!speechPlaybackSupported) return;
  if (activePlaybackButton === button) {
    cancelTranscriptSpeech();
    return;
  }

  playbackRequestId += 1;
  const requestId = playbackRequestId;
  window.speechSynthesis.cancel();
  if (activePlaybackButton) resetPlaybackButton(activePlaybackButton);
  activePlaybackButton = button;
  button.textContent = "⏹ Stop";
  button.classList.add("is-speaking");
  button.setAttribute("aria-label", "Stop transcription playback");
  button.setAttribute("aria-pressed", "true");
  message.textContent = "";

  try {
    const voices = await loadSpeechVoices();
    if (requestId !== playbackRequestId) return;

    const utterance = new window.SpeechSynthesisUtterance(text);
    const preferredLanguage = /[\u0900-\u097F]/.test(text) ? "hi" : "en-in";
    const preferredVoice = voices.find((voice) =>
      voice.lang.toLowerCase().startsWith(preferredLanguage),
    );
    if (preferredVoice) utterance.voice = preferredVoice;

    const finishPlayback = () => {
      if (requestId !== playbackRequestId) return;
      resetPlaybackButton(button);
      activePlaybackButton = null;
    };
    utterance.onend = finishPlayback;
    utterance.onerror = (event) => {
      if (requestId !== playbackRequestId) return;
      finishPlayback();
      if (event.error !== "canceled") {
        message.textContent = "Could not play this transcription.";
      }
    };
    window.speechSynthesis.speak(utterance);
  } catch (error) {
    if (requestId === playbackRequestId) {
      resetPlaybackButton(button);
      activePlaybackButton = null;
      message.textContent = error.message || "Could not play this transcription.";
    }
  }
}

function downsample(input, sourceRate, targetRate) {
  if (sourceRate === targetRate) return input;
  const ratio = sourceRate / targetRate;
  const output = new Float32Array(Math.floor(input.length / ratio));
  for (let index = 0; index < output.length; index += 1) {
    const position = index * ratio;
    const left = Math.floor(position);
    const right = Math.min(left + 1, input.length - 1);
    const fraction = position - left;
    output[index] = input[left] + (input[right] - input[left]) * fraction;
  }
  return output;
}

function flushAudioBatch(recordingSocket, force = false) {
  if (!audioContext || audioBatchSampleCount === 0) return;
  const targetSampleCount = Math.round(audioContext.sampleRate * 0.15);
  if (!force && audioBatchSampleCount < targetSampleCount) return;

  const input = new Float32Array(audioBatchSampleCount);
  let offset = 0;
  for (const frame of audioBatchFrames) {
    input.set(frame, offset);
    offset += frame.length;
  }
  audioBatchFrames = [];
  audioBatchSampleCount = 0;

  let sumSquares = 0;
  for (const sample of input) sumSquares += sample * sample;
  const rms = Math.sqrt(sumSquares / input.length);
  microphoneLevel.value = Math.min(rms * 12, 1);
  if (!audioDetected && rms >= 0.002) {
    audioDetected = true;
    microphoneHint.textContent = "Audio input detected.";
    recordingStatus.textContent = "Audio received. Keep speaking, then press Stop to finish.";
  }

  if (recordingSocket.readyState !== WebSocket.OPEN) return;
  const samples = downsample(input, audioContext.sampleRate, 16000);
  if (samples.length > 0) recordingSocket.send(samples.buffer);
}

function releaseAudio() {
  if (audioWorkletNode) {
    audioWorkletNode.disconnect();
    audioWorkletNode.port.onmessage = null;
    audioWorkletNode.port.close();
  }
  if (source) source.disconnect();
  if (mediaStream) mediaStream.getTracks().forEach((track) => track.stop());
  if (audioContext && audioContext.state !== "closed") audioContext.close();
  audioWorkletNode = null;
  source = null;
  mediaStream = null;
  audioContext = null;
  audioBatchFrames = [];
  audioBatchSampleCount = 0;
}

async function loadHistory() {
  historyList.replaceChildren();
  const params = new URLSearchParams({ limit: "50" });
  const query = historySearch.value.trim();
  if (query) params.set("q", query);
  const response = await fetch(`/api/transcriptions?${params.toString()}`);
  if (!response.ok) throw new Error("Could not load transcription history");
  const records = await response.json();
  if (records.length === 0) {
    historyList.textContent = "No saved transcriptions yet.";
    return;
  }
  records.forEach((record) => historyList.append(createHistoryCard(record)));
}

function createHistoryCard(record) {
  const card = document.createElement("article");
  card.className = "history-card";

  const meta = document.createElement("p");
  meta.className = "history-meta";
  meta.textContent = `${new Date(record.created_at).toLocaleString()}${record.language ? ` · ${record.language}` : ""}`;

  const title = document.createElement("input");
  title.className = "edit-title";
  title.value = record.title;
  title.maxLength = 160;
  title.setAttribute("aria-label", "Transcription title");

  const body = document.createElement("textarea");
  body.className = "edit-text";
  body.value = record.text;
  body.rows = Math.max(3, Math.min(8, record.text.split("\n").length + 1));
  body.setAttribute("aria-label", "Transcription text");

  const actions = document.createElement("div");
  actions.className = "card-actions";
  const saveButton = document.createElement("button");
  saveButton.className = "secondary-button";
  saveButton.textContent = "Save changes";
  const deleteButton = document.createElement("button");
  deleteButton.className = "delete-button";
  deleteButton.textContent = "Delete";
  const playButton = document.createElement("button");
  playButton.className = "play-button";
  playButton.textContent = "🔊 Play";
  playButton.setAttribute("aria-label", "Play transcription aloud");
  playButton.setAttribute("aria-pressed", "false");
  playButton.hidden = !speechPlaybackSupported;
  const message = document.createElement("span");
  message.className = "card-message";

  playButton.addEventListener("click", () => {
    const text = body.value.trim();
    if (!text) {
      message.textContent = "There is no transcription to play.";
      return;
    }
    void toggleTranscriptSpeech(playButton, text, message);
  });

  saveButton.addEventListener("click", async () => {
    message.textContent = "";
    const update = {};
    if (title.value !== record.title) update.title = title.value;
    if (body.value !== record.text) update.text = body.value;
    if (Object.keys(update).length === 0) {
      message.textContent = "No changes to save.";
      return;
    }
    try {
      const response = await fetch(`/api/transcriptions/${record.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(update),
      });
      if (!response.ok) throw new Error("Could not save changes");
      message.textContent = "Saved.";
      await loadHistory();
    } catch (error) {
      message.textContent = error.message;
    }
  });

  deleteButton.addEventListener("click", async () => {
    if (!window.confirm("Delete this transcription?")) return;
    try {
      const response = await fetch(`/api/transcriptions/${record.id}`, { method: "DELETE" });
      if (!response.ok) throw new Error("Could not delete transcription");
      await loadHistory();
    } catch (error) {
      message.textContent = error.message;
    }
  });

  actions.append(saveButton, deleteButton, playButton, message);
  card.append(meta, title, body, actions);
  return card;
}

async function checkDatabase() {
  try {
    const response = await fetch("/api/health");
    if (!response.ok) throw new Error("Database unavailable");
    connectionStatus.textContent = "Database connected";
    connectionStatus.classList.add("connected");
  } catch {
    connectionStatus.textContent = "Database unavailable";
    connectionStatus.classList.add("disconnected");
  }
}

recordButton.addEventListener("click", async () => {
  recordButton.disabled = true;
  recordingStatus.textContent = "Requesting microphone access…";
  transcript.textContent = "Listening for speech…";
  finalReceived = false;
  audioDetected = false;
  isStopping = false;
  microphoneLevel.value = 0;
  microphoneHint.textContent = "If the bar stays near zero while you speak, check the selected microphone.";
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const recordingSocket = new WebSocket(`${protocol}//${window.location.host}/ws/transcribe`);
    socket = recordingSocket;
    recordingSocket.binaryType = "arraybuffer";

    recordingSocket.addEventListener("open", async () => {
      try {
        recordingSocket.send(JSON.stringify({ type: "start" }));
        audioContext = new AudioContext();
        await audioContext.resume();
        await audioContext.audioWorklet.addModule("/static/audio-processor.js");
        source = audioContext.createMediaStreamSource(mediaStream);
        audioWorkletNode = new AudioWorkletNode(
          audioContext,
          "mono-audio-processor",
          { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] },
        );
        audioBatchFrames = [];
        audioBatchSampleCount = 0;
        audioWorkletNode.port.onmessage = (event) => {
          if (event.data?.type === "stopped") {
            flushAudioBatch(recordingSocket, true);
            if (recordingSocket.readyState === WebSocket.OPEN) {
              recordingSocket.send(JSON.stringify({ type: "stop" }));
            }
            releaseAudio();
            return;
          }
          if (!(event.data instanceof Float32Array)) return;
          audioBatchFrames.push(event.data);
          audioBatchSampleCount += event.data.length;
          flushAudioBatch(recordingSocket);
        };
        source.connect(audioWorkletNode);
        audioWorkletNode.connect(audioContext.destination);
        recordingStatus.textContent = "Listening… speak for a few seconds, then press Stop to finish.";
        stopButton.disabled = false;
      } catch (error) {
        recordingStatus.textContent = `Audio processing setup failed: ${error.message}`;
        releaseAudio();
        recordButton.disabled = false;
        stopButton.disabled = true;
        recordingSocket.close();
      }
    }, { once: true });

    recordingSocket.addEventListener("message", async (event) => {
      const result = JSON.parse(event.data);
      if (result.type === "ready") return;
      if (result.type === "partial") {
        if (result.text) transcript.textContent = result.text;
        if (!isStopping) {
          recordingStatus.textContent = result.language
            ? `Listening · detected language: ${result.language}`
            : "Listening…";
        }
      }
      if (result.type === "error") {
        recordingStatus.textContent = result.message;
        releaseAudio();
        recordButton.disabled = false;
        stopButton.disabled = true;
      }
      if (result.type === "final") {
        finalReceived = true;
        transcript.textContent = result.text || "No speech was recognized. Check the microphone level and try again.";
        recordingStatus.textContent = result.id
          ? "Transcription saved."
          : "Finished; no speech was recognized to save.";
        releaseAudio();
        recordButton.disabled = false;
        stopButton.disabled = true;
        try {
          await loadHistory();
        } catch (error) {
          historyList.textContent = error.message;
        }
        recordingSocket.close();
      }
    });

    recordingSocket.addEventListener("close", () => {
      releaseAudio();
      recordButton.disabled = false;
      stopButton.disabled = true;
      if (!finalReceived && recordingStatus.textContent === "Listening…") {
        recordingStatus.textContent = "Connection closed before transcription finished.";
      }
    });
    recordingSocket.addEventListener("error", () => {
      recordingStatus.textContent = "Could not connect to the transcription server.";
      releaseAudio();
      recordButton.disabled = false;
      stopButton.disabled = true;
    });
  } catch (error) {
    releaseAudio();
    recordingStatus.textContent = error.message || "Microphone access failed.";
    recordButton.disabled = false;
  }
});

stopButton.addEventListener("click", () => {
  if (socket && socket.readyState === WebSocket.OPEN) {
    isStopping = true;
    recordingStatus.textContent = "Finishing transcription…";
    stopButton.disabled = true;
    if (audioWorkletNode) {
      audioWorkletNode.port.postMessage({ type: "stop" });
    } else {
      flushAudioBatch(socket, true);
      socket.send(JSON.stringify({ type: "stop" }));
      releaseAudio();
    }
  }
});

document.querySelector("#refresh-button").addEventListener("click", async () => {
  window.clearTimeout(historySearchTimeout);
  try {
    await loadHistory();
  } catch (error) {
    historyList.textContent = error.message;
  }
});

historySearch.addEventListener("input", () => {
  window.clearTimeout(historySearchTimeout);
  historySearchTimeout = window.setTimeout(() => {
    loadHistory().catch((error) => {
      historyList.textContent = error.message;
    });
  }, 250);
});

checkDatabase();
loadHistory().catch((error) => {
  historyList.textContent = error.message;
});
