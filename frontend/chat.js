// chat.js — Frontend chat mantiqi (sessiyalar, vazifa (task) tanlash
// oqimi, fayl biriktirish, kod bloklarini render qilish bilan)

const API_URL = "/chat";

const chatEl = document.getElementById("chat");
const messagesEl = document.getElementById("messages");
const landingCardsEl = document.getElementById("landing-cards");
const formEl = document.getElementById("chat-form");
const inputEl = document.getElementById("message-input");
const statusEl = document.getElementById("status");
const sendButton = document.getElementById("send-button");
const thinkingButton = document.getElementById("thinking-button");
const sessionListEl = document.getElementById("session-list");
const sessionSearchEl = document.getElementById("session-search");
const sessionArchiveToggle = document.getElementById("session-archive-toggle");
let cachedSessions = [];
let showArchivedSessions = false;
const promptListEl = document.getElementById("prompt-list");
const promptSearchEl = document.getElementById("prompt-search");
const promptFormEl = document.getElementById("prompt-form");
const promptTitleEl = document.getElementById("prompt-title");
const promptCategoryEl = document.getElementById("prompt-category");
const promptContentEl = document.getElementById("prompt-content");
const promptStatusEl = document.getElementById("prompt-status");
const promptNewButton = document.getElementById("prompt-new");
const promptCancelButton = document.getElementById("prompt-cancel");
let cachedPrompts = [];
let editingPromptId = null;
let promptsUseLocalStorage = false;
const PROMPT_STORAGE_KEY = "apeiron_prompt_library_v1";
const rateLimitBadge = document.getElementById("rate-limit-badge");
const fileInput = document.getElementById("file-input");
const attachButton = document.getElementById("attach-button");
const attachedFilesEl = document.getElementById("attached-files");
const limitModal = document.getElementById("limit-modal");
const limitModalMessage = document.getElementById("limit-modal-message");

let pendingFiles = []; // { name, content }
let filesEnabled = false;

function showLimitModal(message) {
  if (!limitModal) {
    alert(message); // eslint-disable-line no-alert -- modal DOM topilmasa ham xabar yo'qolmasin
    return;
  }
  limitModalMessage.textContent = message;
  limitModal.hidden = false;
}
document.getElementById("limit-modal-close")?.addEventListener("click", () => {
  limitModal.hidden = true;
});

/* ---------------------------------------------------------------------
   URL parametrlari: ?session=<id> — loyiha/tarix sahifasidan aniq
   suhbatga o'tish; ?project=<id> — loyiha ichidan "yangi suhbat"
   boshlash (keyingi haqiqiy so'rovga shu loyiha biriktiriladi).
   --------------------------------------------------------------------- */
let pendingProjectId = null;
(function readUrlParams() {
  const params = new URLSearchParams(window.location.search);
  const sessionParam = params.get("session");
  const projectParam = params.get("project");
  if (sessionParam) {
    localStorage.setItem("session_id", sessionParam);
  } else if (projectParam) {
    localStorage.removeItem("session_id");
    pendingProjectId = projectParam;
  }
  if (sessionParam || projectParam) {
    window.history.replaceState({}, "", "index.html");
  }
})();

/* ---------------------------------------------------------------------
   Avtorizatsiya — token bo'lsa har bir so'rovga qo'shamiz.
   authHeaders/authFetch endi auth-fetch.js'dan keladi (window.AuthFetch) —
   401 kelsa avtomatik login.html'ga qaytaradi.
   --------------------------------------------------------------------- */

const authHeaders = window.AuthFetch.authHeaders;
const authFetch = window.AuthFetch.authFetch;

/* ---------------------------------------------------------------------
   Sessiya boshqaruvi
   --------------------------------------------------------------------- */

function getSessionId() {
  return localStorage.getItem("session_id");
}

function setSessionId(sessionId) {
  localStorage.setItem("session_id", sessionId);
  const tag = document.getElementById("session-tag");
  if (tag) tag.textContent = "sessiya: " + sessionId.slice(0, 8);
  loadSessions();
}

async function loadHistory() {
  const sessionId = getSessionId();
  if (!sessionId) return;
  try {
    const res = await authFetch(`/history/${encodeURIComponent(sessionId)}`);
    if (!res.ok) throw new Error();
    const data = await res.json();
    for (const m of data.messages || []) {
      addMessage(m.role, m.content, undefined, m.image_url);
    }
  } catch {
    /* sessiya topilmasa yoki server bilan bog'lanib bo'lmasa, bo'sh chat bilan davom etamiz */
  }
}

async function loadSessions() {
  if (!sessionListEl) return;
  try {
    const res = await authFetch(`/sessions?include_archived=${showArchivedSessions}`);
    if (!res.ok) throw new Error();
    const data = await res.json();
    cachedSessions = data.sessions || [];
    renderSessions(cachedSessions);
  } catch {
    sessionListEl.innerHTML = '<p class="sidebar__sessions-empty">yuklab bo\'lmadi</p>';
  }
}

