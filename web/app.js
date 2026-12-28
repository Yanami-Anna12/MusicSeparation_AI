"use strict";

const $ = (id) => document.getElementById(id);
const state = { file: null, fileKind: null, sourceUrl: null, mode: "two", jobs: [], selected: null, info: null, uploading: false, polling: false, renderedTracks: null, decodedPreviewJob: null };
const activeStates = new Set(["uploading", "queued", "running"]);
const statusLabels = { uploading: "上传中", queued: "等待启动", running: "处理中", completed: "已完成", failed: "失败", cancelled: "已取消" };
const modes = { two: "高质量双轨 · ViperX 1297", six: "快速六轨 · HTDemucs 6s", six_sw: "高质量六轨（实验性）· BS-RoFormer SW", decrypt: "仅解密原始音频" };
const stemNames = { vocals: "人声", instrumental: "伴奏", drums: "鼓", bass: "贝斯", guitar: "吉他", piano: "钢琴", other: "其他" };
const stemIcons = { vocals: "V", instrumental: "I", drums: "D", bass: "B", guitar: "G", piano: "P", other: "O" };
const plainExtensions = [".wav", ".ogg", ".mp3", ".flac", ".m4a", ".opus", ".aac", ".aiff", ".aif"];
let encryptedExtensions = new Set([
  ".qmc0", ".qmc2", ".qmc3", ".qmc4", ".qmc6", ".qmc8", ".qmcflac", ".qmcogg",
  ".mflac", ".mflac0", ".mflac1", ".mflac2", ".mflaca", ".mflach", ".mflacl", ".mflacm",
  ".mgg", ".mgg0", ".mgg1", ".mgg2", ".mgga", ".mggh", ".mggl", ".mggm",
  ".mmp4", ".tkm", ".tm0", ".tm2", ".tm3", ".tm6",
  ".bkcmp3", ".bkcm4a", ".bkcflac", ".bkcwav", ".bkcape", ".bkcogg", ".bkcwma",
  ".666c6163", ".6d3461", ".6d7033", ".6f6767", ".776176",
  ".ncm", ".kgm", ".kgma", ".vpr", ".kgg", ".kgm.flac", ".vpr.flac",
]);

function encryptedExtension(name) {
  const lower = name.toLowerCase();
  for (const suffix of [".kgm.flac", ".vpr.flac"]) {
    if (lower.endsWith(suffix)) return suffix;
  }
  const suffix = lower.slice(lower.lastIndexOf("."));
  return encryptedExtensions.has(suffix) ? suffix : null;
}

function updateFileAccept() {
  $("file-input").accept = [...plainExtensions, ...encryptedExtensions].join(",");
}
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
      id: file.stem, url: file.url, selected: !["silent", "quiet"].includes(file.audibility), volume: 1,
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
    state.fileKind === "checking" ? "正在识别加密音频格式…" :
    state.fileKind === "unsupported" ? "无法读取所选文件" :
    !modelReady ? (state.mode === "decrypt" ? "当前系统不支持自动解密" : "请在模型管理中安装或重新导入所选模型") :
    !gpuReady ? "推理环境不可用，请检查运行日志" :
    !state.file ? "请先选择一段音频" :
    state.mode === "decrypt" ? "输出原始编码格式，不占用 GPU" :
    ["musicex", "encrypted"].includes(state.fileKind) ? "自动解密并校验后分轨" :
    state.info?.gpu.device === "cpu" ? "使用 CPU 分轨，处理时间可能较长" : "优先使用 CUDA GPU 执行分离";
}

