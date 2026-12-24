"use strict";

const $ = (id) => document.getElementById(id);
const state = { file: null, fileKind: null, sourceUrl: null, mode: "two", jobs: [], selected: null, info: null, uploading: false, polling: false, renderedTracks: null, decodedPreviewJob: null };
const activeStates = new Set(["uploading", "queued", "running"]);
const statusLabels = { uploading: "上传中", queued: "等待启动", running: "处理中", completed: "已完成", failed: "失败" };
const modes = { two: "人声 / 伴奏 · 2 轨", six: "多乐器分离 · 6 轨", decrypt: "仅解密 FLAC · 无损" };
const stemNames = { vocals: "人声", instrumental: "伴奏", drums: "鼓", bass: "贝斯", guitar: "吉他", piano: "钢琴", other: "其他" };
const stemIcons = { vocals: "V", instrumental: "I", drums: "D", bass: "B", guitar: "G", piano: "P", other: "O" };
const extensions = /\.(wav|ogg|mp3|flac|mflac|m4a|opus|aac|aiff?)$/i;
let mixer = null;
let scrubbing = false;
let logJobId = null;
let latestLogText = "";
let followLog = true;

// All tracks have the same origin in the separated recording. One Web Audio
// clock schedules the buffers at identical sample offsets. Muting/unmuting a
// track never seeks or restarts it, so stems cannot drift relative to each other.
class SampleMixer {
  constructor(files, notify) {
    this.tracks = files.map((file) => ({
      id: file.stem, url: file.url, selected: true, volume: 1,
      buffer: null, gain: null, source: null,
    }));
    this.notify = notify;
    this.context = null;
    this.master = null;
    this.masterVolume = 0.55;
    this.sampleRate = 0;
    this.totalFrames = 0;
    this.offsetFrame = 0;
    this.anchorFrame = 0;
    this.playing = false;
    this.loaded = 0;
    this.starting = null;
    this.error = "";
    this.disposed = false;
    this.abort = new AbortController();
  }

  get ready() {
    return this.totalFrames > 0 && this.loaded === this.tracks.length;
  }

  get positionFrame() {
    if (!this.playing) return this.offsetFrame;
    const clockFrame = Math.round(this.context.currentTime * this.sampleRate);
    return Math.min(this.totalFrames, this.offsetFrame + Math.max(0, clockFrame - this.anchorFrame));
  }

  async ensureContext() {
    if (!this.context) {
      const Audio = window.AudioContext || window.webkitAudioContext;
      if (!Audio) throw new Error("当前界面不支持 Web Audio，请更新 WebView2 运行组件。");
      try {
        this.context = new Audio({ sampleRate: 44100 });
      } catch {
        this.context = new Audio();
      }
      this.sampleRate = this.context.sampleRate;
      this.master = this.context.createGain();
      this.master.gain.value = this.masterVolume;
      this.master.connect(this.context.destination);
      for (const track of this.tracks) {
        track.gain = this.context.createGain();
        track.gain.gain.value = track.selected ? track.volume : 0;
        track.gain.connect(this.master);
      }
    }
    if (this.context.state === "suspended") await this.context.resume();
  }

  async loadBuffers() {
    if (this.ready) return;
    this.loaded = 0;
    this.totalFrames = 0;
    // Decode sequentially, avoiding six simultaneous copies of long WAV files.
    for (const track of this.tracks) {
      if (this.disposed) return;
      const response = await fetch(track.url, { signal: this.abort.signal });
      if (!response.ok) throw new Error("音轨读取失败：" + track.id);
      const buffer = await this.context.decodeAudioData(await response.arrayBuffer());
      if (this.disposed) return;
      if (buffer.sampleRate !== this.sampleRate || !buffer.length ||
          (this.totalFrames && buffer.length !== this.totalFrames)) {
        throw new Error("音轨采样长度不一致，不能保证精确同步。请检查分轨结果。");
      }
      track.buffer = buffer;
      this.totalFrames = buffer.length;
      this.loaded += 1;
      this.notify();
    }
  }