function renderSessions(sessions) {
  if (!sessionListEl) return;
  const activeId = getSessionId();
  const term = (sessionSearchEl?.value || "").trim().toLocaleLowerCase();
  const visible = sessions.filter((s) => {
    const haystack = [s.title, s.preview, s.project_name].filter(Boolean).join(" ").toLocaleLowerCase();
    return !term || haystack.includes(term);
  });
  if (visible.length === 0) {
    sessionListEl.innerHTML = '<p class="sidebar__sessions-empty">mos suhbat topilmadi</p>';
    return;
  }
  sessionListEl.innerHTML = "";
  for (const s of visible) {
    const item = document.createElement("div");
    item.className = "session-item" + (s.id === activeId ? " is-active" : "");

    const text = document.createElement("button");
    text.type = "button";
    text.className = "session-item__text";
    text.title = s.title || s.preview || "";
    const preview = document.createElement("span");
    preview.className = "session-item__preview";
    preview.textContent = (s.is_pinned ? "★ " : "") + (s.title || s.preview || "Bo'sh suhbat");
    text.appendChild(preview);
    if (s.project_name) {
      const tag = document.createElement("span");
      tag.className = "session-item__project-tag";
      tag.textContent = s.project_name;
      text.appendChild(tag);
    }
    text.addEventListener("click", () => {
      localStorage.setItem("session_id", s.id);
      window.location.reload();
    });

    const actions = document.createElement("div");
    actions.className = "session-item__actions";
    const addAction = (label, title, handler, className = "") => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "session-item__action " + className;
      button.textContent = label;
      button.title = title;
      button.setAttribute("aria-label", title);
      button.addEventListener("click", async (event) => {
        event.stopPropagation();
        await handler();
      });
      actions.appendChild(button);
    };
    const update = async (changes) => {
      const response = await authFetch(`/sessions/${encodeURIComponent(s.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes),
      });
      if (!response.ok) throw new Error("Suhbatni yangilab bo'lmadi.");
      await loadSessions();
    };
    addAction("✎", "Nomini o'zgartirish", async () => {
      const next = window.prompt("Yangi suhbat nomi:", s.title || s.preview || "");
      if (next === null) return;
      try { await update({ title: next.trim() || null }); }
      catch (error) { window.alert(error.message); }
    });
    addAction(s.is_pinned ? "★" : "☆", s.is_pinned ? "Mahkamlashni bekor qilish" : "Mahkamlash", async () => {
      try { await update({ is_pinned: !s.is_pinned }); }
      catch (error) { window.alert(error.message); }
    });
    addAction(s.is_archived ? "↩" : "▣", s.is_archived ? "Arxivdan chiqarish" : "Arxivlash", async () => {
      try { await update({ is_archived: !s.is_archived }); }
      catch (error) { window.alert(error.message); }
    });
    const del = document.createElement("button");
    del.type = "button";
    del.className = "session-item__del";
    del.setAttribute("aria-label", "Sessiyani o'chirish");
    del.textContent = "×";
    del.addEventListener("click", async (event) => {
      event.stopPropagation();
      if (!window.confirm("Bu suhbatni butunlay o'chirasizmi?")) return;
      try {
        const response = await authFetch(`/sessions/${encodeURIComponent(s.id)}`, { method: "DELETE" });
        if (!response.ok) throw new Error("Suhbatni o'chirib bo'lmadi.");
        if (s.id === activeId) localStorage.removeItem("session_id");
        await loadSessions();
        if (s.id === activeId) window.location.reload();
      } catch (error) { window.alert(error.message); }
    });
    item.appendChild(text);
    item.appendChild(actions);
    item.appendChild(del);
    sessionListEl.appendChild(item);
  }
}

sessionSearchEl?.addEventListener("input", () => renderSessions(cachedSessions));
sessionArchiveToggle?.addEventListener("click", () => {
  showArchivedSessions = !showArchivedSessions;
  sessionArchiveToggle.setAttribute("aria-pressed", String(showArchivedSessions));
  sessionArchiveToggle.textContent = showArchivedSessions ? "Faol suhbatlar" : "Arxiv";
  loadSessions();
});

/* ---------------------------------------------------------------------
   "Chuqur o'ylash" rejimi (input yonidagi alohida tugma)
   --------------------------------------------------------------------- */

if (thinkingButton) {
  const applyThinkingUI = () => {
    thinkingButton.classList.toggle("is-active", localStorage.getItem("thinking_mode") === "true");
  };
  applyThinkingUI();
  thinkingButton.addEventListener("click", () => {
    const next = localStorage.getItem("thinking_mode") !== "true";
    localStorage.setItem("thinking_mode", next ? "true" : "false");
    applyThinkingUI();
  });
}

/* ---------------------------------------------------------------------
   Boshlang'ich (landing) holat: aniq vazifa tanlash oqimi
   --------------------------------------------------------------------- */

// Har bir domenning sarlavha/tanishtiruv matnlari i18n.js lug'atidan
// ("landing.card.<domen>.title"/".intro") o'qiladi — interfeys tiliga qarab
// avtomatik moslashadi.
const DOMAIN_KEYS = ["code", "idea", "image", "research"];
function domainTitle(domain) {
  return window.I18N ? I18N.t(`landing.card.${domain}.title`) : domain;
}
function domainIntro(domain) {
  return window.I18N ? I18N.t(`landing.card.${domain}.intro`) : "";
}

let currentMode = localStorage.getItem("chat_mode") || "auto";
let taskInitialText = null; // markazlashgan maydonga aniq bo'lim tanlanmasdan yozilgan matn

function exitLanding() {
  chatEl?.classList.remove("is-landing");
}

// Foydalanuvchi vazifa kartasini bosganda: bo'lim darhol aniq bo'ladi,
// agent (haqiqiy so'rovsiz) qisqa tanishtiruv va aniqlashtiruvchi savol
// beradi, keyingi xabar esa to'g'ridan-to'g'ri haqiqiy agentga boradi.
function startWithDomain(domain) {
  currentMode = domain;
  localStorage.setItem("chat_mode", currentMode);
  exitLanding();
  addMessage("assistant", domainIntro(domain));
  inputEl.focus();
}

// Foydalanuvchi bo'lim tanlamasdan to'g'ridan-to'g'ri matn yozib
// yuborsa: matnni saqlab qo'yamiz va qaysi bo'limga tegishli ekanini
// tez tugmalar orqali so'raymiz — javob kelgach haqiqiy so'rov ketadi.
function startWithTypedText(text) {
  taskInitialText = text;
  exitLanding();
  const bubble = addMessage("assistant", window.I18N ? I18N.t("landing.typeTextPrompt") : "");
  const chipsWrap = document.createElement("div");
  chipsWrap.className = "domain-chips";
  DOMAIN_KEYS.forEach((key) => {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "domain-chip";
    chip.textContent = domainTitle(key);
    chip.addEventListener("click", () => {
      chipsWrap.remove();
      currentMode = key;
      localStorage.setItem("chat_mode", currentMode);
      const savedText = taskInitialText;
      taskInitialText = null;
      sendMessage(savedText);
    });
    chipsWrap.appendChild(chip);
  });
  bubble.appendChild(chipsWrap);
}

landingCardsEl?.querySelectorAll(".landing-card").forEach((card) => {
  card.addEventListener("click", () => startWithDomain(card.dataset.domain));
});

/* ---------------------------------------------------------------------
   Cheklov (rate limit) ko'rsatkichi
   --------------------------------------------------------------------- */

async function refreshRateLimit() {
  if (!rateLimitBadge) return;
  try {
    const res = await authFetch("/rate-limit/status");
    if (!res.ok) {
      rateLimitBadge.hidden = true;
      return;
    }
    const data = await res.json();
    rateLimitBadge.hidden = false;
    rateLimitBadge.textContent = `${data.remaining}/${data.max_requests} so'rov`;
    rateLimitBadge.classList.toggle("is-low", data.remaining <= Math.ceil(data.max_requests * 0.2));
  } catch {
    rateLimitBadge.hidden = true;
  }
}

/* ---------------------------------------------------------------------
   Fayl biriktirish (faqat matn/kod fayllari, kichik hajm)
   --------------------------------------------------------------------- */

const ALLOWED_EXT = [
  ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".json", ".md",
  ".txt", ".csv", ".yml", ".yaml", ".sql", ".sh", ".java", ".c", ".cpp",
  ".go", ".rs", ".rb", ".php", ".xml", ".docx", ".xlsx",
];
// .docx/.xlsx matn emas — backend (/files/extract) orqali o'qiladi
const SERVER_EXTRACT_EXT = [".docx", ".xlsx"];
const UNSUPPORTED_HINTS = {
  ".doc": "Eskirgan .doc formati qo'llab-quvvatlanmaydi — Word'da \".docx\" sifatida qayta saqlab yuklang.",
  ".xls": "Eskirgan .xls formati qo'llab-quvvatlanmaydi — Excel'da \".xlsx\" sifatida qayta saqlab yuklang.",
};
const MAX_FILE_SIZE = 256 * 1024; // matnli fayllar uchun
const MAX_BINARY_FILE_SIZE = 5 * 1024 * 1024; // .docx/.xlsx uchun

async function probeFilesEnabled() {
  if (!attachButton) return;
  try {
    const res = await fetch("/files/_probe");
    filesEnabled = res.status !== 404;
  } catch {
    filesEnabled = false;
  }
  attachButton.hidden = !filesEnabled;
}

function renderAttachedFiles() {
  if (!attachedFilesEl) return;
  attachedFilesEl.innerHTML = "";
  attachedFilesEl.hidden = pendingFiles.length === 0;
  pendingFiles.forEach((f, idx) => {
    const chip = document.createElement("span");
    chip.className = "file-chip";
    chip.innerHTML = `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg> ${f.name}`;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.setAttribute("aria-label", "Faylni olib tashlash");
    remove.addEventListener("click", () => {
      pendingFiles.splice(idx, 1);
      renderAttachedFiles();
    });
    chip.appendChild(remove);
    attachedFilesEl.appendChild(chip);
  });
}

async function extractServerSide(file) {
  const form = new FormData();
  form.append("file", file, file.name);
  const res = await authFetch("/files/extract", { method: "POST", body: form });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Faylni o'qib bo'lmadi.");
  }
  const data = await res.json();
  return data.content;
}