function chooseMode(value) {
  state.mode = value;
  document.querySelectorAll('input[name="mode"]').forEach((radio) => {
    radio.checked = radio.value === value;
    radio.closest(".mode-card").classList.toggle("selected", radio.checked);
  });
  if (state.info?.models[value] === false && value !== "decrypt") {
    $("model-manager").open = true;
    $("model-manager").scrollIntoView({behavior: "smooth", block: "nearest"});
  }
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
  const encrypted = encryptedExtension(file.name);
  if (!encrypted && !plainExtensions.some(ext => file.name.toLowerCase().endsWith(ext))) {
    showAlert("不支持所选文件格式。");
    return;
  }
  if (!file.size || file.size > 2 * 1024 ** 3) {
    showAlert("音频需小于 2 GB 且不能为空。");
    return;
  }
  showAlert();
  resetSourcePreview();
  state.file = file;
  const qqAudio = encrypted?.startsWith(".mflac") || encrypted?.startsWith(".mgg");
  const mgg = encrypted?.startsWith(".mgg");
  state.fileKind = qqAudio ? "checking" : encrypted ? "encrypted" : "normal";
  $("mode-decrypt").hidden = !encrypted;
  if (!encrypted && state.mode === "decrypt") chooseMode("two");
  $("file-name").textContent = file.name;
  $("file-size").textContent = humanSize(file.size) + (qqAudio ? " · 正在识别格式" : encrypted ? " · 加密音频 · 待处理" : " · 待处理");
  $("selected-file").hidden = false;
  refreshButton();
  if (!qqAudio) {
    if (!encrypted) sourcePreview(file);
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
    if (head === (mgg ? "OggS" : "fLaC")) {
      state.fileKind = mgg ? "plain-ogg" : "plain-flac";
      $("file-size").textContent = humanSize(file.size) + (mgg ? " · 普通 OGG" : " · 普通 FLAC");
      sourcePreview(file, mgg ? "audio/ogg" : "audio/flac");
    } else if (magic === "musicex\0" && version === 1) {
      state.fileKind = "musicex";
      $("file-size").textContent = humanSize(file.size) + " · MusicEx 加密 · 处理时自动解密";
      showAlert("开始处理时会读取本机 QQ 音乐当前登录会话，获取所选文件的密钥。请保持 QQ 音乐登录。", true);
    } else {
      state.fileKind = "encrypted";
      $("file-size").textContent = humanSize(file.size) + " · 加密音频 · 待处理";
      showAlert("将尝试使用本地兼容解析器处理该版本。", true);
    }
  } catch {
    if (state.file !== file) return;
    state.fileKind = "unsupported";
    showAlert("无法读取 QQ 音乐文件，请重新选择。");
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
  $("mix-export").disabled = !selected.length || state.exporting;
  $("mix-play").textContent = mixer.starting ? "正在加载音轨…" : mixer.playing ? "Ⅱ 暂停播放" : "▶ 播放所选";
  $("mix-restart").disabled = !mixer.ready;
  $("mix-seek").max = mixer.totalFrames;
  $("mix-seek").disabled = !mixer.ready;
  if (!scrubbing) {
    const frame = mixer.positionFrame;
    $("mix-seek").value = frame;
    updateMixTime(frame);
  }
  $("mix-hint").textContent = mixer.error || (!selected.length ? "请先勾选至少一条音轨，再试听或导出。" : mixer.starting
    ? "正在预载音轨 " + mixer.loaded + " / " + mixer.tracks.length + "，准备精确同步播放…"
    : mixer.ready
      ? "采样级同步 · " + (mixer.sampleRate / 1000).toFixed(1) + " kHz · 勾选音轨即从同一采样位置加入。"
      : "首次播放需载入全部音轨，之后勾选可立即加入，不偏离节拍。");
  $("mix-hint").classList.toggle("mix-error", Boolean(mixer.error));
  for (const row of $("tracks").querySelectorAll(".track")) {
    const track = mixer.tracks.find((item) => item.id === row.dataset.stem);
    if (!track) continue;
    row.querySelector(".track-select input").checked = track.selected;
    row.classList.toggle("track-inactive", row.dataset.quiet === "true" && !track.selected);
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
  const format = (decoded.format || "flac").toUpperCase();
  $("decoded-title").textContent = "已验证的原始 " + format;
  $("decoded-icon").textContent = format[0];
  $("decoded-download").textContent = "↓ 下载 " + format;
  const details = [
    (decoded.sample_rate / 1000).toFixed(1) + " kHz",
    decoded.bits_per_sample ? decoded.bits_per_sample + " bit" : decoded.codec?.toUpperCase(),
    decoded.channels === 2 ? "立体声" : decoded.channels + " 声道",
    humanSize(decoded.size),
    decoded.source_pcm_md5_verified ? "原始 PCM 校验一致" : "完整解码通过",
  ];
  $("decoded-details").textContent = details.filter(Boolean).join(" · ");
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
  $("cancel-job").hidden = !["uploading", "queued", "running"].includes(job.status) || !/^[0-9a-f]{32}$/.test(job.id || "");
  if (!["uploading", "queued", "running"].includes(job.status)) $("cancel-job").disabled = false;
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
      row.dataset.quiet = String(["silent", "quiet"].includes(file.audibility));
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
      detail.textContent = "WAV · " + humanSize(file.size) + (file.audibility === "silent" ? " · 静音" : file.audibility === "quiet" ? " · 近乎静音" : "");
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

$("cancel-job").addEventListener("click", async () => {
  if (!state.selected) return;
  const response = await fetch("/api/jobs/" + state.selected + "/cancel", {
    method: "POST", headers: { "X-MusicSep-Upload": "1" },
  });
  const data = await response.json();
  if (!response.ok) showAlert(data.error || "无法取消任务。");
  else $("cancel-job").disabled = true;
});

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

async function upload() {
  if (!state.file || $("start-button").disabled) return;
  try {
    if (!(await refreshFFmpeg()).ready) {
      $("ffmpeg-panel").open = true;
      $("ffmpeg-panel").scrollIntoView({behavior: "smooth"});
      return;
    }
  } catch (error) { showAlert(error.message); return; }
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
    refreshModels();
    if (Array.isArray(state.info.encrypted_extensions)) {
      encryptedExtensions = new Set(state.info.encrypted_extensions);
      updateFileAccept();
    }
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
updateFileAccept();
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
$("mix-export").addEventListener("click", () => {
  const selected = mixer?.tracks.filter(track => track.selected) || [];
  if (!selected.length || state.exporting || !state.renderedTracks) return;
  state.exporting = true;
  updateMixControls();
  const query = new URLSearchParams();
  selected.forEach(track => query.append("stem", track.id));
  const link = document.createElement("a");
  link.href = `/api/jobs/${state.renderedTracks}/mix?${query}`;
  link.download = `mix-${selected.map(track => track.id).join("+")}.wav`;
  link.click();
  setTimeout(() => { state.exporting = false; if (mixer) updateMixControls(); }, 3000);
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
// Keep model transfers independent of the separation job and mixer state.
let modelSnapshot;
let modelRefreshBusy = false;
const modelRows = new Map();

function modelError(message) {
  $("model-error").textContent = message;
  $("model-error").hidden = !message;
}

async function postModel(path, body) {
  const response = await fetch(`/api/models/${path}`, {
    method: "POST", headers: {"X-MusicSep-Upload": "1"}, body,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  renderModels(data);
}

function modelRow(kind) {
  if (modelRows.has(kind)) return modelRows.get(kind);
  const row = document.createElement("section");
  row.className = "model-store-row";
  const label = document.createElement("strong");
  const details = document.createElement("small");
  const source = document.createElement("code");
  const feedback = document.createElement("small");
  const fileState = document.createElement("small");
  const blockReason = document.createElement("small");
  blockReason.className = "task-warning";
  const fileProgress = document.createElement("small");
  const progress = document.createElement("progress");
  progress.setAttribute("aria-label", "模型传输进度");
  const picker = document.createElement("input");
  picker.type = "file";
  picker.hidden = true;
  picker.accept = kind === "six" ? ".th" : ".ckpt";
  const actions = document.createElement("div");
  actions.className = "model-actions";
  function button(text, action) {
    const control = document.createElement("button");
    control.className = "download-link";
    control.type = "button";
    control.textContent = text;
    control.addEventListener("click", action);
    actions.append(control);
    return control;
  }
  const perform = (action, body) => {
    modelError("");
    return postModel(`${kind}/${action}`, body).catch(error => modelError(error.message));
  };
  const importButton = button("导入权重", () => picker.click());
  let configImport;
  if (kind === "six_sw") {
    const configPicker = document.createElement("input");
    configPicker.type = "file";
    configPicker.accept = ".yaml,.yml";
    configPicker.hidden = true;
    configImport = button("导入 YAML 配置", () => configPicker.click());
    configPicker.addEventListener("change", () => {
      const file = configPicker.files[0];
      configPicker.value = "";
      if (file) perform("import-config", file);
    });
    row.append(configPicker);
  }
  const network = document.createElement("select");
  network.setAttribute("aria-label", "下载网络方式");
  for (const [value, text] of [["direct", "直接连接"], ["system", "系统代理"], ["proxy", "自定义 HTTP 代理"]]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = text;
    network.append(option);
  }
  const proxyUrl = document.createElement("input");
  proxyUrl.type = "url";
  proxyUrl.placeholder = "HTTP 代理地址";
  proxyUrl.setAttribute("aria-label", "HTTP 代理地址");
  proxyUrl.hidden = true;
  network.addEventListener("change", () => { proxyUrl.hidden = network.value !== "proxy"; });
  const networkOptions = document.createElement("div");
  networkOptions.className = "model-actions";
  networkOptions.append(network, proxyUrl);
  const networkData = () => ({network: network.value, proxy_url: proxyUrl.value});
  const download = button("下载安装", () => {
    const model = modelSnapshot.models[kind];
    const notice = model.download_notice;
    if (notice && !window.confirm(notice + "\n是否确认并继续？")) return;
    perform("download", JSON.stringify({...networkData(), acknowledged: Boolean(notice), force: model.status === "ready"}));
  });
  const pause = button("暂停", () => perform("pause"));
  const cancel = button("取消下载", () => {
    if (window.confirm("取消并删除本次未完成的下载缓存？")) perform("cancel");
  });
  const resume = button("继续下载", () => perform("resume", JSON.stringify(networkData())));
  const urlForm = document.createElement("form");
  const weightUrl = document.createElement("input");
  weightUrl.type = "url";
  weightUrl.placeholder = "权重 HTTPS 地址";
  weightUrl.required = true;
  weightUrl.setAttribute("aria-label", "权重 HTTPS 地址");
  urlForm.append(weightUrl);
  const configUrl = document.createElement("input");
  if (kind === "six_sw") {
    configUrl.type = "url";
    configUrl.placeholder = "YAML 配置 HTTPS 地址";
    configUrl.required = true;
    configUrl.setAttribute("aria-label", "YAML 配置 HTTPS 地址");
    urlForm.append(configUrl);
  }
  const install = document.createElement("button");
  install.className = "download-link";
  install.textContent = "从自定义地址安装";
  urlForm.append(install);
  urlForm.addEventListener("submit", event => {
    event.preventDefault();
    perform("download-url", JSON.stringify({weight_url: weightUrl.value, config_url: configUrl.value,
      network: network.value, proxy_url: proxyUrl.value,
      force: modelSnapshot?.models[kind]?.status === "ready"}));
  });
  const advanced = document.createElement("details");
  const advancedTitle = document.createElement("summary");
  advancedTitle.textContent = "高级设置 · 自定义下载地址";
  advanced.append(advancedTitle, urlForm);
  const remove = button("删除模型", () => {
    if (window.confirm(`确定删除 ${modelSnapshot.models[kind].name} 的本地模型文件？`)) perform("delete");
  });
  picker.addEventListener("change", () => {
    const file = picker.files[0];
    picker.value = "";
    if (file) perform("import", file);
  });
  row.append(label, details, source, blockReason, fileState, networkOptions, feedback, progress, fileProgress,
    actions, advanced, picker);
  $("model-list").append(row);
  const controls = {label, details, source, blockReason, fileState, feedback, progress, fileProgress,
    download, pause, cancel, resume, importButton, configImport, install, remove, network, proxyUrl, advanced,
    restored: false};
  modelRows.set(kind, controls);
  return controls;
}

function renderModels(snapshot) {
  $("mode-sw").hidden = !Object.hasOwn(snapshot.models, "six_sw");
  const first = !modelSnapshot;
  const changed = first || modelSnapshot.directory !== snapshot.directory || modelSnapshot.proxy !== snapshot.proxy;
  modelSnapshot = snapshot;
  if (changed) {
    $("model-directory").value = snapshot.directory;
    $("model-proxy").value = snapshot.proxy;
  }
  let installed = 0;
  for (const [kind, model] of Object.entries(snapshot.models)) {
    const c = modelRow(kind);
    const transfer = model.transfer;
    const running = ["running", "connecting", "downloading", "validating", "installing"].includes(transfer.status);
    const ready = model.status === "ready";
    const files = model.files || {};
    const missingFiles = Object.entries(files).filter(([, state]) => state === "missing").map(([name]) => name);
    const invalidFiles = Object.entries(files).filter(([, state]) => state === "invalid").map(([name]) => name);
    const fileNotes = [
      missingFiles.length ? `缺少 ${missingFiles.join("、")}` : "",
      invalidFiles.length ? `校验失败 ${invalidFiles.join("、")}` : "",
    ].filter(Boolean);
    const total = model.size + (kind === "six_sw" ? model.config_size : 0);
    const received = Math.min(total, transfer.received || 0);
    const percent = total ? Math.floor(100 * received / total) : 0;
    const labels = {running: "正在连接", connecting: "正在连接", downloading: "正在下载", paused: "已暂停",
      validating: "正在校验", installing: "正在安装", failed: "安装失败", cancelled: "已取消",
      completed: "已安装", incomplete: "等待 YAML 配置"};
    const phase = labels[transfer.status] || (ready ? "已安装" : "未安装");
    if (!c.restored && transfer.status === "paused" && transfer.network) {
      c.network.value = transfer.network;
      c.proxyUrl.value = transfer.proxy_url || "";
      c.proxyUrl.hidden = c.network.value !== "proxy";
      c.restored = true;
    }
    if (first && snapshot.proxy && !c.proxyUrl.value) c.proxyUrl.value = snapshot.proxy;
    installed += Number(ready);
    if (state.info) state.info.models[kind] = ready;
    const transferPhase = running || ["paused", "failed", "incomplete"].includes(transfer.status);
    c.label.textContent = `${model.name} · ${transferPhase ? phase : ready ? "已安装" : model.status === "invalid" ? "文件校验失败" : "未安装"}` +
      (!ready && !transferPhase && fileNotes.length ? ` · ${fileNotes.join("；")}` : "");
    const capability = {two: "人声和伴奏双轨", six: "人声、鼓、贝斯、吉他、钢琴及其他", six_sw: "高质量六轨"}[kind] || "音源分离";
    const filenames = kind === "six_sw" ? `${model.filename} + ${model.config}` : model.filename;
    c.details.textContent = `${capability} · ${filenames} · ${(model.size / 1048576).toFixed(1)} MiB · ${model.license}`;
    c.source.textContent = model.source;
    c.blockReason.hidden = model.can_download;
    c.blockReason.textContent = model.can_download ? "" :
      `默认下载不可用：${model.download_block_reason || "未提供已核实的来源"}。请本地导入或使用高级设置中的自定义 HTTPS 地址。`;
    c.fileState.textContent = fileNotes.join("；");
    const eta = transfer.speed > 0 ? Math.ceil((total - received) / transfer.speed) + " 秒" : "计算中";
    c.feedback.textContent = transfer.error || (running || transfer.status === "paused" ?
      `${phase} · ${percent}% · ${(received / 1048576).toFixed(1)} / ${(total / 1048576).toFixed(1)} MiB · ${((transfer.speed || 0) / 1048576).toFixed(1)} MiB/s · 预计剩余 ${eta}` : "");
    c.fileProgress.textContent = [transfer.current_file && `当前文件 ${transfer.current_file}`, transfer.message,
      ...Object.entries(transfer.files || {}).map(([name, bytes]) => `${name} · ${(bytes / 1048576).toFixed(2)} MiB`)] .filter(Boolean).join(" · ");
    c.progress.hidden = !(running || transfer.status === "paused" || transfer.status === "failed");
    c.progress.max = total;
    c.progress.value = received;
    c.importButton.disabled = running || ready;
    if (c.configImport) c.configImport.disabled = running || ready;
    c.download.hidden = !model.can_download || (model.resumable && ["paused", "failed"].includes(transfer.status));
    c.download.disabled = running;
    c.download.textContent = ready ? "重新下载" : "下载安装";
    const transferring = ["running", "connecting", "downloading"].includes(transfer.status);
    c.pause.hidden = !transferring;
    c.cancel.hidden = !(transferring || (model.resumable && ["paused", "failed"].includes(transfer.status)));
    c.resume.hidden = running || !model.resumable;
    c.resume.textContent = transfer.status === "failed" ? "重试下载" : "继续下载";
    c.install.disabled = running;
    c.advanced.hidden = running;
    c.remove.disabled = running || !Object.values(files).some(state => state !== "missing");
  }
  $("model-overview").textContent = `${installed} / ${Object.keys(snapshot.models).length} 已校验`;
  refreshButton();
}

async function refreshModels() {
  if (modelRefreshBusy) return;
  modelRefreshBusy = true;
  try { renderModels(await getJson("/api/models")); }
  catch (error) { modelError(error.message); }
  finally { modelRefreshBusy = false; }
}

$("model-settings").addEventListener("submit", event => {
  event.preventDefault();
  modelError("");
  postModel("settings", JSON.stringify({directory: $("model-directory").value, proxy: $("model-proxy").value}))
    .catch(error => modelError(error.message));
});
setInterval(refreshModels, 1500);

async function refreshFFmpeg() {
  const info = await getJson("/api/ffmpeg");
  const task = info.transfer;
  $("ffmpeg-download").disabled = info.ready || task.status === "running";
  $("ffmpeg-state").textContent = info.ready ? `${info.version} · ${info.directory}` :
    task.status === "running" ? `${humanSize(task.received)} / ${humanSize(info.size)} · ${humanSize(task.speed)}/s` :
    task.error || "找不到兼容的 FFmpeg。可下载固定版本，或指定已有目录。";
  return info;
}

async function ffmpegAction(action, body = "") {
  try {
    const response = await fetch(`/api/ffmpeg/${action}`, {method: "POST", headers: {"X-MusicSep-Upload": "1"}, body});
    if (!response.ok) throw new Error((await response.json()).error);
    await refreshFFmpeg();
  } catch (error) { $("ffmpeg-state").textContent = error.message; }
}

$("ffmpeg-download").addEventListener("click", () => ffmpegAction("download"));
$("ffmpeg-import").addEventListener("submit", event => {
  event.preventDefault();
  ffmpegAction("import", $("ffmpeg-directory").value);
});
setInterval(() => { if ($("ffmpeg-panel").open) refreshFFmpeg().catch(() => {}); }, 1500);