  async play() {
    if (this.disposed || this.playing) return;
    if (this.starting) return this.starting;
    this.error = "";
    this.starting = (async () => {
      try {
        await this.ensureContext();
        if (this.disposed) return;
        await this.loadBuffers();
        if (this.disposed || !this.tracks.some((track) => track.selected)) return;
        this.startAt(this.offsetFrame >= this.totalFrames ? 0 : this.offsetFrame);
      } catch (error) {
        if (!this.disposed) {
          this.playing = false;
          this.stopSources();
          this.error = error.message || "音轨加载失败。";
          this.loaded = 0;
          this.totalFrames = 0;
          for (const track of this.tracks) track.buffer = null;
        }
      }
    })().finally(() => {
      this.starting = null;
      if (!this.disposed) this.notify();
    });
    this.notify();
    return this.starting;
  }

  startAt(frame) {
    if (!this.ready || this.disposed) return;
    this.stopSources();
    this.offsetFrame = Math.max(0, Math.min(this.totalFrames - 1, Math.round(frame)));
    for (const track of this.tracks) {
      const source = this.context.createBufferSource();
      source.buffer = track.buffer;
      source.playbackRate.value = 1;
      source.connect(track.gain);
      track.source = source;
      source.onended = () => {
        source.disconnect();
        if (track.source !== source) return;
        track.source = null;
        if (this.playing && this.tracks.every((item) => !item.source)) {
          this.playing = false;
          this.offsetFrame = this.totalFrames;
          this.notify();
        }
      };
    }
    // Build all source nodes before choosing the render instant, then schedule
    // the exact same output frame and song offset on every source.
    this.anchorFrame = Math.ceil(this.context.currentTime * this.sampleRate + this.sampleRate * 0.04);
    const when = this.anchorFrame / this.sampleRate;
    const offset = this.offsetFrame / this.sampleRate;
    this.playing = true;
    for (const track of this.tracks) {
      track.gain.gain.setValueAtTime(track.selected ? track.volume : 0, when);
      // Even unchecked tracks run on this exact clock, with their gain at zero.
      track.source.start(when, offset);
    }
    this.notify();
  }

  stopSources() {
    for (const track of this.tracks) {
      const source = track.source;
      track.source = null;
      if (source) {
        try { source.stop(); } catch { /* source may already have ended */ }
        source.disconnect();
      }
    }
  }

  pause() {
    if (!this.playing) return;
    this.offsetFrame = this.positionFrame;
    this.playing = false;
    this.stopSources();
    this.notify();
  }

  seek(frame) {
    if (!this.ready) return;
    const target = Math.max(0, Math.min(this.totalFrames, Math.round(frame)));
    if (this.playing && target < this.totalFrames) {
      this.startAt(target);
    } else {
      this.pause();
      this.offsetFrame = target;
      this.notify();
    }
  }

  setGain(param, value) {
    if (!this.context) return;
    const now = this.context.currentTime;
    if (typeof param.cancelAndHoldAtTime === "function") {
      param.cancelAndHoldAtTime(now);
    } else {
      param.cancelScheduledValues(now);
      param.setValueAtTime(param.value, now);
    }
    // Short gain ramp prevents clicks on percussion transients.
    param.linearRampToValueAtTime(value, now + 0.006);
  }

  updateTrack(track) {
    if (track.gain) this.setGain(track.gain.gain, track.selected ? track.volume : 0);
  }

  select(id, selected) {
    const track = this.tracks.find((item) => item.id === id);
    if (!track) return;
    track.selected = selected;
    this.updateTrack(track);
    this.notify();
  }

  selectAll(selected) {
    for (const track of this.tracks) {
      track.selected = selected;
      this.updateTrack(track);
    }
    this.notify();
  }

  solo(id) {
    for (const track of this.tracks) {
      track.selected = track.id === id;
      this.updateTrack(track);
    }
    this.notify();
  }

  volume(id, value) {
    const track = this.tracks.find((item) => item.id === id);
    if (!track) return;
    track.volume = value;
    this.updateTrack(track);
  }

  setMasterVolume(value) {
    this.masterVolume = value;
    if (this.master) this.setGain(this.master.gain, value);
  }

  dispose() {
    this.disposed = true;
    this.playing = false;
    this.abort.abort();
    this.stopSources();
    for (const track of this.tracks) {
      if (track.gain) track.gain.disconnect();
      track.buffer = null;
    }
    if (this.context) this.context.close().catch(() => {});
  }
}

function humanSize(bytes) {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + " GB";
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + " MB";
  return (bytes / 1024).toFixed(1) + " KB";
}

function showAlert(message = "", informational = false) {
  $("alert").hidden = !message;
  $("alert").textContent = message;
  $("alert").classList.toggle("info", informational && Boolean(message));
}