if (attachButton && fileInput) {
  attachButton.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", async () => {
    for (const file of Array.from(fileInput.files || [])) {
      const ext = "." + file.name.split(".").pop().toLowerCase();

      if (UNSUPPORTED_HINTS[ext]) {
        addMessage("system", `"${file.name}": ${UNSUPPORTED_HINTS[ext]}`);
        continue;
      }
      if (!ALLOWED_EXT.includes(ext)) {
        addMessage("system", `"${file.name}" turi qo'llab-quvvatlanmaydi.`);
        continue;
      }

      if (SERVER_EXTRACT_EXT.includes(ext)) {
        if (file.size > MAX_BINARY_FILE_SIZE) {
          addMessage("system", `"${file.name}" juda katta (maksimal 5 MB).`);
          continue;
        }
        try {
          const content = await extractServerSide(file);
          pendingFiles.push({ name: file.name, content });
        } catch (err) {
          addMessage("system", `"${file.name}": ${err.message}`);
        }
        continue;
      }

      if (file.size > MAX_FILE_SIZE) {
        addMessage("system", `"${file.name}" juda katta (maksimal 256 KB).`);
        continue;
      }
      const content = await file.text();
      pendingFiles.push({ name: file.name, content });
    }
    fileInput.value = "";
    renderAttachedFiles();
  });
}

