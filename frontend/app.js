const videoInput = document.getElementById("video-input");
const fileNameEl = document.getElementById("file-name");
const videoPlayer = document.getElementById("video-player");
const playerPlaceholder = document.getElementById("player-placeholder");

const sourceLangSelect = document.getElementById("source-lang");
const targetLangSelect = document.getElementById("target-lang");
const modelSizeSelect = document.getElementById("model-size");
const swapLangBtn = document.getElementById("swap-lang-btn");
const transcribeBtn = document.getElementById("transcribe-btn");
const langWarningEl = document.getElementById("lang-warning");
const durationWarningEl = document.getElementById("duration-warning");

const progressPanelEl = document.getElementById("progress-panel");
const progressStepEl = document.getElementById("progress-step");
const progressPercentEl = document.getElementById("progress-percent");
const progressBarRoleEl = document.getElementById("progress-bar-role");
const progressFillEl = document.getElementById("progress-fill");

const transcribeStatusEl = document.getElementById("transcribe-status");
const transcribeSpinnerEl = document.getElementById("transcribe-spinner");
const transcribeStatusTextEl = document.getElementById("transcribe-status-text");

const subtitleBoxEl = document.getElementById("subtitle-box");
const subtitlePairEl = document.getElementById("subtitle-pair");
const subtitleSourceEl = document.getElementById("subtitle-source");
const subtitleTargetEl = document.getElementById("subtitle-target");
const repeatSentenceBtn = document.getElementById("repeat-sentence-btn");

const wordPopupEl = document.getElementById("word-popup");
const wordPopupWordEl = document.getElementById("word-popup-word");
const wordPopupTranslationEl = document.getElementById("word-popup-translation");
const wordPopupCloseBtn = document.getElementById("word-popup-close");

const healthBadge = document.getElementById("health-badge");
const healthText = document.getElementById("health-text");

const MAX_VIDEO_DURATION_SECONDS = 1800; // 30 dakika
const POLL_INTERVAL_MS = 1000;

let currentVideoUrl = null;
let selectedFile = null;
let isVideoTooLong = false;
let subtitleSegments = [];
let lastRenderedIndex = -2;
let lastKnownSegmentIndex = -1;
let isTranscribing = false;
let pollTimerId = null;
let activeJobId = null;

let repeatStopTime = null;
let ignoreNextSeekEvent = false;
let ignoreNextPlayEvent = false;
let repeatRafId = null;

let selectedWordEl = null;
let wordRequestSeq = 0;
const wordTranslationCache = new Map();

function setHealthState(state, message) {
  healthBadge.className = `health-badge status-${state}`;
  healthText.textContent = message;
}

async function checkHealth() {
  setHealthState("loading", "Kontrol ediliyor...");

  try {
    const response = await fetch("/api/health", { cache: "no-store" });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }

    const data = await response.json();
    if (data.status === "ok") {
      setHealthState("ok", data.message || "Bağlantı hazır");
    } else {
      setHealthState("error", "Sunucu yanıtı geçersiz");
    }
  } catch (error) {
    setHealthState("error", "Bağlantı yok");
  }
}

function setTranscribeStatus(type, message, showSpinner = false) {
  if (!type) {
    transcribeStatusEl.hidden = true;
    transcribeSpinnerEl.hidden = true;
    transcribeStatusTextEl.textContent = "";
    return;
  }

  transcribeStatusEl.className = `banner banner-${type}`;
  transcribeStatusTextEl.textContent = message;
  transcribeSpinnerEl.hidden = !showSpinner;
  transcribeStatusEl.hidden = false;
}

