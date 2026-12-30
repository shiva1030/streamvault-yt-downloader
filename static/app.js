const urlForm = document.getElementById("url-form");
const urlInput = document.getElementById("url-input");
const pasteBtn = document.getElementById("paste-btn");
const clearBtn = document.getElementById("clear-btn");
const fetchBtn = document.getElementById("fetch-btn");
const errorBanner = document.getElementById("error-banner");

const skeletonSection = document.getElementById("skeleton-section");
const resultsSection = document.getElementById("results-section");
const videoThumb = document.getElementById("video-thumb");
const videoDuration = document.getElementById("video-duration");
const videoChannel = document.getElementById("video-channel");
const videoViews = document.getElementById("video-views");
const videoTitle = document.getElementById("video-title");
const videoCount = document.getElementById("video-count");
const audioCount = document.getElementById("audio-count");

const videoPanel = document.getElementById("video-panel");
const audioPanel = document.getElementById("audio-panel");
const tabButtons = document.querySelectorAll(".tab-btn");

const quickBestVideo = document.getElementById("quick-best-video");
const quickBestMp3 = document.getElementById("quick-best-mp3");

const historySection = document.getElementById("history-section");
const historyList = document.getElementById("history-list");
const clearHistoryBtn = document.getElementById("clear-history-btn");

const downloadToast = document.getElementById("download-toast");
const toastTitle = document.getElementById("toast-title");
const toastDetail = document.getElementById("toast-detail");
const toastProgress = document.getElementById("toast-progress");
const toastClose = document.getElementById("toast-close");

let currentVideo = null;
let activePollTimer = null;

function formatDuration(seconds) {
  if (!seconds || seconds <= 0) return "0:00";
  const hrs = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function formatViews(views) {
  if (!views) return "YouTube Video";
  if (views >= 1_000_000_000) return `${(views / 1_000_000_000).toFixed(1)}B views`;
  if (views >= 1_000_000) return `${(views / 1_000_000).toFixed(1)}M views`;
  if (views >= 1_000) return `${(views / 1_000).toFixed(1)}K views`;
  return `${views} views`;
}

function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.remove("hidden");
}

function hideError() {
  errorBanner.classList.add("hidden");
  errorBanner.textContent = "";
}

function updateClearVisibility() {
  clearBtn.classList.toggle("hidden", !urlInput.value.trim());
}

urlInput.addEventListener("input", updateClearVisibility);

clearBtn.addEventListener("click", () => {
  urlInput.value = "";
  updateClearVisibility();
  hideError();
  urlInput.focus();
});

pasteBtn.addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      urlInput.value = text.trim();
      updateClearVisibility();
      if (/youtu(\.be|be\.com)/i.test(text)) {
        fetchVideoInfo(text.trim());
      }
    }
  } catch {
    showError("Clipboard access was blocked by the browser. Please paste with Ctrl+V / Cmd+V.");
  }
});

urlInput.addEventListener("paste", () => {
  setTimeout(() => {
    updateClearVisibility();
    const val = urlInput.value.trim();
    if (/^(https?:\/\/)?(www\.|m\.)?(youtube\.com|youtu\.be)\//i.test(val)) {
      fetchVideoInfo(val);
    }
  }, 50);
});

tabButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    tabButtons.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const target = btn.dataset.tab;
    videoPanel.classList.toggle("hidden", target !== "video");
    audioPanel.classList.toggle("hidden", target !== "audio");
  });
});

function pillClassForHeight(height) {
  if (height >= 1440) return "uhd";
  if (height >= 720) return "hd";
  return "";
}

function renderVideoFormats(formats) {
  videoPanel.innerHTML = "";
  if (!formats.length) {
    videoPanel.innerHTML = `<div class="format-row"><span class="format-sub">No video streams found for this link.</span></div>`;
    return;
  }

  formats.forEach((fmt) => {
    const row = document.createElement("div");
    row.className = "format-row";

    const pillClass = pillClassForHeight(fmt.height);
    const fpsText = fmt.fps >= 50 ? `${fmt.fps}fps` : `${fmt.fps}fps`;

    row.innerHTML = `
      <div class="format-left">
        <span class="res-pill ${pillClass}">${fmt.resolution}</span>
        <div class="format-details">
          <div class="format-title">
            <span>${fmt.badge}</span>
            <span class="tag-mini">MP4</span>
            <span class="tag-mini">${fpsText}</span>
          </div>
          <div class="format-sub">Video + Best Audio merged • Codec: ${fmt.vcodec}</div>
        </div>
      </div>
      <div class="format-right">
        <span class="size-text">${fmt.filesize_text}</span>
        <button type="button" class="dl-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
            <polyline points="7 10 12 15 17 10"/>
            <line x1="12" y1="15" x2="12" y2="3"/>
          </svg>
          <span>Download</span>
        </button>
      </div>
    `;

    row.querySelector(".dl-btn").addEventListener("click", () => {
      startDownload({
        media_type: "video",
        height: fmt.height,
        format_id: fmt.format_id,
        label: `${fmt.resolution} MP4`,
      });
    });

    videoPanel.appendChild(row);
  });
}