async function uploadFiles(sessionId, files) {
  if (!filesEnabled || !files || files.length === 0) return;
  for (const f of files) {
    try {
      const form = new FormData();
      form.append("file", new Blob([f.content], { type: "text/plain" }), f.name);
      await authFetch(`/files/${encodeURIComponent(sessionId)}`, { method: "POST", body: form });
    } catch {
      /* saqlanmasa ham suhbat davom etadi — fayl mazmuni xabarga qo'shilgan */
    }
  }
}

function buildMessageWithFiles(message, files) {
  if (!files || files.length === 0) return message;
  const attachments = files
    .map((f) => `[Biriktirilgan fayl: ${f.name}]\n\`\`\`\n${f.content.slice(0, 6000)}\n\`\`\``)
    .join("\n\n");
  return `${attachments}\n\n${message}`;
}

/* ---------------------------------------------------------------------
   Xabarlarni chizish + kod bloklari (sintaksis rangi, nusxalash, ishga
   tushirish)
   --------------------------------------------------------------------- */

function renderMessageContent(container, text) {
  const codeFenceRe = /```(\w*)\n([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;
  let hasCode = false;

  while ((match = codeFenceRe.exec(text)) !== null) {
    hasCode = true;
    if (match.index > lastIndex) {
      renderMarkdownBlock(container, text.slice(lastIndex, match.index));
    }
    container.appendChild(buildCodeBlock(match[1] || "plaintext", match[2]));
    lastIndex = codeFenceRe.lastIndex;
  }
  if (!hasCode) {
    renderMarkdownBlock(container, text);
    return;
  }
  if (lastIndex < text.length) {
    renderMarkdownBlock(container, text.slice(lastIndex));
  }
}

// Kod bloklaridan tashqarida qolgan matnni sodda markdown sifatida chizadi:
// sarlavhalar (# ## ###), **qalin**, *kursiv*, `inline kod`, ro'yxatlar
// (tartibli/tartibsiz) va jadvallar (| ... |). HAR DOIM DOM elementlari
// orqali quriladi (innerHTML bilan xom matn EMAS) — XSS xavfsizligi shu
// tarzda saqlanadi.
function renderMarkdownBlock(container, text) {
  const lines = text.split("\n");
  let i = 0;
  let paragraphBuffer = [];

  function flushParagraph() {
    if (paragraphBuffer.length === 0) return;
    const p = document.createElement("p");
    p.appendChild(parseInlineToFragment(paragraphBuffer.join(" ")));
    container.appendChild(p);
    paragraphBuffer = [];
  }

  while (i < lines.length) {
    const trimmed = lines[i].trim();

    if (trimmed === "") {
      flushParagraph();
      i++;
      continue;
    }

    const headerMatch = trimmed.match(/^(#{1,3})\s+(.*)$/);
    if (headerMatch) {
      flushParagraph();
      const h = document.createElement(`h${headerMatch[1].length}`);
      h.appendChild(parseInlineToFragment(headerMatch[2]));
      container.appendChild(h);
      i++;
      continue;
    }

    // Jadval: "| ... |" qatori, keyingi qatorda "|---|---|" ajratkichi
    if (trimmed.startsWith("|") && lines[i + 1] && /^\|?[\s:|-]+\|?$/.test(lines[i + 1].trim())) {
      flushParagraph();
      const tableLines = [lines[i]];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        tableLines.push(lines[i]);
        i++;
      }
      container.appendChild(buildMarkdownTable(tableLines));
      continue;
    }

    if (/^[-*]\s+/.test(trimmed)) {
      flushParagraph();
      const ul = document.createElement("ul");
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        li.appendChild(parseInlineToFragment(lines[i].trim().replace(/^[-*]\s+/, "")));
        ul.appendChild(li);
        i++;
      }
      container.appendChild(ul);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      flushParagraph();
      const ol = document.createElement("ol");
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        li.appendChild(parseInlineToFragment(lines[i].trim().replace(/^\d+\.\s+/, "")));
        ol.appendChild(li);
        i++;
      }
      container.appendChild(ol);
      continue;
    }

    paragraphBuffer.push(trimmed);
    i++;
  }
  flushParagraph();
}

function buildMarkdownTable(tableLines) {
  const wrap = document.createElement("div");
  wrap.className = "md-table-wrap";
  const table = document.createElement("table");
  table.className = "md-table";

  const splitRow = (line) =>
    line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  splitRow(tableLines[0]).forEach((cell) => {
    const th = document.createElement("th");
    th.appendChild(parseInlineToFragment(cell));
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  for (let r = 1; r < tableLines.length; r++) {
    const tr = document.createElement("tr");
    splitRow(tableLines[r]).forEach((cell) => {
      const td = document.createElement("td");
      td.appendChild(parseInlineToFragment(cell));
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

// **qalin**, *kursiv*, `inline kod` — DOM elementlari orqali (innerHTML'siz)
function parseInlineToFragment(text) {
  const frag = document.createDocumentFragment();
  const re = /(!\[[^\]]*\]\([^)\s]+\)|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  let lastIndex = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > lastIndex) frag.appendChild(document.createTextNode(text.slice(lastIndex, m.index)));
    const token = m[0];
    if (token.startsWith("![")) {
      // Rasm: ![tavsif](url) — masalan generate_image tool natijasi.
      const imgMatch = token.match(/^!\[([^\]]*)\]\(([^)\s]+)\)$/);
      const img = document.createElement("img");
      img.src = imgMatch[2];
      img.alt = imgMatch[1];
      img.className = "md-image";
      img.loading = "lazy";
      frag.appendChild(img);
    } else if (token.startsWith("**")) {
      const strong = document.createElement("strong");
      strong.textContent = token.slice(2, -2);
      frag.appendChild(strong);
    } else if (token.startsWith("`")) {
      const code = document.createElement("code");
      code.className = "md-inline-code";
      code.textContent = token.slice(1, -1);
      frag.appendChild(code);
    } else {
      const em = document.createElement("em");
      em.textContent = token.slice(1, -1);
      frag.appendChild(em);
    }
    lastIndex = re.lastIndex;
  }
  if (lastIndex < text.length) frag.appendChild(document.createTextNode(text.slice(lastIndex)));
  return frag;
}