function formatDuration(seconds) {
  const totalSeconds = Math.floor(seconds);
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${mins} dk ${String(secs).padStart(2, "0")} sn`;
}

function setProgressPanel(visible, progress = 0, stepText = "") {
  if (!visible) {
    progressPanelEl.hidden = true;
    progressFillEl.style.width = "0%";
    progressPercentEl.textContent = "0%";
    progressBarRoleEl.setAttribute("aria-valuenow", "0");
    progressStepEl.textContent = "";
    return;
  }

  const clamped = Math.max(0, Math.min(100, Math.round(progress)));
  progressPanelEl.hidden = false;
  progressFillEl.style.width = `${clamped}%`;
  progressPercentEl.textContent = `${clamped}%`;
  progressBarRoleEl.setAttribute("aria-valuenow", String(clamped));
  progressStepEl.textContent = stepText || "İşlem devam ediyor...";
}

function stopStatusPolling() {
  if (pollTimerId !== null) {
    clearTimeout(pollTimerId);
    pollTimerId = null;
  }
  activeJobId = null;
}

function setControlsBusy(busy) {
  isTranscribing = busy;
  transcribeBtn.disabled = busy || !selectedFile || isVideoTooLong;
  transcribeBtn.textContent = busy ? "İşleniyor..." : "Altyazı Oluştur";
  sourceLangSelect.disabled = busy;
  targetLangSelect.disabled = busy;
  modelSizeSelect.disabled = busy;
  swapLangBtn.disabled = busy;
  videoInput.disabled = busy;
  updateRepeatButtonState();
}

function getSelectedLabel(selectEl) {
  const option = selectEl.options[selectEl.selectedIndex];
  return option ? option.textContent : selectEl.value;
}

function updateLanguageState() {
  const isSame = sourceLangSelect.value === targetLangSelect.value;
  langWarningEl.hidden = !isSame;

  if (!isSame && transcribeStatusEl.classList.contains("banner-warning")) {
    setTranscribeStatus(null, "");
  }

  const sourceLabel = getSelectedLabel(sourceLangSelect);
  const targetLabel = getSelectedLabel(targetLangSelect);
  subtitlePairEl.textContent = `${sourceLabel} → ${targetLabel}`;
}

function handleSwapLanguages() {
  if (isTranscribing) {
    return;
  }
  const previousSource = sourceLangSelect.value;
  sourceLangSelect.value = targetLangSelect.value;
  targetLangSelect.value = previousSource;
  updateLanguageState();
}

function cleanWordToken(rawWord) {
  return (rawWord || "")
    .trim()
    .replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "")
    .trim();
}

function closeWordPopup() {
  wordRequestSeq += 1;
  wordPopupEl.hidden = true;
  if (selectedWordEl) {
    selectedWordEl.classList.remove("is-selected");
    selectedWordEl = null;
  }
}

function positionWordPopup(wordEl) {
  if (!wordEl || !subtitleBoxEl) {
    return;
  }

  const boxRect = subtitleBoxEl.getBoundingClientRect();
  const wordRect = wordEl.getBoundingClientRect();
  const popupWidth = wordPopupEl.offsetWidth || 240;

  const wordCenterX = wordRect.left - boxRect.left + wordRect.width / 2;
  const minCenterX = popupWidth / 2 + 12;
  const maxCenterX = Math.max(minCenterX, boxRect.width - popupWidth / 2 - 12);
  const clampedCenterX = Math.min(Math.max(wordCenterX, minCenterX), maxCenterX);

  wordPopupEl.style.left = `${clampedCenterX}px`;
}

function showWordPopup(wordEl, displayWord, message, state = "ready") {
  if (selectedWordEl && selectedWordEl !== wordEl) {
    selectedWordEl.classList.remove("is-selected");
  }
  selectedWordEl = wordEl;
  if (selectedWordEl) {
    selectedWordEl.classList.add("is-selected");
  }

  wordPopupWordEl.textContent = displayWord;
  wordPopupTranslationEl.textContent = message;
  wordPopupTranslationEl.className = "word-popup-translation";
  if (state === "loading") {
    wordPopupTranslationEl.classList.add("is-loading");
  } else if (state === "error") {
    wordPopupTranslationEl.classList.add("is-error");
  }

  wordPopupEl.hidden = false;
  positionWordPopup(wordEl);
}

async function handleWordClick(wordEl) {
  const rawWord = wordEl.dataset.rawWord || wordEl.textContent || "";
  const cleanedWord = cleanWordToken(rawWord);
  if (!cleanedWord) {
    return;
  }

  // Kelimeye tıklandığında videoyu otomatik duraklat ve tek-cümle kilidini kaldır
  clearRepeatLock();
  if (!videoPlayer.paused) {
    videoPlayer.pause();
  }

  const sourceLang = sourceLangSelect.value;
  const targetLang = targetLangSelect.value;

  if (sourceLang === targetLang) {
    showWordPopup(
      wordEl,
      cleanedWord,
      "Çeviri için kaynak ve hedef dil farklı olmalıdır.",
      "error"
    );
    return;
  }

  const cacheKey = `${sourceLang}:${targetLang}:${cleanedWord.toLowerCase()}`;
  if (wordTranslationCache.has(cacheKey)) {
    showWordPopup(wordEl, cleanedWord, wordTranslationCache.get(cacheKey), "ready");
    return;
  }

  const requestId = ++wordRequestSeq;
  showWordPopup(wordEl, cleanedWord, "Çevriliyor...", "loading");

  try {
    const response = await fetch("/api/translate-word", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        word: cleanedWord,
        source_lang: sourceLang,
        target_lang: targetLang,
      }),
    });

    let data = null;
    try {
      data = await response.json();
    } catch (parseErr) {
      data = null;
    }

    if (requestId !== wordRequestSeq) {
      return;
    }

    if (!response.ok) {
      const errMsg =
        (data && data.detail) || `Kelime çevrilemedi (HTTP ${response.status}).`;
      throw new Error(errMsg);
    }

    const displayWord = (data && data.word) || cleanedWord;
    const translated = (data && data.translation) || "Çeviri bulunamadı.";
    wordTranslationCache.set(cacheKey, translated);
    showWordPopup(wordEl, displayWord, translated, "ready");
  } catch (error) {
    if (requestId !== wordRequestSeq) {
      return;
    }
    showWordPopup(
      wordEl,
      cleanedWord,
      error.message || "Kelime çevrilirken hata oluştu.",
      "error"
    );
  }
}

function renderSourceSentence(text) {
  subtitleSourceEl.textContent = "";
  const content = (text || "").trim();
  if (!content) {
    return;
  }

  const fragment = document.createDocumentFragment();
  const tokens = content.split(/(\s+)/);

  tokens.forEach((token) => {
    if (!token) {
      return;
    }
    if (/^\s+$/.test(token)) {
      fragment.appendChild(document.createTextNode(token));
      return;
    }

    const cleaned = cleanWordToken(token);
    if (!cleaned) {
      fragment.appendChild(document.createTextNode(token));
      return;
    }

    const span = document.createElement("span");
    span.className = "subtitle-word";
    span.textContent = token;
    span.dataset.rawWord = token;
    span.setAttribute("role", "button");
    span.setAttribute("tabindex", "0");
    span.title = "Anlamını görmek için tıklayın";
    fragment.appendChild(span);
  });

  subtitleSourceEl.appendChild(fragment);
}

function stopRepeatMonitor() {
  if (repeatRafId !== null) {
    cancelAnimationFrame(repeatRafId);
    repeatRafId = null;
  }
}

function clearRepeatLock() {
  repeatStopTime = null;
  ignoreNextSeekEvent = false;
  ignoreNextPlayEvent = false;
  stopRepeatMonitor();
  repeatSentenceBtn.classList.remove("is-repeating");
}

function checkRepeatBoundary() {
  if (repeatStopTime === null) {
    stopRepeatMonitor();
    return;
  }

  if (videoPlayer.currentTime >= repeatStopTime) {
    const targetEnd = repeatStopTime;
    clearRepeatLock();
    videoPlayer.pause();
    if (Math.abs(videoPlayer.currentTime - targetEnd) > 0.08) {
      videoPlayer.currentTime = targetEnd;
    }
    return;
  }

  if (!videoPlayer.paused && !videoPlayer.ended) {
    repeatRafId = requestAnimationFrame(checkRepeatBoundary);
  } else {
    stopRepeatMonitor();
  }
}

function getRepeatableSegmentIndex() {
  if (subtitleSegments.length === 0) {
    return -1;
  }
  const activeIndex = findActiveSegmentIndex(videoPlayer.currentTime);
  if (activeIndex >= 0) {
    return activeIndex;
  }
  if (
    lastKnownSegmentIndex >= 0 &&
    lastKnownSegmentIndex < subtitleSegments.length
  ) {
    return lastKnownSegmentIndex;
  }
  return -1;
}

function updateRepeatButtonState() {
  const canRepeat = !isTranscribing && getRepeatableSegmentIndex() >= 0;
  repeatSentenceBtn.disabled = !canRepeat;
}

function repeatCurrentSentence() {
  if (isTranscribing || subtitleSegments.length === 0) {
    return;
  }

  const segIndex = getRepeatableSegmentIndex();
  if (segIndex < 0) {
    return;
  }

  const segment = subtitleSegments[segIndex];
  closeWordPopup();
  stopRepeatMonitor();

  lastKnownSegmentIndex = segIndex;
  const willFireSeek = Math.abs(videoPlayer.currentTime - segment.start) > 0.01;
  const willFirePlay = videoPlayer.paused;

  ignoreNextSeekEvent = willFireSeek;
  ignoreNextPlayEvent = willFirePlay;
  repeatStopTime = segment.end;
  repeatSentenceBtn.classList.add("is-repeating");

  if (willFireSeek) {
    videoPlayer.currentTime = segment.start;
  }
  updateActiveSubtitle();

  const playPromise = videoPlayer.play();
  if (playPromise && typeof playPromise.then === "function") {
    playPromise
      .then(() => {
        if (repeatStopTime !== null) {
          repeatRafId = requestAnimationFrame(checkRepeatBoundary);
        }
      })
      .catch(() => {
        clearRepeatLock();
      });
  } else {
    repeatRafId = requestAnimationFrame(checkRepeatBoundary);
  }
}

function resetSubtitles(
  sourceMessage,
  targetMessage = "Çeviri satırı burada görünecek"
) {
  clearRepeatLock();
  closeWordPopup();
  subtitleSegments = [];
  lastRenderedIndex = -2;
  lastKnownSegmentIndex = -1;
  subtitleSourceEl.textContent = sourceMessage;
  subtitleSourceEl.classList.add("subtitle-placeholder");
  subtitleTargetEl.textContent = targetMessage;
  subtitleTargetEl.classList.add("subtitle-placeholder");
  updateRepeatButtonState();
}

function findActiveSegmentIndex(currentTime) {
  for (let i = 0; i < subtitleSegments.length; i += 1) {
    const seg = subtitleSegments[i];
    if (currentTime >= seg.start && currentTime <= seg.end) {
      return i;
    }
  }
  return -1;
}

function updateActiveSubtitle() {
  if (subtitleSegments.length === 0) {
    return;
  }

  if (repeatStopTime !== null && videoPlayer.currentTime >= repeatStopTime) {
    checkRepeatBoundary();
  }

  const activeIndex = findActiveSegmentIndex(videoPlayer.currentTime);
  if (activeIndex >= 0) {
    lastKnownSegmentIndex = activeIndex;
  }
  updateRepeatButtonState();

  if (activeIndex === lastRenderedIndex) {
    return;
  }
  lastRenderedIndex = activeIndex;
  closeWordPopup();

  subtitleSourceEl.classList.remove("subtitle-placeholder");
  subtitleTargetEl.classList.remove("subtitle-placeholder");

  if (activeIndex >= 0) {
    const activeSegment = subtitleSegments[activeIndex];
    renderSourceSentence(activeSegment.text || "");
    subtitleTargetEl.textContent = activeSegment.translation || "";
  } else {
    subtitleSourceEl.textContent = "";
    subtitleTargetEl.textContent = "";
  }
}

function handleVideoMetadataLoaded() {
  const duration = videoPlayer.duration;
  if (Number.isFinite(duration) && duration > MAX_VIDEO_DURATION_SECONDS) {
    isVideoTooLong = true;
    durationWarningEl.textContent = `Seçilen video ${formatDuration(
      duration
    )} uzunluğunda. En fazla 30 dakikalık videolar işlenebilir.`;
    durationWarningEl.hidden = false;
    setControlsBusy(isTranscribing);
  } else {
    isVideoTooLong = false;
    durationWarningEl.hidden = true;
    setControlsBusy(isTranscribing);
  }
}

function handleVideoSelect(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) {
    return;
  }

  stopStatusPolling();
  setProgressPanel(false);

  if (currentVideoUrl) {
    URL.revokeObjectURL(currentVideoUrl);
  }

  selectedFile = file;
  isVideoTooLong = false;
  durationWarningEl.hidden = true;

  currentVideoUrl = URL.createObjectURL(file);
  videoPlayer.src = currentVideoUrl;
  videoPlayer.hidden = false;
  playerPlaceholder.hidden = true;
  videoPlayer.load();

  fileNameEl.textContent = file.name;
  fileNameEl.classList.remove("file-name-empty");
  fileNameEl.title = file.name;

  setControlsBusy(false);
  setTranscribeStatus(null, "");
  resetSubtitles(
    'Çift altyazı çıkarmak için "Altyazı Oluştur" butonuna basın',
    "Çeviri satırı burada görünecek"
  );
}

async function pollJobStatus(jobId) {
  if (activeJobId !== jobId) {
    return;
  }

  try {
    const response = await fetch(`/api/status/${encodeURIComponent(jobId)}`, {
      cache: "no-store",
    });

    let data = null;
    try {
      data = await response.json();
    } catch (parseErr) {
      data = null;
    }

    if (activeJobId !== jobId) {
      return;
    }

    if (!response.ok) {
      const errorMessage =
        (data && data.detail) ||
        `İşlem durumu sorgulanamadı (HTTP ${response.status}).`;
      throw new Error(errorMessage);
    }

    const status = data && data.status;
    const progress = typeof data?.progress === "number" ? data.progress : 0;
    const step = (data && data.step) || "İşleniyor...";

    setProgressPanel(true, progress, step);

    if (status === "done") {
      stopStatusPolling();
      const receivedSegments = Array.isArray(data && data.segments)
        ? data.segments
        : [];

      subtitleSegments = receivedSegments;
      lastRenderedIndex = -2;
      lastKnownSegmentIndex = subtitleSegments.length > 0 ? 0 : -1;

      setProgressPanel(false);
      if (subtitleSegments.length > 0) {
        setTranscribeStatus(
          "ok",
          `Çift altyazı hazır (${subtitleSegments.length} cümle/segment).`
        );
        updateActiveSubtitle();
      } else {
        resetSubtitles("Videoda konuşma tespit edilemedi.", "");
        setTranscribeStatus("warning", "Videoda konuşma tespit edilemedi.");
      }
      setControlsBusy(false);
      return;
    }

    if (status === "error") {
      stopStatusPolling();
      setProgressPanel(false);
      setTranscribeStatus(
        "error",
        (data && data.error) || "Altyazı ve çeviri çıkarılırken bir hata oluştu."
      );
      setControlsBusy(false);
      return;
    }

    pollTimerId = setTimeout(() => {
      pollJobStatus(jobId);
    }, POLL_INTERVAL_MS);
  } catch (error) {
    if (activeJobId !== jobId) {
      return;
    }
    stopStatusPolling();
    setProgressPanel(false);
    setTranscribeStatus(
      "error",
      error.message || "İşlem durumu alınırken bağlantı hatası oluştu."
    );
    setControlsBusy(false);
  }
}

async function handleTranscribe() {
  if (!selectedFile || isTranscribing || isVideoTooLong) {
    return;
  }

  if (sourceLangSelect.value === targetLangSelect.value) {
    langWarningEl.hidden = false;
    setTranscribeStatus(
      "warning",
      "Kaynak ve hedef dil aynı olamaz. İşlemi başlatmadan önce farklı diller seçin."
    );
    return;
  }

  clearRepeatLock();
  closeWordPopup();
  stopStatusPolling();
  setTranscribeStatus(null, "");
  setControlsBusy(true);
  setProgressPanel(true, 5, "Video arka uca aktarılıyor...");

  try {
    const formData = new FormData();
    formData.append("video", selectedFile);
    formData.append("source_lang", sourceLangSelect.value);
    formData.append("target_lang", targetLangSelect.value);
    formData.append("model_size", modelSizeSelect.value);

    const response = await fetch("/api/transcribe", {
      method: "POST",
      body: formData,
    });

    let data = null;
    try {
      data = await response.json();
    } catch (parseErr) {
      data = null;
    }

    if (!response.ok) {
      const errorMessage =
        (data && data.detail) ||
        `Altyazı işlemi başlatılamadı (HTTP ${response.status}).`;
      throw new Error(errorMessage);
    }

    const jobId = data && data.job_id;
    if (!jobId) {
      throw new Error("Sunucudan geçerli işlem kimliği (job_id) alınamadı.");
    }

    activeJobId = jobId;
    setProgressPanel(true, 10, "Video süresi kontrol ediliyor...");
    pollJobStatus(jobId);
  } catch (error) {
    stopStatusPolling();
    setProgressPanel(false);
    setTranscribeStatus(
      "error",
      error.message || "Altyazı ve çeviri çıkarılırken bir hata oluştu."
    );
    setControlsBusy(false);
  }
}

subtitleSourceEl.addEventListener("click", (event) => {
  const wordEl = event.target.closest(".subtitle-word");
  if (!wordEl) {
    return;
  }
  event.stopPropagation();
  handleWordClick(wordEl);
});

subtitleSourceEl.addEventListener("keydown", (event) => {
  const wordEl = event.target.closest(".subtitle-word");
  if (!wordEl) {
    return;
  }
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    event.stopPropagation();
    handleWordClick(wordEl);
  }
});

wordPopupCloseBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  closeWordPopup();
});

document.addEventListener("click", (event) => {
  if (wordPopupEl.hidden) {
    return;
  }
  if (wordPopupEl.contains(event.target)) {
    return;
  }
  if (event.target.closest && event.target.closest(".subtitle-word")) {
    return;
  }
  closeWordPopup();
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !wordPopupEl.hidden) {
    closeWordPopup();
    return;
  }

  if (event.ctrlKey || event.metaKey || event.altKey) {
    return;
  }

  const target = event.target;
  if (
    target &&
    (target.tagName === "INPUT" ||
      target.tagName === "TEXTAREA" ||
      target.tagName === "SELECT" ||
      target.isContentEditable)
  ) {
    return;
  }

  if (event.code === "KeyR" || event.key === "r" || event.key === "R") {
    if (!repeatSentenceBtn.disabled) {
      event.preventDefault();
      repeatCurrentSentence();
    }
  }
});

videoPlayer.addEventListener("play", () => {
  closeWordPopup();
  if (ignoreNextPlayEvent) {
    ignoreNextPlayEvent = false;
    return;
  }
  if (repeatStopTime !== null) {
    clearRepeatLock();
  }
});

videoPlayer.addEventListener("seeking", () => {
  if (ignoreNextSeekEvent) {
    ignoreNextSeekEvent = false;
    return;
  }
  if (repeatStopTime !== null) {
    clearRepeatLock();
  }
});

videoPlayer.addEventListener("ended", () => {
  clearRepeatLock();
});

videoInput.addEventListener("change", handleVideoSelect);
videoPlayer.addEventListener("loadedmetadata", handleVideoMetadataLoaded);
sourceLangSelect.addEventListener("change", updateLanguageState);
targetLangSelect.addEventListener("change", updateLanguageState);
swapLangBtn.addEventListener("click", handleSwapLanguages);
transcribeBtn.addEventListener("click", handleTranscribe);
repeatSentenceBtn.addEventListener("click", repeatCurrentSentence);
videoPlayer.addEventListener("timeupdate", updateActiveSubtitle);
videoPlayer.addEventListener("seeked", updateActiveSubtitle);
healthBadge.addEventListener("click", checkHealth);

window.addEventListener("resize", () => {
  if (!wordPopupEl.hidden && selectedWordEl) {
    positionWordPopup(selectedWordEl);
  }
});

window.addEventListener("beforeunload", () => {
  stopStatusPolling();
  if (currentVideoUrl) {
    URL.revokeObjectURL(currentVideoUrl);
  }
});

document.addEventListener("DOMContentLoaded", () => {
  updateLanguageState();
  checkHealth();
});