function refreshButton() {
  const active = state.jobs.some((job) => activeStates.has(job.status));
  const modelReady = state.info?.models[state.mode] !== false;
  const gpuReady = state.mode === "decrypt" || state.info?.gpu.usable !== false;
  const ready = state.fileKind !== "checking" && state.fileKind !== "unsupported";
  $("start-button").textContent = state.mode === "decrypt" ? "▶ 开始解密" : "▶ 开始分离";
  $("start-button").disabled = !state.file || !ready || state.uploading || active || !modelReady || !gpuReady;
  $("start-hint").textContent = state.uploading ? "正在上传音频…" :
    active ? "当前有任务正在处理" :
    state.fileKind === "checking" ? "正在识别 MFLAC 格式…" :
    state.fileKind === "unsupported" ? "当前 MFLAC 加密版本不受支持" :
    !modelReady ? (state.mode === "decrypt" ? "当前系统不支持自动解密" : "所选模型文件缺失，请先下载模型") :
    !gpuReady ? "推理环境不可用，请检查运行日志" :
    !state.file ? "请先选择一段音频" :
    state.mode === "decrypt" ? "输出无损 FLAC，不占用 GPU" :
    state.fileKind === "musicex" ? "自动解密并校验后分轨" :
    state.info?.gpu.device === "cpu" ? "使用 CPU 分轨，处理时间可能较长" : "优先使用 CUDA GPU 执行分离";
}

function chooseMode(value) {
  state.mode = value;
  document.querySelectorAll('input[name="mode"]').forEach((radio) => {
    radio.checked = radio.value === value;
    radio.closest(".mode-card").classList.toggle("selected", radio.checked);
  });
  refreshButton();
}

function resetSourcePreview() {
  $("source-audio").pause();
  $("source-audio").removeAttribute("src");
  $("source-audio").load();
  $("source-audio").hidden = true;
  if (state.sourceUrl) URL.revokeObjectURL(state.sourceUrl);
  state.sourceUrl = null;
}

function sourcePreview(file, type) {
  state.sourceUrl = URL.createObjectURL(type ? new Blob([file], { type }) : file);
  $("source-audio").src = state.sourceUrl;
  $("source-audio").hidden = false;
}

async function selectFile(file) {
  if (!file) return;
  if (!extensions.test(file.name)) {
    showAlert("不支持此音频格式，请选择 WAV、MP3、FLAC、OGG、M4A 或 MFLAC。");
    return;
  }
  if (!file.size || file.size > 2 * 1024 ** 3) {
    showAlert("音频需小于 2 GB 且不能为空。");
    return;
  }
  showAlert();
  resetSourcePreview();
  state.file = file;
  const mflac = /\.mflac$/i.test(file.name);
  state.fileKind = mflac ? "checking" : "normal";
  $("mode-decrypt").hidden = !mflac;
  if (!mflac && state.mode === "decrypt") chooseMode("two");
  $("file-name").textContent = file.name;
  $("file-size").textContent = humanSize(file.size) + (mflac ? " · 正在识别格式" : " · 待处理");
  $("selected-file").hidden = false;
  refreshButton();
  if (!mflac) {
    sourcePreview(file);
    return;
  }
  try {
    const [header, footer] = await Promise.all([
      file.slice(0, 4).arrayBuffer(),
      file.slice(-16).arrayBuffer(),
    ]);
    if (state.file !== file) return;
    const head = String.fromCharCode(...new Uint8Array(header));
    const tail = new Uint8Array(footer);
    const magic = String.fromCharCode(...tail.slice(-8));
    const version = tail.length === 16 ? new DataView(footer).getUint32(4, true) : 0;
    if (head === "fLaC") {
      state.fileKind = "plain-flac";
      $("file-size").textContent = humanSize(file.size) + " · 普通 FLAC";
      sourcePreview(file, "audio/flac");
    } else if (magic === "musicex\0" && version === 1) {
      state.fileKind = "musicex";
      $("file-size").textContent = humanSize(file.size) + " · MusicEx 加密 · 处理时自动解密";
      showAlert("开始处理时会读取本机 QQ 音乐当前登录会话，获取所选文件的密钥。请保持 QQ 音乐登录。", true);
    } else {
      state.fileKind = "unsupported";
      $("file-size").textContent = humanSize(file.size) + " · 无法识别的 MFLAC";
      showAlert("此文件不是普通 FLAC，也不是支持的 MusicEx V1 格式。请选择其他文件。");
    }
  } catch {
    if (state.file !== file) return;
    state.fileKind = "unsupported";
    showAlert("无法读取 MFLAC 文件，请重新选择。");
  }
  refreshButton();
}