function buildCodeBlock(lang, code) {
  const wrap = document.createElement("div");
  wrap.className = "code-block";

  const header = document.createElement("div");
  header.className = "code-block__header";

  const langLabel = document.createElement("span");
  langLabel.textContent = lang || "code";
  header.appendChild(langLabel);

  const actions = document.createElement("div");
  actions.className = "code-block__actions";

  const outputEl = document.createElement("div");
  outputEl.className = "code-block__output mono";
  outputEl.hidden = true;

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.textContent = "Nusxalash";
  copyBtn.addEventListener("click", () => {
    navigator.clipboard.writeText(code).then(() => {
      copyBtn.textContent = "✓ Nusxalandi";
      setTimeout(() => (copyBtn.textContent = "Nusxalash"), 1400);
    });
  });
  actions.appendChild(copyBtn);

  if (lang.toLowerCase() === "javascript" || lang.toLowerCase() === "js") {
    const runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.textContent = "▶ Ishga tushirish";
    runBtn.title = "Brauzerning xavfsiz (sandboxed) muhitida ishga tushiriladi";
    runBtn.addEventListener("click", () => runJsSandboxed(code, outputEl));
    actions.appendChild(runBtn);
  }

  header.appendChild(actions);
  wrap.appendChild(header);

  const pre = document.createElement("pre");
  const codeEl = document.createElement("code");
  if (lang) codeEl.className = `language-${lang}`;
  codeEl.textContent = code;
  pre.appendChild(codeEl);
  wrap.appendChild(pre);
  wrap.appendChild(outputEl);

  if (window.hljs) {
    try {
      window.hljs.highlightElement(codeEl);
    } catch {
      /* noma'lum til bo'lsa, oddiy matn sifatida qoladi */
    }
  }

  return wrap;
}

// JS kodini asosiy sahifadan butunlay izolyatsiyalangan (sandboxed) iframe
// ichida ishga tushiradi — serverga hech qanday so'rov yuborilmaydi va
// asosiy sahifa DOM/cookie/localStorage'iga kira olmaydi.
function runJsSandboxed(code, outputEl) {
  outputEl.hidden = false;
  outputEl.textContent = "Ishga tushirilmoqda...";

  const iframe = document.createElement("iframe");
  iframe.sandbox = "allow-scripts";
  iframe.style.display = "none";

  const listener = (event) => {
    if (event.source !== iframe.contentWindow) return;
    outputEl.textContent = (event.data.logs || []).join("\n") || "(chiqish yo'q)";
    if (event.data.error) {
      outputEl.textContent += `\nXato: ${event.data.error}`;
    }
    window.removeEventListener("message", listener);
    iframe.remove();
  };
  window.addEventListener("message", listener);

  const srcdoc = `
    <script>
      const logs = [];
      console.log = (...args) => logs.push(args.map(String).join(" "));
      let error = null;
      try {
        ${code}
      } catch (e) {
        error = e.message;
      }
      parent.postMessage({ logs, error }, "*");
    <\/script>
  `;
  iframe.srcdoc = srcdoc;
  document.body.appendChild(iframe);

  setTimeout(() => {
    if (iframe.isConnected) {
      outputEl.textContent = "Vaqt chegarasidan oshdi (cheksiz tsikl bo'lishi mumkin).";
      iframe.remove();
    }
  }, 3000);
}

async function downloadImage(url) {
  try {
    const res = await fetch(url);
    const blob = await res.blob();
    const blobUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = blobUrl;
    a.download = "rasm.jpg";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(blobUrl);
  } catch {
    // CORS yoki tarmoq muammosi bo'lsa, kamida yangi tabda ochib beramiz
    window.open(url, "_blank");
  }
}

const INTENT_BADGE_LABELS = {
  code: "● Claude — kod",
  idea: "● Gemini — g'oya",
  image: "● Leonardo — rasm",
  research: "● Gemini Pro — qidiruv",
};

const TOOL_LABELS = {
  run_python_code: "Python kodi ishga tushirilmoqda",
  ask_gemini: "Gemini'dan fikr so'ralmoqda",
  generate_image: "Leonardo orqali tasvir generatsiya qilinmoqda",
};

