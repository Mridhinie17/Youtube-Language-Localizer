(function (global) {
  "use strict";

  let ytApiReady = false;
  let ytApiCallbacks = [];

  function loadYTApi() {
    if (document.getElementById("yt-iframe-api")) return;
    const tag = document.createElement("script");
    tag.id  = "yt-iframe-api";
    tag.src = "https://www.youtube.com/iframe_api";
    document.head.appendChild(tag);
  }

  global.onYouTubeIframeAPIReady = function () {
    ytApiReady = true;
    ytApiCallbacks.forEach((cb) => cb());
    ytApiCallbacks = [];
  };

  function whenYTReady(cb) {
    if (ytApiReady) cb();
    else ytApiCallbacks.push(cb);
  }

  function init(containerId, apiBase = "") {
    const container = document.getElementById(containerId);
    if (!container) return;
    loadYTApi();
    render(container, apiBase);
  }

  let player = null, captions = [], captionTimer = null, selectedLang = null;

  function render(container, apiBase) {
    container.classList.add("yt-widget");
    container.innerHTML = `
      <div class="yt-search-bar">
        <input id="yt-input" type="text" placeholder="Search any topic…" autocomplete="off" />
        <button id="yt-search-btn">Search</button>
      </div>
      <div id="yt-status" class="yt-status" hidden></div>
      <div id="yt-meta"   class="yt-meta"   hidden></div>
      <div id="yt-lang-overlay" class="yt-overlay" hidden>
        <div class="yt-lang-card">
          <p class="yt-lang-title">Choose subtitle language</p>
          <div class="yt-lang-options">
            <button class="yt-lang-btn" data-lang="en">🇬🇧 English</button>
            <button class="yt-lang-btn" data-lang="hi">🇮🇳 हिंदी</button>
          </div>
        </div>
      </div>
      <div id="yt-player-wrap" class="yt-player-wrap" hidden>
        <div id="yt-iframe-host"></div>
        <div id="yt-caption-box" class="yt-caption-box" hidden></div>
      </div>
    `;

    container.querySelector("#yt-search-btn").addEventListener("click",
      () => doSearch(container, apiBase));
    container.querySelector("#yt-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") doSearch(container, apiBase);
    });
    container.querySelectorAll(".yt-lang-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectedLang = btn.dataset.lang;
        container.querySelector("#yt-lang-overlay").hidden = true;

        const box = container.querySelector("#yt-caption-box");
        box.classList.toggle("yt-hindi", selectedLang === "hi");

        startPlayer(container, apiBase, container._pendingVideoId, container._pendingVideoLang);
      });
    });
  }

  async function doSearch(container, apiBase) {
    const topic = container.querySelector("#yt-input").value.trim();
    if (!topic) return;
    stopPlayer(container);
    setStatus(container, "🔍 Searching YouTube…", false);
    try {
      const res  = await fetch(`${apiBase}/youtube/search?topic=${encodeURIComponent(topic)}`);
      if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
      const data = await res.json();
      showMeta(container, data);
      setStatus(container, "", true);

      container._pendingVideoId   = data.videoId;
      container._pendingVideoLang = data.videoLang || "en";

      container.querySelector("#yt-lang-overlay").hidden = false;
    } catch (err) {
      setStatus(container, `❌ ${err.message}`, false);
    }
  }

  function showMeta(container, data) {
    const meta = container.querySelector("#yt-meta");
    meta.hidden = false;
    meta.innerHTML = `
      <img class="yt-thumb" src="${data.thumbnail}" alt="thumbnail" />
      <div class="yt-meta-info">
        <p class="yt-meta-title">${escHtml(data.title)}</p>
        <p class="yt-meta-channel">${escHtml(data.channelTitle)}</p>
        <div class="yt-meta-stats">
          <span>👁 ${fmt(data.viewCount)}</span>
          <span>👍 ${fmt(data.likeCount)}</span>
          <span>💬 ${fmt(data.commentCount)}</span>
        </div>
      </div>
    `;
  }

  function startPlayer(container, apiBase, videoId, videoLang = "en") {
    container.querySelector("#yt-player-wrap").hidden = false;
    whenYTReady(() => {
      if (player) { player.destroy(); player = null; }
      player = new YT.Player("yt-iframe-host", {
        videoId,
        width: "100%", height: "100%",
        playerVars: { autoplay: 1, rel: 0, modestbranding: 1 },
        events: {
          onReady: (e) => {
            // Fetch captions first, then play
            fetchAndRunCaptions(container, apiBase, videoId, videoLang);
            e.target.playVideo();
          },
          onStateChange: (e) => {
            if (e.data === YT.PlayerState.PLAYING) {
              // Start loop only when video is actually playing
              startCaptionLoop(container);
            }
            if (e.data === YT.PlayerState.PAUSED ||
                e.data === YT.PlayerState.ENDED) {
              stopCaptionLoop();
              container.querySelector("#yt-caption-box").hidden = true;
            }
          },
        },
      });
    });
  }

  function stopPlayer(container) {
    stopCaptionLoop();
    if (player) { try { player.destroy(); } catch (_) {} player = null; }
    captions = [];
    container.querySelector("#yt-player-wrap").hidden  = true;
    container.querySelector("#yt-caption-box").hidden  = true;
    container.querySelector("#yt-meta").hidden         = true;
  }

  async function fetchAndRunCaptions(container, apiBase, videoId, videoLang = "en") {
    try {
      setStatus(container, "⏳ Loading captions…", false);

      const url = `${apiBase}/youtube/transcript`
        + `?video_id=${videoId}`
        + `&lang=${selectedLang}`
        + `&video_lang=${videoLang}`;

      const res = await fetch(url);

      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        setStatus(container, `⚠️ Captions unavailable: ${err.detail}`, false);
        captions = [];
        return;
      }

      const data = await res.json();
      captions = data.captions || [];

      const sourceLabels = {
        "yt_native_en":        "✅ YouTube captions (English)",
        "yt_native_hi":        "✅ YouTube captions (हिंदी)",
        "translated_en_to_hi": "✅ Translated English → हिंदी",
        "translated_hi_to_en": "✅ Translated हिंदी → English",
        "translated_any":      "✅ Auto-translated captions",
        "ytdlp_vtt":           "✅ YouTube auto-generated captions",
        "whisper_groq":        "🎙️ AI-generated from audio (Whisper)",
      };

      const label = sourceLabels[data.source] || "✅ Captions loaded";
      setStatus(container, label, false);
      setTimeout(() => setStatus(container, "", true), 4000);

      if (captions.length === 0) {
        setStatus(container, "⚠️ No captions found for this video.", false);
        return;
      }

      console.log(`Captions ready: ${captions.length} segments from [${data.source}]`);
      // Don't start loop here — onStateChange PLAYING will trigger it

    } catch (err) {
      setStatus(container, `⚠️ Caption fetch error: ${err.message}`, false);
      captions = [];
    }
  }

  function startCaptionLoop(container) {
    stopCaptionLoop();
    const box = container.querySelector("#yt-caption-box");

    captionTimer = setInterval(() => {
      if (!player || typeof player.getCurrentTime !== "function") return;
      if (!captions || captions.length === 0) return;

      const t   = player.getCurrentTime();
      const cap = captions.find((c) => t >= c.start && t < c.start + c.duration);

      if (cap) {
        box.textContent = cap.text;
        box.hidden      = false;
      } else {
        box.hidden = true;
      }
    }, 200);
  }

  function stopCaptionLoop() {
    if (captionTimer) { clearInterval(captionTimer); captionTimer = null; }
  }

  function setStatus(container, msg, hide) {
    const el       = container.querySelector("#yt-status");
    el.hidden      = hide || !msg;
    el.textContent = msg;
  }

  function fmt(n) {
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
    if (n >= 1_000)     return (n / 1_000).toFixed(1) + "K";
    return String(n);
  }

  function escHtml(s) {
    return s.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  }

  global.YouTubeWidget = { init };
})(window);