function clearFile() {
  resetSourcePreview();
  state.file = null;
  state.fileKind = null;
  $("file-input").value = "";
  $("selected-file").hidden = true;
  $("mode-decrypt").hidden = true;
  if (state.mode === "decrypt") chooseMode("two");
  showAlert();
  refreshButton();
}

function updateBadge(status) {
  const badge = $("result-badge");
  badge.textContent = statusLabels[status] || "等待任务";
  badge.className = "result-badge " + (activeStates.has(status) ? "running" : status || "");
}

function setProgress(progress) {
  const percent = Math.round(Math.max(0, Math.min(100, progress || 0)));
  $("task-percent").textContent = percent + "%";
  $("progress-fill").style.width = percent + "%";
  $("progress-track").setAttribute("aria-valuenow", percent);
}

function formatTime(seconds) {
  const milliseconds = Math.floor(Math.max(0, seconds || 0) * 1000);
  const total = Math.floor(milliseconds / 1000);
  return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0") + "." +
    String(milliseconds % 1000).padStart(3, "0");
}

function updateMixControls() {
  if (!mixer) return;
  const selected = mixer.tracks.filter((track) => track.selected);
  $("mix-count").textContent = "已选择 " + selected.length + " / " + mixer.tracks.length + " 轨";
  $("mix-select-all").checked = selected.length === mixer.tracks.length;
  $("mix-select-all").indeterminate = selected.length > 0 && selected.length < mixer.tracks.length;
  $("mix-play").disabled = Boolean(mixer.starting) || (!selected.length && !mixer.playing);
  $("mix-play").textContent = mixer.starting ? "正在加载音轨…" : mixer.playing ? "Ⅱ 暂停播放" : "▶ 播放所选";
  $("mix-restart").disabled = !mixer.ready;
  $("mix-seek").max = mixer.totalFrames;
  $("mix-seek").disabled = !mixer.ready;
  if (!scrubbing) {
    const frame = mixer.positionFrame;
    $("mix-seek").value = frame;
    updateMixTime(frame);
  }
  $("mix-hint").textContent = mixer.error || (mixer.starting
    ? "正在预载音轨 " + mixer.loaded + " / " + mixer.tracks.length + "，准备精确同步播放…"
    : mixer.ready
      ? "采样级同步 · " + (mixer.sampleRate / 1000).toFixed(1) + " kHz · 勾选音轨即从同一采样位置加入。"
      : "首次播放需载入全部音轨，之后勾选可立即加入，不偏离节拍。");
  $("mix-hint").classList.toggle("mix-error", Boolean(mixer.error));
  for (const row of $("tracks").querySelectorAll(".track")) {
    const track = mixer.tracks.find((item) => item.id === row.dataset.stem);
    if (!track) continue;
    row.querySelector(".track-select input").checked = track.selected;
    row.querySelector(".track-solo").classList.toggle("active", track.selected && selected.length === 1);
    row.querySelector(".track-solo").setAttribute("aria-pressed", String(track.selected && selected.length === 1));
  }
}

function updateMixTime(frame) {
  if (!mixer) return;
  const rate = mixer.sampleRate || 44100;
  $("mix-time").textContent = formatTime(frame / rate) + " / " + formatTime(mixer.totalFrames / rate);
  $("mix-sample").textContent = mixer.ready ? "采样 " + Math.round(frame).toLocaleString("zh-CN") : "";
}

function clearTracks() {
  if (mixer) mixer.dispose();
  mixer = null;
  $("tracks").replaceChildren();
  $("mix-player").hidden = true;
  scrubbing = false;
  $("mix-seek").value = 0;
  state.renderedTracks = null;
}