function toolHintLabel(name) {
  if (TOOL_LABELS[name]) return TOOL_LABELS[name];
  if (name.startsWith("github_")) return "GitHub bilan ishlamoqda";
  if (name.startsWith("google_docs_")) return "Google Docs bilan ishlamoqda";
  return `"${name}" ishlatilmoqda`;
}

// Oqim (streaming) davomida bo'sh assistent pufakchasini yaratadi — matn
// hali xom holatda (markdown/kod bloklari yo'q, faqat pre-wrap), yakunda
// finalizeStreamingMessage() to'liq render qiladi.
function addStreamingMessage() {
  const bubble = document.createElement("div");
  bubble.className = "message message--assistant is-streaming";

  const contentEl = document.createElement("div");
  contentEl.className = "message__content message__content--raw";
  bubble.appendChild(contentEl);

  messagesEl.appendChild(bubble);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return bubble;
}

function finalizeStreamingMessage(bubble, text, intent, imageUrl) {
  bubble.classList.remove("is-streaming");
  bubble.innerHTML = "";

  if (intent) {
    const badge = document.createElement("span");
    badge.className = `message__badge is-${intent}`;
    badge.textContent = INTENT_BADGE_LABELS[intent] || `● ${intent}`;
    bubble.appendChild(badge);
    bubble.appendChild(document.createElement("br"));
    bubble.dataset.intent = intent;
  }

  const contentEl = document.createElement("div");
  contentEl.className = "message__content";
  renderMessageContent(contentEl, text);
  bubble.appendChild(contentEl);

  if (imageUrl) {
    const imageWrap = document.createElement("div");
    imageWrap.className = "message__image-wrap";

    const img = document.createElement("img");
    img.src = imageUrl;
    img.alt = "Leonardo AI tomonidan generatsiya qilingan rasm";
    img.className = "message__image";
    imageWrap.appendChild(img);

    const downloadBtn = document.createElement("button");
    downloadBtn.type = "button";
    downloadBtn.className = "message__image-download";
    downloadBtn.title = "Rasmni yuklab olish";
    downloadBtn.setAttribute("aria-label", "Rasmni yuklab olish");
    downloadBtn.innerHTML =
      '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    downloadBtn.addEventListener("click", () => downloadImage(imageUrl));
    imageWrap.appendChild(downloadBtn);

    bubble.appendChild(imageWrap);
  }

  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function addMessage(role, text, intent, imageUrl) {
  const bubble = document.createElement("div");
  bubble.className = `message message--${role}`;

  if (role === "assistant" && intent) {
    const badge = document.createElement("span");
    badge.className = `message__badge is-${intent}`;
    badge.textContent = INTENT_BADGE_LABELS[intent] || `● ${intent}`;
    bubble.appendChild(badge);
    bubble.appendChild(document.createElement("br"));
    bubble.dataset.intent = intent;
  }

  const contentEl = document.createElement("div");
  contentEl.className = "message__content";
  renderMessageContent(contentEl, text);
  bubble.appendChild(contentEl);

  if (imageUrl) {
    const imageWrap = document.createElement("div");
    imageWrap.className = "message__image-wrap";

    const img = document.createElement("img");
    img.src = imageUrl;
    img.alt = "Leonardo AI tomonidan generatsiya qilingan rasm";
    img.className = "message__image";
    imageWrap.appendChild(img);

    const downloadBtn = document.createElement("button");
    downloadBtn.type = "button";
    downloadBtn.className = "message__image-download";
    downloadBtn.title = "Rasmni yuklab olish";
    downloadBtn.setAttribute("aria-label", "Rasmni yuklab olish");
    downloadBtn.innerHTML =
      '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    downloadBtn.addEventListener("click", () => downloadImage(imageUrl));
    imageWrap.appendChild(downloadBtn);

    bubble.appendChild(imageWrap);
  }

  messagesEl.appendChild(bubble);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return bubble;
}

function addTypingIndicator() {
  const bubble = document.createElement("div");
  bubble.className = "message message--assistant";
  bubble.id = "typing-indicator";
  bubble.innerHTML = '<span class="typing-dots"><span></span><span></span><span></span></span>';
  messagesEl.appendChild(bubble);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return bubble;
}

function removeTypingIndicator() {
  const el = document.getElementById("typing-indicator");
  if (el) el.remove();
}

function setLoading(isLoading) {
  sendButton.disabled = isLoading;
  inputEl.disabled = isLoading;
  statusEl.textContent = isLoading ? "agent javob yozmoqda..." : "";
  window.AsciiBG?.setActive(isLoading);
}

async function sendMessage(rawMessage) {
  addMessage("user", rawMessage);
  setLoading(true);
  const typingBubble = addTypingIndicator();

  const filesToSend = [...pendingFiles];
  const messageWithFiles = buildMessageWithFiles(rawMessage, filesToSend);
  const thinking = localStorage.getItem("thinking_mode") === "true";
  pendingFiles = [];
  renderAttachedFiles();

  let assistantBubble = null;
  let rawText = "";
  let toolHintEl = null;

  function ensureBubble() {
    if (assistantBubble) return;
    removeTypingIndicator();
    assistantBubble = addStreamingMessage();
  }

  function renderRawText() {
    const contentEl = assistantBubble.querySelector(".message__content--raw");
    contentEl.textContent = rawText;
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function showToolHint(name) {
    ensureBubble();
    if (!toolHintEl) {
      toolHintEl = document.createElement("div");
      toolHintEl.className = "tool-hint";
      assistantBubble.insertBefore(toolHintEl, assistantBubble.firstChild);
    }
    toolHintEl.textContent = `🔧 ${toolHintLabel(name)}...`;
  }

  try {
    const response = await authFetch("/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: messageWithFiles,
        session_id: getSessionId(),
        mode: currentMode,
        thinking,
        project_id: pendingProjectId,
      }),
    });
    pendingProjectId = null; // faqat sessiya YANGI ochilganda ishlatiladi, bir marta yetarli

    if (!response.ok) {
      const errorBody = await response.json().catch(() => ({}));
      const detail = errorBody.detail;
      if (detail && typeof detail === "object" && detail.message) {
        showLimitModal(detail.message);
        throw new Error(detail.message);
      }
      throw new Error(detail || `Server xatosi: ${response.status}`);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalData = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const events = buffer.split("\n\n");
      buffer = events.pop() || "";

      for (const rawEvent of events) {
        const line = rawEvent.trim();
        if (!line.startsWith("data:")) continue;
        let evt;
        try {
          evt = JSON.parse(line.slice(5).trim());
        } catch {
          continue;
        }

        if (evt.error) {
          throw new Error(evt.error);
        } else if (evt.tool) {
          showToolHint(evt.tool);
        } else if (typeof evt.delta === "string") {
          ensureBubble();
          if (toolHintEl) {
            toolHintEl.remove();
            toolHintEl = null;
          }
          rawText += evt.delta;
          renderRawText();
        } else if (evt.blocked) {
          ensureBubble();
          if (toolHintEl) {
            toolHintEl.remove();
            toolHintEl = null;
          }
          rawText = evt.reply;
          renderRawText();
        } else if (evt.done) {
          finalData = evt;
        }
      }
    }

    if (!finalData) throw new Error("Server javobni yakunlamadi.");

    setSessionId(finalData.session_id);
    uploadFiles(finalData.session_id, filesToSend);
    removeTypingIndicator();

    if (assistantBubble) {
      finalizeStreamingMessage(assistantBubble, rawText, finalData.intent, finalData.image_url);
    } else {
      addMessage("assistant", rawText, finalData.intent, finalData.image_url);
    }
    refreshRateLimit();

    if (window.speakText && localStorage.getItem("voice_enabled") === "true" && rawText) {
      window.speakText(rawText);
    }
  } catch (error) {
    console.error(error);
    removeTypingIndicator();
    assistantBubble?.remove?.();
    addMessage(
      "system",
      error.message || "Server bilan bog'lanib bo'lmadi. Backend ishga tushirilganiga ishonch hosil qiling."
    );
  } finally {
    setLoading(false);
    typingBubble?.remove?.();
  }
}

