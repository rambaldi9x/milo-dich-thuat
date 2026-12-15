(() => {
  const SESSION_KEY = "milo_teleweb_session_id";
  const THEME_KEY = "milo_teleweb_theme";

  function getSessionId() {
    let sid = localStorage.getItem(SESSION_KEY);
    if (!sid) {
      sid = "tw_" + Math.random().toString(36).slice(2, 10);
      localStorage.setItem(SESSION_KEY, sid);
    }
    return sid;
  }

  const sessionId = getSessionId();
  const tgWebApp = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  const tgInitData = tgWebApp && typeof tgWebApp.initData === "string" ? tgWebApp.initData : "";

  const messagesViewport = document.getElementById("messagesViewport");
  const messagesList = document.getElementById("messagesList");
  const typingIndicator = document.getElementById("typingIndicator");
  const messageInput = document.getElementById("messageInput");
  const sendBtn = document.getElementById("sendBtn");
  const targetAutoBtn = document.getElementById("targetAutoBtn");
  const targetLangPills = document.getElementById("targetLangPills");
  const modeSelect = document.getElementById("modeSelect");
  const autoAudioToggle = document.getElementById("autoAudioToggle");
  const audioAutoLangBtn = document.getElementById("audioAutoLangBtn");
  const audioLangPills = document.getElementById("audioLangPills");
  const audioVoiceSelect = document.getElementById("audioVoiceSelect");
  const audioRateSelect = document.getElementById("audioRateSelect");
  const showNotesToggle = document.getElementById("showNotesToggle");
  const engineStatusCard = document.getElementById("engineStatusCard");
  const headerAvatar = document.getElementById("headerAvatar");
  const headerTitle = document.getElementById("headerTitle");
  const headerStatus = document.getElementById("headerStatus");
  const sidebarPreviewAi = document.getElementById("sidebarPreviewAi");
  const sidebarPreviewBasic = document.getElementById("sidebarPreviewBasic");
  const miniAppChip = document.getElementById("miniAppChip");
  const brandSubtitle = document.getElementById("brandSubtitle");
  const themeToggleBtn = document.getElementById("themeToggleBtn");
  const sidebar = document.getElementById("sidebar");
  const sidebarBackdrop = document.getElementById("sidebarBackdrop");
  const sidebarToggleBtn = document.getElementById("sidebarToggleBtn");
  const sidebarCloseBtn = document.getElementById("sidebarCloseBtn");
  const statusBtn = document.getElementById("statusBtn");
  const clearChatBtn = document.getElementById("clearChatBtn");
  const globalAudio = document.getElementById("globalAudio");

  let audioQueue = [];
  let isPlayingQueue = false;
  let activeThreadEngine = "ai";
  const engineThreads = { ai: null, basic: null };
  let verifiedTelegramUser = null;
  let currentPrefs = {
    target_lang: "auto",
    target_langs: ["vi", "en", "zh-CN"],
    mode: "both",
    auto_audio: false,
    show_notes: true,
    audio_lang_mode: "auto",
    audio_langs: ["vi", "en", "zh-CN"],
    audio_voice: "female",
    audio_rate: "normal",
    bot_engine: "ai",
  };

  function apiFetch(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (tgInitData) {
      headers["X-Telegram-Init-Data"] = tgInitData;
    }
    return fetch(url, { ...options, headers });
  }

  function setSidebarOpen(open) {
    if (!sidebar) return;
    sidebar.classList.toggle("open", open);
    if (sidebarBackdrop) {
      sidebarBackdrop.classList.toggle("hidden", !open);
    }
  }

  function applyTheme(theme, persist = true) {
    document.documentElement.setAttribute("data-theme", theme);
    themeToggleBtn.textContent = theme === "dark" ? "☀️" : "🌙";
    if (persist) {
      localStorage.setItem(THEME_KEY, theme);
    }
  }

  if (tgWebApp) {
    try {
      tgWebApp.ready();
      tgWebApp.expand();
      if (tgInitData && miniAppChip) {
        miniAppChip.classList.remove("hidden");
      }
      if (!localStorage.getItem(THEME_KEY) && tgWebApp.colorScheme) {
        applyTheme(tgWebApp.colorScheme === "dark" ? "dark" : "light", false);
      }
      if (typeof tgWebApp.onEvent === "function") {
        tgWebApp.onEvent("themeChanged", () => {
          if (!localStorage.getItem(THEME_KEY) && tgWebApp.colorScheme) {
            applyTheme(tgWebApp.colorScheme === "dark" ? "dark" : "light", false);
          }
        });
      }
    } catch (_) {}
  }

  const savedTheme = localStorage.getItem(THEME_KEY);
  if (savedTheme) {
    applyTheme(savedTheme, false);
  } else if (!tgWebApp || !tgWebApp.colorScheme) {
    applyTheme("light", false);
  }

  themeToggleBtn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next, true);
  });

  if (sidebarToggleBtn) {
    sidebarToggleBtn.addEventListener("click", () => {
      setSidebarOpen(!sidebar.classList.contains("open"));
    });
  }
  if (sidebarCloseBtn) {
    sidebarCloseBtn.addEventListener("click", () => setSidebarOpen(false));
  }
  if (sidebarBackdrop) {
    sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));
  }

  function nowTime() {
    const d = new Date();
    return d.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
  }

  function scrollToBottom() {
    messagesViewport.scrollTop = messagesViewport.scrollHeight;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function appendRowToEngine(row, targetEngine) {
    const engine = targetEngine || activeThreadEngine;
    if (engine === activeThreadEngine) {
      messagesList.appendChild(row);
      scrollToBottom();
      return;
    }
    if (!Array.isArray(engineThreads[engine])) {
      engineThreads[engine] = [];
    }
    engineThreads[engine].push(row);
  }

  function appendUserBubble(text, targetEngine) {
    const row = document.createElement("div");
    row.className = "msg-row out";
    row.innerHTML = `
      <div class="bubble">
        <div>${escapeHtml(text).replace(/\n/g, "<br>")}</div>
        <div class="bubble-meta"><span>${nowTime()}</span><span>✓✓</span></div>
      </div>
    `;
    appendRowToEngine(row, targetEngine);
  }

  function playNextInQueue() {
    if (isPlayingQueue || audioQueue.length === 0) return;
    const item = audioQueue.shift();
    isPlayingQueue = true;
    globalAudio.src = item.url;
    globalAudio.play().catch(() => {
      isPlayingQueue = false;
      playNextInQueue();
    });
  }

  globalAudio.addEventListener("ended", () => {
    isPlayingQueue = false;
    playNextInQueue();
  });
  globalAudio.addEventListener("error", () => {
    isPlayingQueue = false;
    playNextInQueue();
  });

  function playSingleAudio(url, containerEl, label) {
    audioQueue = [];
    isPlayingQueue = false;
    globalAudio.pause();
    globalAudio.src = url;
    globalAudio.play().catch(() => {});

    if (containerEl) {
      let bar = containerEl.querySelector(".audio-player-bar");
      if (!bar) {
        bar = document.createElement("div");
        bar.className = "audio-player-bar";
        containerEl.appendChild(bar);
      }
      bar.innerHTML = `<span>🔊 ${escapeHtml(label)}</span><audio controls autoplay src="${escapeHtml(url)}"></audio>`;
      scrollToBottom();
    }
  }

  function formatTargetSummary(prefs) {
    if (prefs.target_lang === "auto") return "🌐 Tự động";
    const names = { vi: "🇻🇳 Việt", en: "🇺🇸 Anh", "zh-CN": "🇨🇳 Trung" };
    const list = Array.isArray(prefs.target_langs) ? prefs.target_langs : [];
    if (list.length === 3) return "🌍 Tất cả";
    return list.map((c) => names[c] || c).join(" + ") || "🌐 Tự động";
  }

  function syncPrefsUI(statusData) {
    if (!statusData || !statusData.prefs) return;
    const prefs = statusData.prefs;
    currentPrefs = { ...currentPrefs, ...prefs };
    const isTargetAuto = prefs.target_lang === "auto";
    if (targetAutoBtn) {
      targetAutoBtn.classList.toggle("active", isTargetAuto);
    }
    if (targetLangPills) {
      const selectedTargets = Array.isArray(prefs.target_langs) ? prefs.target_langs : [];
      targetLangPills.querySelectorAll(".audio-pill").forEach((pill) => {
        const code = pill.getAttribute("data-lang");
        pill.classList.toggle("active", !isTargetAuto && selectedTargets.includes(code));
      });
    }
    modeSelect.value = prefs.mode;
    autoAudioToggle.checked = Boolean(prefs.auto_audio);
    if (showNotesToggle && typeof prefs.show_notes === "boolean") {
      showNotesToggle.checked = Boolean(prefs.show_notes);
    }
    if (audioVoiceSelect && prefs.audio_voice) {
      audioVoiceSelect.value = prefs.audio_voice;
    }
    if (audioRateSelect && prefs.audio_rate) {
      audioRateSelect.value = prefs.audio_rate;
    }
    const isAudioAuto = (prefs.audio_lang_mode || "auto") === "auto";
    if (audioAutoLangBtn) {
      audioAutoLangBtn.classList.toggle("active", isAudioAuto);
    }
    if (audioLangPills && Array.isArray(prefs.audio_langs)) {
      audioLangPills.querySelectorAll(".audio-pill").forEach((pill) => {
        const code = pill.getAttribute("data-lang");
        pill.classList.toggle("active", !isAudioAuto && prefs.audio_langs.includes(code));
      });
    }

    if (statusData.telegram_user) {
      verifiedTelegramUser = statusData.telegram_user;
      if (miniAppChip) miniAppChip.classList.remove("hidden");
      if (brandSubtitle) {
        brandSubtitle.textContent = `Mini App • ${statusData.telegram_user.display_name || "Telegram"}`;
      }
    }

    const activeEngine = currentPrefs.bot_engine === "basic" ? "basic" : "ai";
    document.querySelectorAll("[data-bot-engine]").forEach((el) => {
      el.classList.toggle("active", el.getAttribute("data-bot-engine") === activeEngine);
    });
    if (headerAvatar) {
      headerAvatar.textContent = activeEngine === "basic" ? "⚡" : "🤖";
      headerAvatar.classList.toggle("avatar-bot", activeEngine === "ai");
      headerAvatar.classList.toggle("avatar-basic", activeEngine === "basic");
    }
    if (headerTitle) {
      headerTitle.textContent = activeEngine === "basic" ? "Milo Basic" : "Milo AI";
    }

    if (typeof statusData.has_ai === "boolean") {
      const aiLabel = statusData.has_ai
        ? `🤖 AI (${escapeHtml(statusData.provider)})`
        : "🌐 Basic fallback (chưa có AI key)";
      const tgLabel = verifiedTelegramUser
        ? `Mini App: Đồng bộ @${escapeHtml(verifiedTelegramUser.username || String(verifiedTelegramUser.id))}`
        : (statusData.telegram_configured
          ? "Telegram Bot: Đã cấu hình"
          : "Telegram Bot: TeleWeb độc lập");

      engineStatusCard.innerHTML = `
        <div class="status-line"><span class="dot online"></span> <strong>${activeEngine === "basic" ? "Milo Basic" : "Milo AI"} Online</strong></div>
        <div>Bộ máy AI: ${aiLabel}</div>
        <div>${tgLabel}</div>
      `;
    }
    const audioLangCount = Array.isArray(currentPrefs.audio_langs) ? currentPrefs.audio_langs.length : 3;
    const audioBadge = currentPrefs.auto_audio
      ? (isAudioAuto ? "🔊 Tự phát" : `🔊 Tự phát (${audioLangCount})`)
      : "🔇 Bấm 🔊 để nghe";
    headerStatus.textContent = `${activeEngine === "basic" ? "basic" : "ai"} • Dịch: ${formatTargetSummary(currentPrefs)} • ${audioBadge}`;
    if (sidebarPreviewAi) {
      sidebarPreviewAi.textContent = `${modeSelect.options[modeSelect.selectedIndex]?.text || currentPrefs.mode} • AI`;
    }
    if (sidebarPreviewBasic) {
      sidebarPreviewBasic.textContent = `Nhanh • Miễn phí • ${audioBadge}`;
    }
  }

  async function loadStatus() {
    try {
      const resp = await apiFetch(`/api/status?session_id=${encodeURIComponent(sessionId)}`);
      if (!resp.ok) return;
      const data = await resp.json();
      syncPrefsUI(data);
    } catch (err) {
      console.error("Failed to load status:", err);
    }
  }

  async function updatePrefs(patch) {
    try {
      const resp = await apiFetch("/api/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, ...patch }),
      });
      if (!resp.ok) return null;
      const data = await resp.json();
      syncPrefsUI(data);
      return data;
    } catch (err) {
      console.error("Failed to update prefs:", err);
      return null;
    }
  }

  function saveCurrentThreadNodes() {
    const nodes = Array.from(messagesList.childNodes);
    engineThreads[activeThreadEngine] = nodes;
  }

  async function switchBotEngine(nextEngine) {
    if (nextEngine !== "ai" && nextEngine !== "basic") return;
    setSidebarOpen(false);
    if (nextEngine === activeThreadEngine) {
      await updatePrefs({ bot_engine: nextEngine });
      return;
    }

    saveCurrentThreadNodes();
    activeThreadEngine = nextEngine;
    messagesList.innerHTML = "";

    const existingNodes = engineThreads[nextEngine];
    if (Array.isArray(existingNodes) && existingNodes.length > 0) {
      existingNodes.forEach((n) => messagesList.appendChild(n));
      scrollToBottom();
    } else {
      messagesList.innerHTML = `<div class="date-divider"><span>${nextEngine === "basic" ? "Milo Basic — Nhanh & Miễn phí" : "Milo AI — Chuẩn ngữ pháp"}</span></div>`;
      appendCommandBubble({
        title: nextEngine === "basic" ? "⚡ Đã chuyển sang Milo Basic" : "🤖 Đã chuyển sang Milo AI",
        lines: nextEngine === "basic"
          ? [
              "Milo Basic sử dụng Google/Bing Translate + LanguageTool EN miễn phí.",
              "Phản hồi nhanh, không tiêu tốn quota AI.",
            ]
          : [
              "Milo AI sử dụng Gemini/OpenAI để sửa ngữ pháp chi tiết, giải thích Tiếng Việt & Pinyin.",
            ],
        inline_actions: [],
      });
    }
    await updatePrefs({ bot_engine: nextEngine });
  }

  async function toggleTargetLang(langCode) {
    if (currentPrefs.target_lang === "auto") {
      return updatePrefs({ target_langs: [langCode] });
    }
    const cur = Array.isArray(currentPrefs.target_langs) ? [...currentPrefs.target_langs] : ["vi", "en", "zh-CN"];
    let next;
    if (cur.includes(langCode)) {
      if (cur.length <= 1) {
        appendErrorBubble("Cần chọn ít nhất 1 ngôn ngữ đích (hoặc bấm 🌐 Tự động).");
        return null;
      }
      next = cur.filter((c) => c !== langCode);
    } else {
      next = ["vi", "en", "zh-CN"].filter((c) => c === langCode || cur.includes(c));
    }
    return updatePrefs({ target_langs: next });
  }

  async function toggleAudioLang(langCode) {
    if ((currentPrefs.audio_lang_mode || "auto") === "auto") {
      return updatePrefs({ audio_lang_mode: "custom", audio_langs: [langCode] });
    }
    const cur = Array.isArray(currentPrefs.audio_langs) ? [...currentPrefs.audio_langs] : ["vi", "en", "zh-CN"];
    let next;
    if (cur.includes(langCode)) {
      if (cur.length <= 1) {
        appendErrorBubble("Cần giữ ít nhất 1 ngôn ngữ phát âm (hoặc bấm 🌐 Tự động).");
        return null;
      }
      next = cur.filter((c) => c !== langCode);
    } else {
      next = ["vi", "en", "zh-CN"].filter((c) => c === langCode || cur.includes(c));
    }
    return updatePrefs({ audio_lang_mode: "custom", audio_langs: next });
  }

  function refreshCommandActionButtons(kb, prefs) {
    const isTargetAuto = prefs.target_lang === "auto";
    const isAudioAuto = (prefs.audio_lang_mode || "auto") === "auto";
    kb.querySelectorAll(".inline-btn").forEach((b) => {
      const kind = b.getAttribute("data-kind");
      const rawVal = b.getAttribute("data-value");
      let isActive = false;
      if (kind === "auto_audio") {
        isActive = Boolean(prefs.auto_audio) === (rawVal === "true");
      } else if (kind === "target_lang_toggle") {
        const selected = !isTargetAuto && Array.isArray(prefs.target_langs) && prefs.target_langs.includes(rawVal);
        const cleanLabel = b.textContent.replace(/^(?:✅|⬜)\s*/, "");
        b.textContent = (selected ? "✅ " : "⬜ ") + cleanLabel;
        b.classList.toggle("active", selected);
        return;
      } else if (kind === "audio_lang_mode") {
        isActive = isAudioAuto;
      } else if (kind === "audio_lang_toggle") {
        const selected = !isAudioAuto && Array.isArray(prefs.audio_langs) && prefs.audio_langs.includes(rawVal);
        const cleanLabel = b.textContent.replace(/^(?:✅|⬜)\s*/, "");
        b.textContent = (selected ? "✅ " : "⬜ ") + cleanLabel;
        b.classList.toggle("active", selected);
        return;
      } else if (kind === "audio_langs") {
        isActive = !isAudioAuto && Array.isArray(prefs.audio_langs) && prefs.audio_langs.length === 3;
      } else if (kind === "audio_voice") {
        isActive = prefs.audio_voice === rawVal;
      } else if (kind === "audio_rate") {
        isActive = prefs.audio_rate === rawVal;
      } else if (kind === "target_lang") {
        isActive = prefs.target_lang === rawVal;
      } else if (kind === "mode") {
        isActive = prefs.mode === rawVal;
      } else if (kind === "show_notes") {
        isActive = Boolean(prefs.show_notes) === (rawVal === "true");
      } else if (kind === "bot_engine") {
        isActive = (prefs.bot_engine || "ai") === rawVal;
      }
      b.classList.toggle("active", isActive);
      const clean = b.textContent.replace(/^✅\s*/, "");
      b.textContent = isActive ? "✅ " + clean : clean;
    });
  }

  function appendCommandBubble(data, targetEngine) {
    const row = document.createElement("div");
    row.className = "msg-row in";

    const linesHtml = (data.lines || [])
      .map((line) => `<div>${escapeHtml(line)}</div>`)
      .join("");

    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.innerHTML = `
      <div><strong>${escapeHtml(data.title || "Milo Dịch Thuật")}</strong></div>
      <div style="margin-top: 6px;">${linesHtml}</div>
      <div class="bubble-meta"><span>${nowTime()}</span></div>
    `;
    row.appendChild(bubble);

    if (Array.isArray(data.inline_actions) && data.inline_actions.length > 0) {
      const kb = document.createElement("div");
      kb.className = "inline-keyboard";
      data.inline_actions.forEach((act) => {
        const btn = document.createElement("button");
        btn.className = "inline-btn" + (act.active ? " active" : "");
        btn.textContent = act.label;
        btn.setAttribute("data-kind", act.kind);
        btn.setAttribute("data-value", Array.isArray(act.value) ? act.value.join(",") : String(act.value));
        btn.addEventListener("click", async () => {
          let updated = null;
          if (act.kind === "audio_lang_toggle") {
            updated = await toggleAudioLang(act.value);
          } else if (act.kind === "target_lang_toggle") {
            updated = await toggleTargetLang(act.value);
          } else {
            const patch = {};
            patch[act.kind] = act.value;
            if (act.kind === "audio_langs") {
              patch.audio_lang_mode = "custom";
            }
            updated = await updatePrefs(patch);
          }
          if (updated && updated.prefs) {
            refreshCommandActionButtons(kb, updated.prefs);
          }
        });
        kb.appendChild(btn);
      });
      row.appendChild(kb);
    }

    appendRowToEngine(row, targetEngine);
  }

  function appendSpeakBubble(data, targetEngine) {
    const row = document.createElement("div");
    row.className = "msg-row in";
    const info = data.lang_info || { flag: "🔊", name: data.lang };
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.innerHTML = `
      <span class="src-tag">🔊 Phát âm (${escapeHtml(info.flag)} ${escapeHtml(info.name)})</span>
      <code class="orig-code">${escapeHtml(data.text)}</code>
      <div class="bubble-meta"><span>${nowTime()}</span></div>
    `;
    row.appendChild(bubble);

    const kb = document.createElement("div");
    kb.className = "inline-keyboard";
    if (data.audio_url) {
      const btn = document.createElement("button");
      btn.className = "inline-btn";
      btn.textContent = `🔊 ${info.flag} Nghe lại`;
      btn.addEventListener("click", () => {
        playSingleAudio(data.audio_url, bubble, `${info.flag} ${info.name}`);
      });
      kb.appendChild(btn);
    }
    if (kb.children.length > 0) row.appendChild(kb);
    appendRowToEngine(row, targetEngine);

    if (data.audio_url) {
      playSingleAudio(data.audio_url, bubble, `${info.flag} ${info.name}`);
    }
  }

  function renderTranslationBubble(row, bubble, kb, data) {
    const srcInfo = data.source_info || { flag: "🌐", name: data.source_lang };
    let htmlParts = [
      `<span class="src-tag">${escapeHtml(srcInfo.flag)} Nguồn: ${escapeHtml(srcInfo.name)}</span>`,
      `<code class="orig-code">${escapeHtml(data.original_text)}</code>`,
    ];

    if ((data.mode === "grammar" || data.mode === "both") && data.corrected_source) {
      if (data.corrected_source !== data.original_text || data.source_grammar_note) {
        htmlParts.push(`<div class="corrected-box">`);
        if (data.corrected_diff_html) {
          htmlParts.push(`<div class="diff-line">❌ <em>Lỗi gốc:</em> ${data.corrected_diff_html}</div>`);
        }
        if (data.corrected_source !== data.original_text) {
          htmlParts.push(`<div><strong>✍️ Câu gốc chuẩn ngữ pháp:</strong> ${escapeHtml(data.corrected_source)}</div>`);
        }
        if (data.source_grammar_note) {
          htmlParts.push(`<div class="note-line">💡 ${escapeHtml(data.source_grammar_note)}</div>`);
        }
        htmlParts.push(`</div>`);
      }
    }

    const audioButtons = [];
    const copyTexts = [];

    (data.translations || []).forEach((item) => {
      const info = item.target_info || { flag: "🌐", name: item.target_lang };
      htmlParts.push(`<div class="target-block">`);
      htmlParts.push(`<div class="target-header">${escapeHtml(info.flag)} ${escapeHtml(info.name)}</div>`);
      if (item.normal_text) {
        htmlParts.push(`<div class="mode-row"><span class="mode-label">⚡ Thông thường:</span> ${escapeHtml(item.normal_text)}</div>`);
      }
      if (item.grammar_text) {
        htmlParts.push(`<div class="mode-row"><span class="mode-label">✨ Chuẩn ngữ pháp:</span> ${escapeHtml(item.grammar_text)}</div>`);
      }
      if (item.pinyin) {
        htmlParts.push(`<div class="pinyin-line">🔤 Pinyin: ${escapeHtml(item.pinyin)}</div>`);
      }
      if (item.grammar_note) {
        htmlParts.push(`<div class="note-line">📌 ${escapeHtml(item.grammar_note)}</div>`);
      }
      htmlParts.push(`</div>`);

      if (item.audio_url) {
        audioButtons.push({
          label: `🔊 ${info.flag} Nghe ${info.name}`,
          url: item.audio_url,
          shortLabel: `${info.flag} ${info.name}`,
        });
      }
      const primary = item.grammar_text || item.normal_text;
      if (primary) {
        copyTexts.push(`${info.name}: ${primary}`);
      }
    });

    if (data.corrected_source_audio_url) {
      const hasCorrection = Boolean(data.corrected_source && data.corrected_source !== data.original_text);
      audioButtons.push({
        label: hasCorrection ? `🔊 ${srcInfo.flag} Nghe câu gốc đã sửa` : `🔊 ${srcInfo.flag} Nghe ${srcInfo.name}`,
        url: data.corrected_source_audio_url,
        shortLabel: hasCorrection ? "Câu gốc đã sửa" : `${srcInfo.flag} ${srcInfo.name}`,
      });
    }

    const engineBadge = data.bot_engine === "basic"
      ? "⚡ Milo Basic"
      : (data.used_ai ? "🤖 Milo AI" : "🤖 AI (Basic fallback)");
    htmlParts.push(`<div class="bubble-meta"><span>${engineBadge}</span> • <span>${nowTime()}</span></div>`);
    bubble.innerHTML = htmlParts.join("");

    kb.innerHTML = "";
    audioButtons.forEach((btnInfo) => {
      const btn = document.createElement("button");
      btn.className = "inline-btn";
      btn.textContent = btnInfo.label;
      btn.addEventListener("click", () => {
        playSingleAudio(btnInfo.url, bubble, btnInfo.shortLabel);
      });
      kb.appendChild(btn);
    });

    if (copyTexts.length > 0) {
      const copyBtn = document.createElement("button");
      copyBtn.className = "inline-btn";
      copyBtn.textContent = "📋 Sao chép";
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(copyTexts.join("\n"));
          copyBtn.textContent = "✅ Đã chép";
          setTimeout(() => { copyBtn.textContent = "📋 Sao chép"; }, 1500);
        } catch (_) {}
      });
      kb.appendChild(copyBtn);
    }

    if (tgInitData) {
      const sendTgBtn = document.createElement("button");
      sendTgBtn.className = "inline-btn";
      sendTgBtn.textContent = "📨 Gửi vào Telegram";
      sendTgBtn.addEventListener("click", async () => {
        sendTgBtn.disabled = true;
        sendTgBtn.textContent = "⏳ Đang gửi...";
        try {
          const resp = await apiFetch("/api/miniapp/send-to-chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              original_text: data.original_text,
              source_lang: data.source_lang,
              corrected_source: data.corrected_source,
              translations: data.translations,
              mode: data.mode,
            }),
          });
          if (resp.ok) {
            sendTgBtn.textContent = "✅ Đã gửi chat";
          } else {
            sendTgBtn.textContent = "⚠️ Gửi lỗi";
          }
        } catch (_) {
          sendTgBtn.textContent = "⚠️ Gửi lỗi";
        } finally {
          setTimeout(() => {
            sendTgBtn.disabled = false;
            sendTgBtn.textContent = "📨 Gửi vào Telegram";
          }, 1800);
        }
      });
      kb.appendChild(sendTgBtn);
    }

    [
      ["normal", "⚡ Thường"],
      ["grammar", "✨ Chuẩn"],
      ["both", "🔄 Cả hai"],
    ].forEach(([modeCode, modeLabel]) => {
      const mBtn = document.createElement("button");
      mBtn.className = "inline-btn" + (data.mode === modeCode ? " active" : "");
      mBtn.textContent = (data.mode === modeCode ? "✅ " : "") + modeLabel;
      mBtn.addEventListener("click", async () => {
        if (data.mode === modeCode) return;
        try {
          const resp = await apiFetch("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              message: data.original_text,
              mode: modeCode,
              bot_engine: data.bot_engine || currentPrefs.bot_engine,
              session_id: sessionId,
              suppress_auto_audio: true,
            }),
          });
          if (!resp.ok) return;
          const refreshed = await resp.json();
          if (refreshed.type === "translation") {
            renderTranslationBubble(row, bubble, kb, refreshed);
          }
        } catch (_) {}
      });
      kb.appendChild(mBtn);
    });
  }

  function appendTranslationBubble(data, targetEngine) {
    const row = document.createElement("div");
    row.className = "msg-row in";
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    const kb = document.createElement("div");
    kb.className = "inline-keyboard";

    renderTranslationBubble(row, bubble, kb, data);
    row.appendChild(bubble);
    if (kb.children.length > 0) {
      row.appendChild(kb);
    }

    appendRowToEngine(row, targetEngine);

    // Auto-play audio queue if enabled
    if (Array.isArray(data.auto_audio_urls) && data.auto_audio_urls.length > 0) {
      const firstUrl = data.auto_audio_urls[0];
      const bar = document.createElement("div");
      bar.className = "audio-player-bar";
      bar.innerHTML = `<span>🔊 Đang phát âm bản dịch...</span><audio controls src="${escapeHtml(firstUrl)}"></audio>`;
      bubble.appendChild(bar);
      scrollToBottom();

      data.auto_audio_urls.forEach((url) => audioQueue.push({ url }));
      playNextInQueue();
    }
  }

  function appendErrorBubble(msg, targetEngine) {
    const row = document.createElement("div");
    row.className = "msg-row in";
    row.innerHTML = `
      <div class="bubble">
        <div>⚠️ ${escapeHtml(msg)}</div>
        <div class="bubble-meta"><span>${nowTime()}</span></div>
      </div>
    `;
    appendRowToEngine(row, targetEngine);
  }

  async function sendMessage(textOverride) {
    const raw = typeof textOverride === "string" ? textOverride : messageInput.value;
    const text = raw.trim();
    if (!text) return;

    const targetEngine = activeThreadEngine;

    if (typeof textOverride !== "string") {
      messageInput.value = "";
      messageInput.style.height = "auto";
    }
    setSidebarOpen(false);

    appendUserBubble(text, targetEngine);
    typingIndicator.classList.remove("hidden");
    sendBtn.disabled = true;

    try {
      const resp = await apiFetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, bot_engine: targetEngine, session_id: sessionId }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        appendErrorBubble(data.error || "Không thể xử lý yêu cầu.", targetEngine);
        return;
      }

      if (data.type === "command") {
        appendCommandBubble(data, targetEngine);
        if (data.prefs) syncPrefsUI({ prefs: data.prefs });
      } else if (data.type === "speak") {
        appendSpeakBubble(data, targetEngine);
        if (data.prefs) syncPrefsUI({ prefs: data.prefs });
      } else if (data.type === "translation") {
        appendTranslationBubble(data, targetEngine);
      }
    } catch (err) {
      appendErrorBubble("Mất kết nối tới máy chủ TeleWeb. Hãy kiểm tra cửa sổ chạy bot.", targetEngine);
    } finally {
      typingIndicator.classList.add("hidden");
      sendBtn.disabled = false;
      messageInput.focus();
    }
  }

  sendBtn.addEventListener("click", () => sendMessage());
  messageInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
  messageInput.addEventListener("input", () => {
    messageInput.style.height = "auto";
    messageInput.style.height = Math.min(messageInput.scrollHeight, 140) + "px";
  });

  if (targetAutoBtn) {
    targetAutoBtn.addEventListener("click", () => updatePrefs({ target_lang: "auto" }));
  }
  if (targetLangPills) {
    targetLangPills.querySelectorAll(".audio-pill").forEach((pill) => {
      pill.addEventListener("click", () => toggleTargetLang(pill.getAttribute("data-lang")));
    });
  }
  modeSelect.addEventListener("change", () => updatePrefs({ mode: modeSelect.value }));
  autoAudioToggle.addEventListener("change", () => updatePrefs({ auto_audio: autoAudioToggle.checked }));
  if (audioAutoLangBtn) {
    audioAutoLangBtn.addEventListener("click", () => updatePrefs({ audio_lang_mode: "auto", audio_langs: ["vi", "en", "zh-CN"] }));
  }
  if (audioVoiceSelect) {
    audioVoiceSelect.addEventListener("change", () => updatePrefs({ audio_voice: audioVoiceSelect.value }));
  }
  if (audioRateSelect) {
    audioRateSelect.addEventListener("change", () => updatePrefs({ audio_rate: audioRateSelect.value }));
  }
  if (audioLangPills) {
    audioLangPills.querySelectorAll(".audio-pill").forEach((pill) => {
      pill.addEventListener("click", () => toggleAudioLang(pill.getAttribute("data-lang")));
    });
  }
  if (showNotesToggle) {
    showNotesToggle.addEventListener("change", () => updatePrefs({ show_notes: showNotesToggle.checked }));
  }

  document.querySelectorAll("[data-bot-engine]").forEach((el) => {
    el.addEventListener("click", () => {
      switchBotEngine(el.getAttribute("data-bot-engine"));
    });
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        switchBotEngine(el.getAttribute("data-bot-engine"));
      }
    });
  });

  document.querySelectorAll(".kb-btn").forEach((btn) => {
    btn.addEventListener("click", () => sendMessage(btn.getAttribute("data-command")));
  });

  document.querySelectorAll(".sample-chip").forEach((btn) => {
    btn.addEventListener("click", () => sendMessage(btn.getAttribute("data-text")));
  });

  statusBtn.addEventListener("click", () => sendMessage("/status"));
  clearChatBtn.addEventListener("click", async () => {
    messagesList.innerHTML = `<div class="date-divider"><span>Hôm nay</span></div>`;
    engineThreads[activeThreadEngine] = null;
    await sendMessage("/start");
  });

  // Boot: load preferences & show welcome message
  (async () => {
    await loadStatus();
    activeThreadEngine = currentPrefs.bot_engine === "basic" ? "basic" : "ai";
    try {
      const resp = await apiFetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: "/start", session_id: sessionId }),
      });
      if (resp.ok) {
        const data = await resp.json();
        appendCommandBubble(data);
      }
    } catch (_) {}
  })();
})();