function renderDecodedAudio(job) {
  const decoded = job.decoded_audio;
  const available = decoded?.full_decode_passed === true;
  $("decoded-panel").hidden = !available;
  if (!available) {
    if (state.decodedPreviewJob) {
      $("decoded-audio").pause();
      $("decoded-audio").removeAttribute("src");
      $("decoded-audio").load();
      state.decodedPreviewJob = null;
    }
    return;
  }
  const details = [
    (decoded.sample_rate / 1000).toFixed(1) + " kHz",
    decoded.bits_per_sample + " bit",
    decoded.channels === 2 ? "立体声" : decoded.channels + " 声道",
    humanSize(decoded.size),
    decoded.source_pcm_md5_verified ? "原始 PCM 校验一致" : "完整解码通过",
  ];
  $("decoded-details").textContent = details.join(" · ");
  if (state.decodedPreviewJob !== job.id) {
    const url = "/api/jobs/" + job.id + "/decrypted";
    $("decoded-audio").src = url;
    $("decoded-download").href = url + "?download=1";
    $("decoded-download").download = decoded.name;
    state.decodedPreviewJob = job.id;
  }
}

function logAtBottom(output) {
  return output.scrollHeight - output.clientHeight - output.scrollTop <= 8;
}

function showLatestLog() {
  const output = $("log-output");
  followLog = true;
  if (output.textContent !== latestLogText) output.textContent = latestLogText;
  output.scrollTop = output.scrollHeight;
  $("log-resume").hidden = true;
}

function renderLog(job) {
  const output = $("log-output");
  latestLogText = job.logs?.join("\n") || "等待运行日志…";
  if (logJobId !== job.id) {
    logJobId = job.id;
    showLatestLog();
    return;
  }
  // Keep the visible snapshot stable while reading older lines, even when
  // the server's bounded log history drops its oldest entries.
  if (followLog) showLatestLog();
}

function renderTask(job) {
  $("empty-results").hidden = true;
  $("task-results").hidden = false;
  updateBadge(job.status);
  $("task-mode").textContent = modes[job.mode];
  $("task-name").textContent = job.name;
  $("task-stage").textContent = job.stage || statusLabels[job.status];
  setProgress(job.progress);
  $("task-error").hidden = !job.error;
  $("task-error").textContent = job.error || "";
  $("task-warning").hidden = !job.warnings?.length;
  $("task-warning").textContent = job.warnings?.length
    ? "技术验证通过，存在 " + job.warnings.length + " 条音质提示（例如某些乐器电平较低）。请试听确认，详细信息见运行日志。"
    : "";
  renderDecodedAudio(job);
  $("logs").hidden = job.status === "uploading";
  renderLog(job);
  if (state.renderedTracks !== job.id || job.status !== "completed") {
    if (state.renderedTracks !== null) clearTracks();
  }
  if (job.status === "completed" && state.renderedTracks !== job.id && !job.files?.length) {
    state.renderedTracks = job.id;
    $("mix-player").hidden = true;
  }
  if (job.status === "completed" && state.renderedTracks !== job.id && job.files?.length) {
    const renderMixer = new SampleMixer(job.files.map((file) => ({
      ...file, url: "/api/jobs/" + job.id + "/audio/" + encodeURIComponent(file.name),
    })), () => {
      if (mixer === renderMixer) updateMixControls();
    });
    mixer = renderMixer;
    $("mix-master").value = Math.round(mixer.masterVolume * 100);
    $("mix-master-value").textContent = $("mix-master").value + "%";
    for (const file of job.files) {
      const row = document.createElement("div");
      row.className = "track";
      row.dataset.stem = file.stem;
      const select = document.createElement("label");
      select.className = "track-select";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = true;
      checkbox.setAttribute("aria-label", "同步播放" + (stemNames[file.stem] || file.stem));
      select.append(checkbox);
      const name = document.createElement("div");
      name.className = "track-name";
      const icon = document.createElement("span");
      icon.className = "track-icon";
      icon.textContent = stemIcons[file.stem] || "♫";
      const label = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = stemNames[file.stem] || file.stem;
      const detail = document.createElement("small");
      detail.textContent = "WAV · " + humanSize(file.size);
      label.append(title, detail);
      name.append(icon, label);
      const url = "/api/jobs/" + job.id + "/audio/" + encodeURIComponent(file.name);
      checkbox.addEventListener("change", () => {
        renderMixer.select(file.stem, checkbox.checked);
      });
      const volume = document.createElement("label");
      volume.className = "track-volume";
      const volumeSlider = document.createElement("input");
      volumeSlider.type = "range";
      volumeSlider.min = "0";
      volumeSlider.max = "100";
      volumeSlider.value = "100";
      volumeSlider.setAttribute("aria-label", title.textContent + "音量");
      const volumeValue = document.createElement("span");
      volumeValue.textContent = "100%";
      volumeSlider.addEventListener("input", () => {
        renderMixer.volume(file.stem, Number(volumeSlider.value) / 100);
        volumeValue.textContent = volumeSlider.value + "%";
      });
      volume.append(volumeSlider, volumeValue);
      const solo = document.createElement("button");
      solo.type = "button";
      solo.className = "track-solo";
      solo.textContent = "独奏";
      solo.setAttribute("aria-label", "独奏" + title.textContent);
      solo.setAttribute("aria-pressed", "false");
      solo.addEventListener("click", () => {
        renderMixer.solo(file.stem);
        if (!renderMixer.playing && !renderMixer.starting) {
          $("source-audio").pause();
          $("decoded-audio").pause();
          renderMixer.play();
        }
      });
      const download = document.createElement("a");
      download.className = "download-link";
      download.href = url + "?download=1";
      download.download = file.name;
      download.textContent = "↓ 下载";
      download.setAttribute("aria-label", "下载" + title.textContent);
      row.append(select, name, volume, solo, download);
      $("tracks").append(row);
    }
    state.renderedTracks = job.id;
    $("mix-player").hidden = !job.files.length;
    updateMixControls();
  }
}