formEl.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = inputEl.value.trim();
  if (!message) return;
  inputEl.value = "";
  inputEl.style.height = "auto";

  // Landing holatida (hali aniq bo'lim tanlanmagan) to'g'ridan-to'g'ri
  // yozilgan matn: haqiqiy so'rov o'rniga avval bo'limni aniqlaymiz.
  if (chatEl?.classList.contains("is-landing")) {
    startWithTypedText(message);
    return;
  }
  sendMessage(message);
});

inputEl.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    formEl.requestSubmit();
  }
});

inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = `${inputEl.scrollHeight}px`;
});

/* ---------------------------------------------------------------------
   Prompt Library — authenticated prompts are stored per user in DB;
   guest prompts stay in this browser's localStorage.
   --------------------------------------------------------------------- */

function localPrompts() {
  try {
    const value = JSON.parse(localStorage.getItem(PROMPT_STORAGE_KEY) || "[]");
    return Array.isArray(value) ? value : [];
  } catch { return []; }
}

function saveLocalPrompts(prompts) {
  localStorage.setItem(PROMPT_STORAGE_KEY, JSON.stringify(prompts));
}

async function promptFetch(path, options = {}) {
  const request = { ...options };
  request.headers = authHeaders(request.headers, request.method);
  request.credentials = "same-origin";
  return fetch(path, request);
}

async function loadPrompts() {
  if (!promptListEl) return;
  try {
    const response = await promptFetch("/prompts");
    if (response.ok) {
      const data = await response.json();
      promptsUseLocalStorage = false;
      cachedPrompts = data.prompts || [];
    } else if (response.status === 401 || response.status === 404) {
      promptsUseLocalStorage = true;
      cachedPrompts = localPrompts();
    } else {
      throw new Error("Promptlarni yuklab bo'lmadi.");
    }
  } catch (error) {
    if (error.message === "Promptlarni yuklab bo'lmadi.") {
      promptListEl.textContent = error.message;
      return;
    }
    promptsUseLocalStorage = true;
    cachedPrompts = localPrompts();
  }
  renderPrompts();
}