function renderAudioFormats(formats) {
  audioPanel.innerHTML = "";
  formats.forEach((fmt) => {
    const row = document.createElement("div");
    row.className = "format-row";
    row.innerHTML = `
      <div class="format-left">
        <span class="res-pill mp3">${fmt.bitrate}k</span>
        <div class="format-details">
          <div class="format-title">
            <span>MP3 • ${fmt.label}</span>
            <span class="tag-mini">${fmt.badge}</span>
          </div>
          <div class="format-sub">High-compatibility MP3 audio</div>
        </div>
      </div>
      <div class="format-right">
        <span class="size-text">${fmt.filesize_text}</span>
        <button type="button" class="dl-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
            <polyline points="7 10 12 15 17 10"/>
            <line x1="12" y1="15" x2="12" y2="3"/>
          </svg>
          <span>Download MP3</span>
        </button>
      </div>
    `;

    row.querySelector(".dl-btn").addEventListener("click", () => {
      startDownload({
        media_type: "audio",
        bitrate: fmt.bitrate,
        label: `MP3 ${fmt.bitrate} kbps`,
      });
    });

    audioPanel.appendChild(row);
  });
}

async function fetchVideoInfo(rawUrl) {
  const url = (rawUrl || urlInput.value).trim();
  if (!url) return;

  hideError();
  resultsSection.classList.add("hidden");
  skeletonSection.classList.remove("hidden");
  fetchBtn.disabled = true;
  fetchBtn.querySelector(".btn-label").textContent = "Loading...";

  try {
    const res = await fetch("/api/info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to fetch video formats.");
    }

    currentVideo = data;
    videoThumb.src = data.thumbnail || "";
    videoDuration.textContent = formatDuration(data.duration);
    videoChannel.textContent = data.channel;
    videoViews.textContent = formatViews(data.view_count);
    videoTitle.textContent = data.title;
    videoCount.textContent = data.video_formats.length;
    audioCount.textContent = data.audio_formats.length;

    renderVideoFormats(data.video_formats);
    renderAudioFormats(data.audio_formats);

    skeletonSection.classList.add("hidden");
    resultsSection.classList.remove("hidden");
    saveHistory(data);
  } catch (err) {
    skeletonSection.classList.add("hidden");
    showError(err.message || "Something went wrong.");
  } finally {
    fetchBtn.disabled = false;
    fetchBtn.querySelector(".btn-label").textContent = "Get Formats";
  }
}

urlForm.addEventListener("submit", (e) => {
  e.preventDefault();
  fetchVideoInfo();
});

quickBestVideo.addEventListener("click", () => {
  if (!currentVideo || !currentVideo.video_formats.length) return;
  const best = currentVideo.video_formats[0];
  startDownload({
    media_type: "video",
    height: best.height,
    format_id: best.format_id,
    label: `${best.resolution} MP4`,
  });
});

quickBestMp3.addEventListener("click", () => {
  if (!currentVideo) return;
  startDownload({
    media_type: "audio",
    bitrate: 320,
    label: "MP3 320 kbps",
  });
});

async function startDownload({ media_type, height, format_id, bitrate, label }) {
  if (!currentVideo) return;

  if (activePollTimer) {
    clearInterval(activePollTimer);
    activePollTimer = null;
  }

  downloadToast.classList.remove("hidden");
  toastTitle.textContent = `${label} — ${currentVideo.title}`;
  toastDetail.textContent = "Starting download...";
  toastProgress.style.width = "4%";

  try {
    const res = await fetch("/api/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: currentVideo.webpage_url,
        media_type,
        height,
        format_id,
        bitrate,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not start download.");

    const jobId = data.job_id;
    activePollTimer = setInterval(async () => {
      try {
        const pRes = await fetch(`/api/progress/${jobId}`);
        const pData = await pRes.json();
        toastProgress.style.width = `${Math.max(4, pData.progress || 0)}%`;
        toastDetail.textContent = pData.detail || pData.status;

        if (pData.status === "ready") {
          clearInterval(activePollTimer);
          activePollTimer = null;
          toastProgress.style.width = "100%";
          toastDetail.textContent = "Download complete! Saving file...";

          const a = document.createElement("a");
          a.href = `/api/file/${jobId}`;
          a.download = pData.filename || "download";
          document.body.appendChild(a);
          a.click();
          a.remove();
        } else if (pData.status === "error") {
          clearInterval(activePollTimer);
          activePollTimer = null;
          toastDetail.textContent = `Error: ${pData.detail}`;
        }
      } catch {
        clearInterval(activePollTimer);
        activePollTimer = null;
        toastDetail.textContent = "Lost connection while tracking download.";
      }
    }, 600);
  } catch (err) {
    toastDetail.textContent = err.message || "Download failed.";
  }
}

toastClose.addEventListener("click", () => {
  downloadToast.classList.add("hidden");
});

function saveHistory(video) {
  try {
    const list = JSON.parse(localStorage.getItem("sv_history") || "[]");
    const filtered = list.filter((item) => item.id !== video.id);
    filtered.unshift({
      id: video.id,
      title: video.title,
      thumbnail: video.thumbnail,
      url: video.webpage_url,
    });
    localStorage.setItem("sv_history", JSON.stringify(filtered.slice(0, 6)));
    renderHistory();
  } catch {
    // ignore storage errors
  }
}

function renderHistory() {
  try {
    const list = JSON.parse(localStorage.getItem("sv_history") || "[]");
    historyList.innerHTML = "";
    historySection.classList.toggle("hidden", list.length === 0);

    list.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "history-item";
      btn.innerHTML = `
        <img src="${item.thumbnail || ""}" alt="" />
        <span>${item.title}</span>
      `;
      btn.addEventListener("click", () => {
        urlInput.value = item.url;
        updateClearVisibility();
        fetchVideoInfo(item.url);
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
      historyList.appendChild(btn);
    });
  } catch {
    // ignore
  }
}

clearHistoryBtn.addEventListener("click", () => {
  localStorage.removeItem("sv_history");
  renderHistory();
});

renderHistory();