function renderHistory() {
  $("history-count").textContent = state.jobs.length;
  $("history-total").textContent = state.jobs.length + " 项";
  const container = $("history-list");
  container.replaceChildren();
  if (!state.jobs.length) {
    const empty = document.createElement("p");
    empty.className = "history-empty";
    empty.textContent = "暂无历史任务，完成第一次分离后将在此显示。";
    container.append(empty);
    return;
  }
  for (const job of state.jobs) {
    const row = document.createElement("div");
    row.className = "history-row";
    const label = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = job.name;
    const description = document.createElement("small");
    description.textContent = modes[job.mode] + " · " + humanSize(job.size);
    label.append(name, description);
    const badge = document.createElement("span");
    badge.className = "result-badge " + (activeStates.has(job.status) ? "running" : job.status);
    badge.textContent = statusLabels[job.status] || job.status;
    const date = document.createElement("span");
    date.className = "history-date";
    date.textContent = new Date(job.created * 1000).toLocaleString("zh-CN", { dateStyle: "short", timeStyle: "short" });
    const button = document.createElement("button");
    button.className = "secondary-button";
    button.textContent = "查看任务";
    button.addEventListener("click", () => {
      state.selected = job.id;
      location.hash = "#workspace";
      renderTask(job);
      poll();
      $("results-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    row.append(label, badge, date, button);
    container.append(row);
  }
}

async function getJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "本地服务请求失败。");
  return data;
}

async function poll() {
  if (state.polling) return;
  state.polling = true;
  try {
    state.jobs = await getJson("/api/jobs");
    renderHistory();
    if (!state.selected && !state.uploading) {
      state.selected = state.jobs.find((job) => activeStates.has(job.status))?.id || state.jobs[0]?.id || null;
    }
    const selected = state.selected;
    if (selected && !state.uploading) {
      const job = await getJson("/api/jobs/" + selected);
      if (state.selected === selected && !state.uploading) renderTask(job);
    }
    refreshButton();
  } catch (error) {
    showAlert("无法连接本地服务：" + error.message);
  } finally {
    state.polling = false;
  }
}

function upload() {
  if (!state.file || $("start-button").disabled) return;
  const file = state.file;
  const mode = state.mode;
  state.uploading = true;
  state.selected = null;
  clearTracks();
  showAlert();
  refreshButton();
  const pending = { id: "upload", name: file.name, mode, status: "uploading", stage: "正在接收音频", progress: 0 };
  renderTask(pending);
  $("results-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
  const request = new XMLHttpRequest();
  const query = new URLSearchParams({ mode, name: file.name });
  request.open("POST", "/api/jobs?" + query);
  request.setRequestHeader("Content-Type", "application/octet-stream");
  request.setRequestHeader("X-MusicSep-Upload", "1");
  request.upload.onprogress = (event) => {
    if (event.lengthComputable) {
      setProgress(event.loaded * 100 / event.total);
      $("task-stage").textContent = "正在上传 · " + humanSize(event.loaded) + " / " + humanSize(event.total);
    }
  };
  const failed = (message) => {
    state.uploading = false;
    renderTask({ ...pending, status: "failed", stage: "未能启动任务", error: message });
    refreshButton();
    poll();
  };
  request.onload = () => {
    let response;
    try { response = JSON.parse(request.responseText); }
    catch { failed("服务返回了无效响应。"); return; }
    if (request.status !== 202) { failed(response.error || "上传失败。"); return; }
    state.selected = response.id;
    state.uploading = false;
    renderTask({ ...pending, id: response.id, status: "queued", stage: "正在启动分离任务", progress: 2 });
    poll();
    refreshButton();
  };
  request.onerror = () => failed("本地服务连接中断，请重试。");
  request.send(file);
}

function route() {
  const history = location.hash === "#history";
  $("workspace").hidden = history;
  $("history").hidden = !history;
  $("nav-workspace").classList.toggle("active", !history);
  $("nav-history").classList.toggle("active", history);
  $("breadcrumb").textContent = history ? "历史任务" : "分轨工作台";
  if (history) renderHistory();
}

async function loadInfo() {
  try {
    state.info = await getJson("/api/info");
    const gpu = state.info.gpu;
    $("gpu-dot").className = "status-dot " + (gpu.usable ? "online" : "offline");
    $("gpu-state").textContent = gpu.available ? "NVIDIA GPU 已连接" : gpu.usable ? "CPU 模式已就绪" : "设备不可用";
    $("gpu-name").textContent = gpu.name;
    $("gpu-memory").textContent = gpu.memory ? (gpu.memory / 1024).toFixed(1) + " GB 显存 · 本地推理" : gpu.usable ? "CPU 本地推理 · 速度较慢" : "请检查运行环境";
  } catch {
    $("gpu-state").textContent = "无法连接服务";
    $("gpu-dot").className = "status-dot offline";
  }
  refreshButton();
}

$("file-input").addEventListener("change", (event) => selectFile(event.target.files[0]));
$("clear-file").addEventListener("click", clearFile);
const dropzone = $("dropzone");
for (const event of ["dragenter", "dragover"]) {
  dropzone.addEventListener(event, (e) => { e.preventDefault(); dropzone.classList.add("drag-over"); });
}
for (const event of ["dragleave", "drop"]) {
  dropzone.addEventListener(event, (e) => { e.preventDefault(); dropzone.classList.remove("drag-over"); });
}
dropzone.addEventListener("drop", (event) => selectFile(event.dataTransfer.files[0]));
dropzone.tabIndex = 0;
dropzone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") { event.preventDefault(); $("file-input").click(); }
});
document.querySelectorAll('input[name="mode"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    chooseMode(radio.value);
  });
});
$("start-button").addEventListener("click", upload);
$("log-output").addEventListener("scroll", () => {
  const output = $("log-output");
  if (!output.clientHeight) return;
  if (logAtBottom(output)) {
    showLatestLog();
  } else {
    followLog = false;
    $("log-resume").hidden = false;
  }
});
$("logs").addEventListener("toggle", () => {
  if ($("logs").open && followLog) showLatestLog();
});
$("log-resume").addEventListener("click", showLatestLog);
$("mix-play").addEventListener("click", () => {
  if (!mixer) return;
  if (mixer.playing) mixer.pause();
  else {
    $("source-audio").pause();
    $("decoded-audio").pause();
    mixer.play();
  }
});
$("mix-restart").addEventListener("click", () => mixer?.seek(0));
$("mix-seek").addEventListener("input", (event) => {
  scrubbing = true;
  updateMixTime(Number(event.target.value));
});
$("mix-seek").addEventListener("change", (event) => {
  scrubbing = false;
  mixer?.seek(Number(event.target.value));
});
$("mix-select-all").addEventListener("change", (event) => {
  mixer?.selectAll(event.target.checked);
});
$("mix-master").addEventListener("input", (event) => {
  mixer?.setMasterVolume(Number(event.target.value) / 100);
  $("mix-master-value").textContent = event.target.value + "%";
});
$("decoded-audio").addEventListener("play", () => mixer?.pause());
setInterval(() => {
  // This timer only updates the visual position. It never changes audio playback.
  if (mixer?.playing && !scrubbing) {
    const frame = mixer.positionFrame;
    $("mix-seek").value = frame;
    updateMixTime(frame);
  }
}, 50);
window.addEventListener("hashchange", route);
route();
loadInfo();
poll();
setInterval(poll, 1800);