function renderPrompts() {
  if (!promptListEl) return;
  const term = (promptSearchEl?.value || "").trim().toLocaleLowerCase();
  const visible = cachedPrompts.filter((p) =>
    [p.title, p.content, p.category].join(" ").toLocaleLowerCase().includes(term)
  );
  promptListEl.replaceChildren();
  if (!visible.length) {
    const empty = document.createElement("p");
    empty.className = "sidebar__sessions-empty";
    empty.textContent = term ? "Mos prompt topilmadi." : "Hozircha prompt yo'q. + Yangi orqali qo'shing.";
    promptListEl.appendChild(empty);
    return;
  }
  visible.forEach((prompt) => {
    const item = document.createElement("div");
    item.className = "prompt-item";
    const use = document.createElement("button");
    use.type = "button";
    use.className = "prompt-item__use";
    const title = document.createElement("span");
    title.className = "prompt-item__title";
    title.textContent = (prompt.is_favorite ? "★ " : "") + prompt.title;
    const category = document.createElement("span");
    category.className = "prompt-item__category";
    category.textContent = prompt.category || "Umumiy";
    use.append(title, category);
    use.title = "Promptni yozish maydoniga joylash";
    use.addEventListener("click", () => {
      inputEl.value = prompt.content;
      inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      inputEl.focus();
    });
    const actions = document.createElement("div");
    actions.className = "prompt-item__actions";
    const action = (label, hint, callback) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "session-item__action";
      button.textContent = label;
      button.title = hint;
      button.setAttribute("aria-label", hint);
      button.addEventListener("click", callback);
      actions.appendChild(button);
    };
    action(prompt.is_favorite ? "★" : "☆", "Sevimlilarga qo'shish yoki olib tashlash", () => {
      mutatePrompt(prompt.id, { is_favorite: !prompt.is_favorite });
    });
    action("✎", "Promptni tahrirlash", () => openPromptForm(prompt));
    action("×", "Promptni o'chirish", () => removePrompt(prompt.id));
    item.append(use, actions);
    promptListEl.appendChild(item);
  });
}

function openPromptForm(prompt = null) {
  editingPromptId = prompt?.id || null;
  promptTitleEl.value = prompt?.title || "";
  promptCategoryEl.value = prompt?.category || "Umumiy";
  promptContentEl.value = prompt?.content || "";
  promptStatusEl.textContent = "";
  promptFormEl.hidden = false;
  promptTitleEl.focus();
}

function closePromptForm() {
  promptFormEl.reset();
  promptCategoryEl.value = "Umumiy";
  promptFormEl.hidden = true;
  editingPromptId = null;
  promptStatusEl.textContent = "";
}

async function mutatePrompt(promptId, changes) {
  if (promptsUseLocalStorage) {
    cachedPrompts = cachedPrompts.map((p) => p.id === promptId ? { ...p, ...changes } : p);
    saveLocalPrompts(cachedPrompts);
    renderPrompts();
    return;
  }
  try {
    const response = await promptFetch(`/prompts/${encodeURIComponent(promptId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(changes),
    });
    if (!response.ok) throw new Error("Promptni yangilab bo'lmadi.");
    const updated = await response.json();
    cachedPrompts = cachedPrompts.map((p) => p.id === promptId ? updated : p);
    renderPrompts();
  } catch (error) { promptStatusEl.textContent = error.message; }
}

async function removePrompt(promptId) {
  if (!window.confirm("Promptni o'chirasizmi?")) return;
  if (promptsUseLocalStorage) {
    cachedPrompts = cachedPrompts.filter((p) => p.id !== promptId);
    saveLocalPrompts(cachedPrompts);
    renderPrompts();
    return;
  }
  try {
    const response = await promptFetch(`/prompts/${encodeURIComponent(promptId)}`, { method: "DELETE" });
    if (!response.ok) throw new Error("Promptni o'chirib bo'lmadi.");
    cachedPrompts = cachedPrompts.filter((p) => p.id !== promptId);
    renderPrompts();
  } catch (error) { promptStatusEl.textContent = error.message; }
}

promptNewButton?.addEventListener("click", () => openPromptForm());
promptCancelButton?.addEventListener("click", closePromptForm);
promptSearchEl?.addEventListener("input", renderPrompts);
promptFormEl?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    title: promptTitleEl.value.trim(),
    category: promptCategoryEl.value.trim() || "Umumiy",
    content: promptContentEl.value.trim(),
  };
  if (!payload.title || !payload.content) {
    promptStatusEl.textContent = "Nom va prompt matnini kiriting.";
    return;
  }
  try {
    if (promptsUseLocalStorage) {
      const now = new Date().toISOString();
      if (editingPromptId) {
        cachedPrompts = cachedPrompts.map((p) => p.id === editingPromptId ? { ...p, ...payload, updated_at: now } : p);
      } else {
        cachedPrompts.unshift({ id: crypto.randomUUID(), ...payload, is_favorite: false, created_at: now, updated_at: now });
      }
      saveLocalPrompts(cachedPrompts);
    } else {
      const url = editingPromptId ? `/prompts/${encodeURIComponent(editingPromptId)}` : "/prompts";
      const response = await promptFetch(url, {
        method: editingPromptId ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.detail || "Promptni saqlab bo'lmadi.");
      }
      const saved = await response.json();
      if (editingPromptId) cachedPrompts = cachedPrompts.map((p) => p.id === editingPromptId ? saved : p);
      else cachedPrompts.unshift(saved);
    }
    closePromptForm();
    renderPrompts();
  } catch (error) { promptStatusEl.textContent = error.message; }
});

// Ishga tushirish
// Sessiya mavjud bo'lsa (qaytgan foydalanuvchi), landing holatini darhol
// yashiramiz — aks holda tarix yuklangunga qadar bir lahza "yangi vazifa"
// ekrani ko'rinib ketishi mumkin. Tarix bo'sh chiqsa, landing'ga qaytamiz.
if (getSessionId()) exitLanding();
loadHistory().then(() => {
  if (messagesEl.children.length === 0) {
    chatEl?.classList.add("is-landing");
  } else {
    exitLanding();
  }
});
loadSessions();
loadPrompts();
refreshRateLimit();
probeFilesEnabled();
