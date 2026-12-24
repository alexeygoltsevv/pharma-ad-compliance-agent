/* ФармКомплаенс — Zero-Build Offline Web UI (no CDN, no raw innerHTML) */

const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 МБ
const MAX_HISTORY_ITEMS = 20;
const THEME_STORAGE_KEY = "pharma_ad_theme";
const PERSONA_STORAGE_KEY = "pharma_ad_persona";
const TOKEN_STORAGE_KEY = "pharma_ad_api_token";

// ─── Exact Russian label maps (aligned with renderers/_shared.py) ───────────
const RULE_LABELS = {
  ART24_P1_MINORS: "Обращение к несовершеннолетним",
  ART24_P2_SPECIFIC_CASES: "Ссылки на конкретные случаи излечения",
  ART24_P3_NO_SIDE_EFFECTS: "Гарантия безопасности / отсутствия побочки",
  ART24_P4_DOCTOR_RECOMMENDATION: "Псевдо-рекомендация врача / фармацевта",
  ART24_P5_MANDATORY_DISCLAIMER: "Отсутствует обязательное предупреждение",
  ART24_OTHER: "Прочие нарушения ст. 24",
};

const RULE_ARTICLE_REFS = {
  ART24_P1_MINORS: "ст. 24 ч. 1 п. 1",
  ART24_P2_SPECIFIC_CASES: "ст. 24 ч. 1 п. 2",
  ART24_P3_NO_SIDE_EFFECTS: "ст. 24 ч. 1 п. 8",
  ART24_P4_DOCTOR_RECOMMENDATION: "ст. 24 ч. 1 п. 4",
  ART24_P5_MANDATORY_DISCLAIMER: "ст. 24 ч. 7",
  ART24_OTHER: "ст. 24 (различные подпункты)",
};

const DRUG_CLASS_LABELS = {
  RX: "Рецептурный (Rx)",
  OTC: "Безрецептурный (OTC)",
  BAD: "БАД",
  UNKNOWN: "Не определена",
};

const SOURCE_KIND_LABELS = {
  text: "Текст",
  image: "Баннер (Vision OCR)",
  url: "Ссылка",
  pdf: "PDF-документ",
};

const FRAME_LABELS = {
  mechanism: "Mechanism (механизм)",
  jtbd: "JTBD (ситуация)",
  benefit: "Benefit (результат)",
};

const SEVERITY_META = {
  CRITICAL: { label: "КРИТИЧНО", rank: 0, badgeClass: "badge--critical", hlClass: "hl-critical" },
  WARNING: { label: "ПРЕДУПРЕЖДЕНИЕ", rank: 1, badgeClass: "badge--warning", hlClass: "hl-warning" },
  RECOMMENDATION: { label: "РЕКОМЕНДАЦИЯ", rank: 2, badgeClass: "badge--recommendation", hlClass: "hl-recommendation" },
};

const SCORE_CRITERIA = [
  { key: "concreteness", label: "Конкретность" },
  { key: "mechanism", label: "Механизм" },
  { key: "jtbd", label: "JTBD" },
  { key: "voice_and_structure", label: "Структура" },
  { key: "register", label: "Тональность" },
];

const STEPPER_ORDER = [
  "parser",
  "classifier",
  "checkers",
  "precedents",
  "editor",
  "verify_and_score",
];

// Backend emits "aggregator" between "checkers" and "precedents"; map both to pill 4.
const STAGE_TO_STEP = {
  parser: "parser",
  classifier: "classifier",
  checkers: "checkers",
  aggregator: "precedents",
  precedents: "precedents",
  editor: "editor",
  verify_and_score: "verify_and_score",
  done: "done",
};

const ALLOWED_IMAGE_RE = /\.(png|jpe?g|webp|gif)$/i;
const ALLOWED_PDF_RE = /\.pdf$/i;

// ─── Safe DOM Helpers ───────────────────────────────────────────────────────
function el(tag, attrs = null, children = null) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "className") {
        node.className = String(value);
      } else if (key === "text") {
        node.textContent = String(value);
      } else if (key === "dataset" && typeof value === "object") {
        for (const [dk, dv] of Object.entries(value)) {
          if (dv !== null && dv !== undefined) node.dataset[dk] = String(dv);
        }
      } else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (value === true) {
        node.setAttribute(key, "");
      } else {
        node.setAttribute(key, String(value));
      }
    }
  }
  if (children !== null && children !== undefined) {
    const list = Array.isArray(children) ? children : [children];
    for (const child of list) {
      if (child === null || child === undefined || child === false) continue;
      node.appendChild(
        child instanceof Node ? child : document.createTextNode(String(child)),
      );
    }
  }
  return node;
}

function clearNode(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function createSvgIcon(paths, size = 16, viewBox = "0 0 24 24") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", viewBox);
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2.2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  for (const spec of paths) {
    const child = document.createElementNS(ns, spec.tag);
    for (const [k, v] of Object.entries(spec.attrs)) {
      child.setAttribute(k, String(v));
    }
    svg.appendChild(child);
  }
  return svg;
}

function safeHttpUrl(raw) {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch (_err) {
    return null;
  }
  return null;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} МБ`;
}

function formatRub(amount) {
  if (typeof amount !== "number" || !Number.isFinite(amount)) return "";
  return `${Math.round(amount).toLocaleString("ru-RU")} ₽`;
}

function formatTimeShort(date) {
  return date.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}

function isReportCompliant(report) {
  const violations = Array.isArray(report?.violations) ? report.violations : [];
  return !violations.some((v) => v?.severity === "CRITICAL");
}

function countBySeverity(violations) {
  const counts = { CRITICAL: 0, WARNING: 0, RECOMMENDATION: 0 };
  for (const v of violations || []) {
    if (v?.severity && Object.prototype.hasOwnProperty.call(counts, v.severity)) {
      counts[v.severity] += 1;
    }
  }
  return counts;
}

function sortedViolationsWithIndex(violations) {
  return (violations || [])
    .map((violation, origIndex) => ({ violation, origIndex }))
    .sort((a, b) => {
      const ra = SEVERITY_META[a.violation?.severity]?.rank ?? 99;
      const rb = SEVERITY_META[b.violation?.severity]?.rank ?? 99;
      if (ra !== rb) return ra - rb;
      return a.origIndex - b.origIndex;
    });
}

function getFailedCheckers(report) {
  const raw = report?.diagnostics?.failed_checkers;
  if (Array.isArray(raw)) {
    return raw.map((x) => String(x)).filter((x) => x.trim().length > 0);
  }
  if (typeof raw === "string" && raw.trim().length > 0) {
    return [raw.trim()];
  }
  return [];
}

function extractYear(isoDate) {
  if (typeof isoDate !== "string" || !isoDate.trim()) return "";
  const match = isoDate.trim().match(/^(\d{4})/);
  return match ? match[1] : isoDate.trim();
}

function pluralRu(n, one, few, many) {
  const abs = Math.abs(n) % 100;
  const mod10 = abs % 10;
  if (abs >= 11 && abs <= 19) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

function formatVerdict(report) {
  const violations = Array.isArray(report?.violations) ? report.violations : [];
  const counts = countBySeverity(violations);
  if (isReportCompliant(report) && violations.length === 0) {
    return {
      tone: "ok",
      title: "Соответствует ст. 24 ФЗ-38",
      short: "Соответствует",
      desc: "Нарушений не выявлено. Перед публикацией рекомендуем финальный просмотр юриста — ст. 24 не охватывает все требования к рекламе ЛС.",
    };
  }
  if (isReportCompliant(report)) {
    return {
      tone: "warn",
      title: "Критических нарушений нет (есть риски)",
      short: "Есть риски",
      desc: `Предупреждений: ${counts.WARNING}, рекомендаций: ${counts.RECOMMENDATION}. Желательна юридическая проверка перед запуском.`,
    };
  }
  const n = counts.CRITICAL;
  return {
    tone: "crit",
    title: `Не соответствует ст. 24 ФЗ-38 (критичных: ${n})`,
    short: "Не соответствует",
    desc: `Обнаружено ${n} ${pluralRu(n, "критическое нарушение", "критических нарушения", "критических нарушений")} — запускать рекламу в текущем виде нельзя.`,
  };
}

function scoreToneClass(total) {
  if (typeof total !== "number" || !Number.isFinite(total)) return "none";
  if (total >= 70) return "good";
  if (total >= 50) return "mid";
  return "low";
}

function formatPlainTextReport(report, feedback = []) {
  const violations = Array.isArray(report?.violations) ? report.violations : [];
  const counts = countBySeverity(violations);
  const sorted = sortedViolationsWithIndex(violations);
  const failed = getFailedCheckers(report);
  const verdict = formatVerdict(report);
  const drugLabel = DRUG_CLASS_LABELS[report?.drug_class] || report?.drug_class || "—";

  const out = [
    "ОТЧЁТ О КОМПЛАЕНС-ПРОВЕРКЕ",
    "=".repeat(60),
    `Категория препарата: ${drugLabel}`,
    `Нарушений найдено: ${violations.length} (критичных: ${counts.CRITICAL}, предупреждений: ${counts.WARNING}, рекомендаций: ${counts.RECOMMENDATION})`,
    `Соответствует ст. 24 ФЗ-38: ${isReportCompliant(report) ? "Да" : "Нет"}`,
    `Вердикт: ${verdict.title}`,
  ];
  if (feedback.length > 0) {
    out.push(`Итераций с комментариями: ${feedback.length}`);
  }
  out.push("");

  if (failed.length > 0) {
    out.push("ЧАСТИЧНЫЙ РЕЗУЛЬТАТ");
    out.push("-".repeat(60));
    out.push(`Не удалось выполнить чекеры: ${failed.join(", ")}. Повторите проверку для полноты.`);
    out.push("");
  }

  if (sorted.length > 0) {
    out.push("НАЙДЕННЫЕ НАРУШЕНИЯ");
    out.push("-".repeat(60));
    sorted.forEach(({ violation: v }, idx) => {
      const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
      const artRef = RULE_ARTICLE_REFS[v.rule_id] || "";
      out.push(`${idx + 1}. [${v.severity}] ${ruleLabel}`);
      if (artRef) out.push(`   Источник: ${artRef} ФЗ-38`);
      if (v.quote) out.push(`   Цитата: «${v.quote}»`);
      out.push(`   Почему: ${v.explanation}`);
      if (v.intent_hypothesis) out.push(`   Замысел бренда: ${v.intent_hypothesis}`);
      if (v.suggested_fix) out.push(`   Как исправить: ${v.suggested_fix}`);
      out.push("");
    });
  }

  const variants = Array.isArray(report?.rewrite_variants) ? report.rewrite_variants : [];
  if (variants.length > 0) {
    out.push("COMPLIANT-ПЕРЕПИСАННЫЕ ВАРИАНТЫ");
    out.push("-".repeat(60));
    variants.forEach((variant, idx) => {
      const frameLabel = FRAME_LABELS[variant.frame] || variant.frame;
      const scoreText = variant.quality_score ? `${variant.quality_score.total}/100` : "—/100";
      out.push(`${idx + 1}. ${frameLabel} · ${scoreText}`);
      out.push(variant.compliance_passed ? "   Статус: прошёл compliance-проверку" : `   Статус: остаточных нарушений ${variant.recheck_violations?.length || 0}`);
      out.push(variant.text);
      out.push("");
    });
  } else if (report?.rewritten_text) {
    out.push("COMPLIANT-ПЕРЕПИСАННЫЙ ВАРИАНТ", "-".repeat(60), report.rewritten_text, "");
  }

  if (feedback.length > 0) {
    out.push("КОММЕНТАРИИ ПОЛЬЗОВАТЕЛЯ", "-".repeat(60));
    feedback.forEach((fb, idx) => out.push(`${idx + 1}. ${fb}`));
  }

  return out.join("\n").trimEnd();
}

// ─── Storage & Auth Helpers ─────────────────────────────────────────────────
function getStoredToken() {
  try {
    return (sessionStorage.getItem(TOKEN_STORAGE_KEY) || "").trim();
  } catch (_err) {
    return "";
  }
}

function setStoredToken(token) {
  try {
    const cleaned = (token || "").trim();
    if (cleaned) {
      sessionStorage.setItem(TOKEN_STORAGE_KEY, cleaned);
    } else {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch (_err) {
    // sessionStorage unavailable
  }
}

function authHeaders(extra = {}) {
  const headers = { ...extra };
  const token = getStoredToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

// ─── Robust Chunk-Safe SSE Parser ───────────────────────────────────────────
function parseSseBlock(block) {
  const lines = block.split(/\r?\n/);
  let eventName = "message";
  const dataLines = [];

  for (const line of lines) {
    if (!line || line.startsWith(":")) continue;
    const colonIdx = line.indexOf(":");
    let field;
    let value;
    if (colonIdx === -1) {
      field = line;
      value = "";
    } else {
      field = line.slice(0, colonIdx);
      value = line.slice(colonIdx + 1);
      if (value.startsWith(" ")) value = value.slice(1);
    }
    if (field === "event") {
      eventName = value.trim() || "message";
    } else if (field === "data") {
      dataLines.push(value);
    }
  }

  if (dataLines.length === 0) return null;
  return { event: eventName, data: dataLines.join("\n") };
}

async function consumeSseStream(response, onEvent) {
  if (!response.body) {
    throw new Error("Сервер не передал поток событий (пустой ответ).");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const drainBuffer = (flushAll) => {
    while (true) {
      const match = buffer.match(/\r?\n\r?\n/);
      if (!match) break;
      const boundary = match.index;
      const rawBlock = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + match[0].length);
      const parsed = parseSseBlock(rawBlock);
      if (parsed) onEvent(parsed);
    }
    if (flushAll && buffer.trim().length > 0) {
      const parsed = parseSseBlock(buffer);
      buffer = "";
      if (parsed) onEvent(parsed);
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      drainBuffer(false);
    }
    buffer += decoder.decode();
    drainBuffer(true);
  } finally {
    reader.releaseLock();
  }
}

// ─── Application State ──────────────────────────────────────────────────────
const state = {
  mode: "text",
  presets: [],
  selectedPresetId: null,
  imageFile: null,
  imagePreviewUrl: null,
  pdfFile: null,
  persona: loadPersona(),
  history: [],
  activeEntryId: null,
  activeVariantIdx: 0,
  diffModeByVariant: {},
  running: false,
  abortController: null,
  timerId: null,
  hideProgressTimerId: null,
  runStartedAt: 0,
  stepStates: {},
  checkersDone: 0,
  checkersTotal: 6,
  checkersHadFailure: false,
  kbCount: 0,
  healthMode: "loading",
  inputCollapsed: false,
  annotatedPinned: false,
};

function loadPersona() {
  try {
    const saved = localStorage.getItem(PERSONA_STORAGE_KEY);
    return saved === "marketer" ? "marketer" : "legal";
  } catch (_err) {
    return "legal";
  }
}

function savePersona(persona) {
  try {
    localStorage.setItem(PERSONA_STORAGE_KEY, persona);
  } catch (_err) {
    // ignore
  }
}

function loadTheme() {
  return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}

function toggleTheme() {
  const next = loadTheme() === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch (_err) {
    // ignore
  }
}

// ─── DOM References ─────────────────────────────────────────────────────────
const dom = {
  sidebar: document.getElementById("sidebar"),
  sidebarToggle: document.getElementById("sidebar-toggle"),
  sidebarBackdrop: document.getElementById("sidebar-backdrop"),
  healthDot: document.getElementById("health-dot"),
  healthLabel: document.getElementById("health-label"),
  kbCount: document.getElementById("kb-count"),
  appVersion: document.getElementById("app-version"),
  metaMainModel: document.getElementById("meta-main-model"),
  metaFastModel: document.getElementById("meta-fast-model"),
  historyCount: document.getElementById("history-count"),
  historyList: document.getElementById("history-list"),
  art24RefList: document.getElementById("art24-ref-list"),
  themeToggle: document.getElementById("theme-toggle"),
  tokenBtn: document.getElementById("token-btn"),
  tokenDialog: document.getElementById("token-dialog"),
  tokenForm: document.getElementById("token-form"),
  tokenInput: document.getElementById("token-input"),
  tokenCloseBtn: document.getElementById("token-close-btn"),
  tokenClearBtn: document.getElementById("token-clear-btn"),

  inputCollapseBtn: document.getElementById("input-collapse-btn"),
  inputCardBody: document.getElementById("input-card-body"),
  presetsContainer: document.getElementById("presets-container"),
  modeTabs: Array.from(document.querySelectorAll(".seg-tab")),
  modePanels: {
    text: document.getElementById("panel-text"),
    image: document.getElementById("panel-image"),
    url: document.getElementById("panel-url"),
    pdf: document.getElementById("panel-pdf"),
  },
  inputText: document.getElementById("input-text"),
  textCharCount: document.getElementById("text-char-count"),
  inputUrl: document.getElementById("input-url"),
  imagePresetChip: document.getElementById("image-preset-chip"),
  imagePresetName: document.getElementById("image-preset-name"),
  imagePresetDesc: document.getElementById("image-preset-desc"),
  clearImagePreset: document.getElementById("clear-image-preset"),
  imageDropzone: document.getElementById("image-dropzone"),
  imageFileInput: document.getElementById("image-file-input"),
  imagePreviewWrap: document.getElementById("image-preview-wrap"),
  imagePreviewImg: document.getElementById("image-preview-img"),
  imagePreviewName: document.getElementById("image-preview-name"),
  imagePreviewSize: document.getElementById("image-preview-size"),
  clearImageFile: document.getElementById("clear-image-file"),
  pdfDropzone: document.getElementById("pdf-dropzone"),
  pdfFileInput: document.getElementById("pdf-file-input"),
  pdfChip: document.getElementById("pdf-chip"),
  pdfFileName: document.getElementById("pdf-file-name"),
  pdfFileSize: document.getElementById("pdf-file-size"),
  clearPdfFile: document.getElementById("clear-pdf-file"),
  inputErrorBanner: document.getElementById("input-error-banner"),
  inputErrorTitle: document.getElementById("input-error-title"),
  inputErrorMessage: document.getElementById("input-error-message"),
  inputErrorClose: document.getElementById("input-error-close"),
  errorTokenBtn: document.getElementById("error-token-btn"),
  optIncludeRewrite: document.getElementById("opt-include-rewrite"),
  optVariants: document.getElementById("opt-variants"),
  runBtn: document.getElementById("run-btn"),
  runBtnLabel: document.getElementById("run-btn-label"),
  cancelRunBtn: document.getElementById("cancel-run-btn"),

  progressCard: document.getElementById("progress-card"),
  progressStageLabel: document.getElementById("progress-stage-label"),
  progressSubMessage: document.getElementById("progress-sub-message"),
  progressPct: document.getElementById("progress-pct"),
  progressTimer: document.getElementById("progress-timer"),
  progressBarTrack: document.getElementById("progress-bar-track"),
  progressBarFill: document.getElementById("progress-bar-fill"),
  stagePills: Array.from(document.querySelectorAll(".stage-pill")),
  checkersCounter: document.getElementById("checkers-counter"),

  emptyState: document.getElementById("empty-state"),
  resultsView: document.getElementById("results-view"),
  verdictBanner: document.getElementById("verdict-banner"),
  verdictIcon: document.getElementById("verdict-icon"),
  verdictTitle: document.getElementById("verdict-title"),
  verdictDesc: document.getElementById("verdict-desc"),
  verdictMeta: document.getElementById("verdict-meta"),
  kpiDrugClass: document.getElementById("kpi-drug-class"),
  kpiSourceKind: document.getElementById("kpi-source-kind"),
  kpiTotalViolations: document.getElementById("kpi-total-violations"),
  kpiSevBreakdown: document.getElementById("kpi-sev-breakdown"),
  kpiCriticalCard: document.getElementById("kpi-critical-card"),
  kpiCriticalCount: document.getElementById("kpi-critical-count"),
  kpiStatusCard: document.getElementById("kpi-status-card"),
  kpiFz38Status: document.getElementById("kpi-fz38-status"),
  kpiFz38Sub: document.getElementById("kpi-fz38-sub"),
  partialAlert: document.getElementById("partial-alert"),
  partialAlertText: document.getElementById("partial-alert-text"),

  annotatedPanel: document.getElementById("annotated-panel"),
  annotatedToggle: document.getElementById("annotated-toggle"),
  annotatedBody: document.getElementById("annotated-body"),
  annotatedMetaNote: document.getElementById("annotated-meta-note"),
  annotatedText: document.getElementById("annotated-text"),
  annotatedPinBtn: document.getElementById("annotated-pin-btn"),

  personaLegalBtn: document.getElementById("persona-legal-btn"),
  personaMarketerBtn: document.getElementById("persona-marketer-btn"),
  personaLegalPanel: document.getElementById("persona-legal-panel"),
  personaMarketerPanel: document.getElementById("persona-marketer-panel"),

  feedbackHistoryCard: document.getElementById("feedback-history-card"),
  feedbackHistoryTitle: document.getElementById("feedback-history-title"),
  feedbackHistoryList: document.getElementById("feedback-history-list"),

  copyReportBtn: document.getElementById("copy-report-btn"),
  exportMenuBtn: document.getElementById("export-menu-btn"),
  exportMenu: document.getElementById("export-menu"),
  approveBtn: document.getElementById("approve-btn"),
  approveBtnLabel: document.getElementById("approve-btn-label"),
  approvedNotice: document.getElementById("approved-notice"),
  refineToggleBtn: document.getElementById("refine-toggle-btn"),
  refineDrawer: document.getElementById("refine-drawer"),
  refineIterBadge: document.getElementById("refine-iter-badge"),
  refineTextarea: document.getElementById("refine-textarea"),
  refineCancelBtn: document.getElementById("refine-cancel-btn"),
  refineSubmitBtn: document.getElementById("refine-submit-btn"),

  toastContainer: document.getElementById("toast-container"),
};

// ─── Notifications & Clipboard ──────────────────────────────────────────────
function showToast(message, variant = "default") {
  const cls = variant === "ok"
    ? "toast toast--ok"
    : variant === "warn"
      ? "toast toast--warn"
      : variant === "err"
        ? "toast toast--err"
        : "toast";
  const node = el("div", { className: cls, text: message });
  dom.toastContainer.appendChild(node);
  window.setTimeout(() => {
    node.remove();
  }, 3600);
}

async function copyTextToClipboard(text, successMsg = "Скопировано в буфер обмена") {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      showToast(successMsg, "ok");
      return;
    }
  } catch (_err) {
    // fallback below
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (ok) {
      showToast(successMsg, "ok");
      return;
    }
  } catch (_err) {
    // fall through
  }
  showToast("Не удалось скопировать текст — выделите его вручную.", "warn");
}

function showInputError(title, message, { showTokenAction = false } = {}) {
  dom.inputErrorTitle.textContent = title;
  dom.inputErrorMessage.textContent = message;
  dom.errorTokenBtn.hidden = !showTokenAction;
  dom.inputErrorBanner.hidden = false;
  if (state.inputCollapsed) setInputCollapsed(false);
}

function clearInputError() {
  dom.inputErrorBanner.hidden = true;
  dom.inputErrorMessage.textContent = "";
  dom.errorTokenBtn.hidden = true;
}

// ─── Reference Sidebar & Health / Presets ───────────────────────────────────
function populateArt24Reference() {
  clearNode(dom.art24RefList);
  for (const [ruleId, label] of Object.entries(RULE_LABELS)) {
    const li = el("li", null, [
      el("span", { className: "ref-rule-title", text: label }),
      el("span", { className: "ref-rule-art", text: `${RULE_ARTICLE_REFS[ruleId]} ФЗ-38` }),
    ]);
    dom.art24RefList.appendChild(li);
  }
}

function updateKbCount(count) {
  state.kbCount = Number.isFinite(count) ? count : 0;
  dom.kbCount.textContent = String(state.kbCount);
}

async function fetchHealth() {
  dom.healthDot.className = "status-dot status-dot--loading";
  dom.healthLabel.textContent = "Проверка…";
  try {
    const resp = await fetch("/api/v1/health", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const configured = data.auth_mode && data.auth_mode !== "unconfigured";
    dom.healthDot.className = configured
      ? "status-dot status-dot--ok"
      : "status-dot status-dot--warn";
    dom.healthLabel.textContent = configured
      ? `${data.model}`
      : `${data.model} (нет ключа)`;
    dom.appVersion.textContent = `v${data.version || "—"}`;
    dom.metaMainModel.textContent = data.model || "—";
    dom.metaFastModel.textContent = data.fast_model || "—";
    updateKbCount(data.approved_reports_count ?? 0);
    state.healthMode = configured ? "ok" : "warn";
  } catch (_err) {
    dom.healthDot.className = "status-dot status-dot--err";
    dom.healthLabel.textContent = "Сервер недоступен";
    state.healthMode = "err";
  }
}

async function fetchPresets() {
  clearNode(dom.presetsContainer);
  try {
    const resp = await fetch("/api/v1/presets", {
      headers: authHeaders(),
      cache: "no-store",
    });
    if (resp.status === 401) {
      const btn = el("button", {
        type: "button",
        className: "preset-pill",
        text: "Введите Bearer-токен для загрузки пресетов",
        onClick: openTokenDialog,
      });
      dom.presetsContainer.appendChild(btn);
      return;
    }
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const presets = await resp.json();
    state.presets = Array.isArray(presets) ? presets : [];
    renderPresets();
  } catch (_err) {
    dom.presetsContainer.appendChild(
      el("span", { className: "muted", text: "Пресеты временно недоступны." }),
    );
  }
}

function renderPresets() {
  clearNode(dom.presetsContainer);
  if (state.presets.length === 0) {
    dom.presetsContainer.appendChild(el("span", { className: "muted", text: "Нет пресетов." }));
    return;
  }
  for (const preset of state.presets) {
    const isSelected = state.selectedPresetId === preset.id;
    const pill = el("button", {
      type: "button",
      className: isSelected ? "preset-pill is-selected" : "preset-pill",
      title: preset.description || "",
      text: preset.label,
      onClick: () => applyPreset(preset),
    });
    dom.presetsContainer.appendChild(pill);
  }
}

function applyPreset(preset) {
  clearInputError();
  if (preset.kind === "text") {
    state.selectedPresetId = preset.id;
    setMode("text");
    dom.inputText.value = preset.text || "";
    updateCharCount();
    showToast(`Загружен пресет: ${preset.label}`);
  } else {
    state.selectedPresetId = preset.id;
    clearImageFile(false);
    setMode("image");
    dom.imagePresetName.textContent = preset.label;
    dom.imagePresetDesc.textContent = preset.description || "docs/sample-banner.png";
    dom.imagePresetChip.hidden = false;
    showToast(`Выбран демо-баннер: ${preset.label}`);
  }
  renderPresets();
  updateRunButtonState();
}

// ─── Input Modes & File Handling ────────────────────────────────────────────
function setMode(nextMode, { focusTab = false } = {}) {
  state.mode = nextMode;
  for (const tab of dom.modeTabs) {
    const active = tab.dataset.mode === nextMode;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
    tab.setAttribute("tabindex", active ? "0" : "-1");
    if (active && focusTab) tab.focus();
  }
  for (const [key, panel] of Object.entries(dom.modePanels)) {
    panel.hidden = key !== nextMode;
  }
  updateRunButtonState();
}

function setInputCollapsed(collapsed) {
  state.inputCollapsed = collapsed;
  dom.inputCardBody.hidden = collapsed;
  dom.inputCollapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
  dom.inputCollapseBtn.textContent = collapsed ? "Развернуть форму" : "Свернуть форму";
}

function updateCharCount() {
  const len = dom.inputText.value.length;
  dom.textCharCount.textContent = `${len.toLocaleString("ru-RU")} ${pluralRu(len, "символ", "символа", "символов")}`;
}

function clearImageFile(clearPresetToo = true) {
  state.imageFile = null;
  if (state.imagePreviewUrl) {
    URL.revokeObjectURL(state.imagePreviewUrl);
    state.imagePreviewUrl = null;
  }
  dom.imagePreviewImg.removeAttribute("src");
  dom.imagePreviewWrap.hidden = true;
  dom.imageFileInput.value = "";
  if (clearPresetToo) {
    clearSelectedImagePreset();
  }
  updateRunButtonState();
}

function clearSelectedImagePreset() {
  if (state.selectedPresetId) {
    const selected = state.presets.find((p) => p.id === state.selectedPresetId);
    if (selected?.kind === "image") {
      state.selectedPresetId = null;
      renderPresets();
    }
  }
  dom.imagePresetChip.hidden = true;
  dom.imagePresetName.textContent = "";
  dom.imagePresetDesc.textContent = "";
  updateRunButtonState();
}

function acceptImageFile(file) {
  clearInputError();
  if (!file) return;
  if (!ALLOWED_IMAGE_RE.test(file.name) && !/^image\/(png|jpeg|webp|gif)$/i.test(file.type)) {
    const msg = "Поддерживаются только изображения PNG, JPG, WEBP или GIF.";
    showInputError("Неподдерживаемый формат файла", msg);
    showToast(msg, "err");
    return;
  }
  if (file.size === 0) {
    showInputError("Пустой файл", "Выбранное изображение не содержит данных.");
    return;
  }
  if (file.size > MAX_FILE_BYTES) {
    const msg = `Файл ${formatBytes(file.size)} превышает лимит 20 МБ.`;
    showInputError("Файл слишком большой", msg);
    showToast(msg, "err");
    return;
  }
  clearSelectedImagePreset();
  clearImageFile(false);
  state.imageFile = file;
  state.imagePreviewUrl = URL.createObjectURL(file);
  dom.imagePreviewImg.src = state.imagePreviewUrl;
  dom.imagePreviewName.textContent = file.name;
  dom.imagePreviewSize.textContent = formatBytes(file.size);
  dom.imagePreviewWrap.hidden = false;
  updateRunButtonState();
}

function clearPdfFile() {
  state.pdfFile = null;
  dom.pdfFileInput.value = "";
  dom.pdfChip.hidden = true;
  dom.pdfFileName.textContent = "";
  dom.pdfFileSize.textContent = "";
  updateRunButtonState();
}

function acceptPdfFile(file) {
  clearInputError();
  if (!file) return;
  if (!ALLOWED_PDF_RE.test(file.name) && file.type !== "application/pdf") {
    const msg = "Выберите файл в формате PDF (.pdf).";
    showInputError("Неподдерживаемый формат файла", msg);
    showToast(msg, "err");
    return;
  }
  if (file.size === 0) {
    showInputError("Пустой файл", "Выбранный PDF-файл не содержит данных.");
    return;
  }
  if (file.size > MAX_FILE_BYTES) {
    const msg = `PDF ${formatBytes(file.size)} превышает лимит 20 МБ.`;
    showInputError("Файл слишком большой", msg);
    showToast(msg, "err");
    return;
  }
  clearPdfFile();
  state.pdfFile = file;
  dom.pdfFileName.textContent = file.name;
  dom.pdfFileSize.textContent = formatBytes(file.size);
  dom.pdfChip.hidden = false;
  updateRunButtonState();
}

function wireDropzone(zoneEl, inputEl, onFile) {
  zoneEl.addEventListener("click", () => inputEl.click());
  zoneEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      inputEl.click();
    }
  });
  inputEl.addEventListener("change", () => {
    const file = inputEl.files && inputEl.files[0];
    if (file) onFile(file);
  });
  for (const evt of ["dragenter", "dragover"]) {
    zoneEl.addEventListener(evt, (event) => {
      event.preventDefault();
      event.stopPropagation();
      zoneEl.classList.add("is-dragover");
    });
  }
  for (const evt of ["dragleave", "drop"]) {
    zoneEl.addEventListener(evt, (event) => {
      event.preventDefault();
      event.stopPropagation();
      zoneEl.classList.remove("is-dragover");
    });
  }
  zoneEl.addEventListener("drop", (event) => {
    const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) onFile(file);
  });
}

function canRunCurrentInput() {
  if (state.running) return false;
  if (state.mode === "text") return dom.inputText.value.trim().length > 0;
  if (state.mode === "url") return dom.inputUrl.value.trim().length > 0;
  if (state.mode === "image") {
    const imgPreset = state.presets.find((p) => p.id === state.selectedPresetId && p.kind === "image");
    return Boolean(state.imageFile || imgPreset);
  }
  if (state.mode === "pdf") return Boolean(state.pdfFile);
  return false;
}

function updateRunButtonState() {
  dom.runBtn.disabled = !canRunCurrentInput();
  dom.optVariants.disabled = !dom.optIncludeRewrite.checked || state.running;
  dom.cancelRunBtn.hidden = !state.running;
  dom.runBtnLabel.textContent = state.running ? "Идёт проверка…" : "Запустить проверку";
}

function buildRequestDescriptorFromForm() {
  const includeRewrite = dom.optIncludeRewrite.checked;
  const variants = Number(dom.optVariants.value) || 3;

  if (state.mode === "text") {
    const text = dom.inputText.value.trim();
    if (!text) return null;
    return {
      mode: "text",
      text,
      url: null,
      presetId: null,
      file: null,
      filename: null,
      includeRewrite,
      variants,
      snippet: text.slice(0, 84),
    };
  }
  if (state.mode === "url") {
    const url = dom.inputUrl.value.trim();
    if (!url) return null;
    return {
      mode: "url",
      text: null,
      url,
      presetId: null,
      file: null,
      filename: null,
      includeRewrite,
      variants,
      snippet: url.slice(0, 84),
    };
  }
  if (state.mode === "image") {
    const imgPreset = state.presets.find((p) => p.id === state.selectedPresetId && p.kind === "image");
    if (state.imageFile) {
      return {
        mode: "image",
        text: null,
        url: null,
        presetId: null,
        file: state.imageFile,
        filename: state.imageFile.name,
        includeRewrite,
        variants,
        snippet: `Баннер: ${state.imageFile.name}`,
      };
    }
    if (imgPreset) {
      return {
        mode: "preset",
        text: null,
        url: null,
        presetId: imgPreset.id,
        file: null,
        filename: null,
        includeRewrite,
        variants,
        snippet: imgPreset.label,
      };
    }
    return null;
  }
  if (state.mode === "pdf" && state.pdfFile) {
    return {
      mode: "pdf",
      text: null,
      url: null,
      presetId: null,
      file: state.pdfFile,
      filename: state.pdfFile.name,
      includeRewrite,
      variants,
      snippet: `PDF: ${state.pdfFile.name}`,
    };
  }
  return null;
}

function buildFormData(descriptor, feedbackList) {
  const fd = new FormData();
  fd.append("mode", descriptor.mode);
  if (descriptor.mode === "text" && descriptor.text !== null) {
    fd.append("text", descriptor.text);
  } else if (descriptor.mode === "url" && descriptor.url !== null) {
    fd.append("url", descriptor.url);
  } else if (descriptor.mode === "preset" && descriptor.presetId !== null) {
    fd.append("preset_id", descriptor.presetId);
  } else if ((descriptor.mode === "image" || descriptor.mode === "pdf") && descriptor.file) {
    fd.append("file", descriptor.file, descriptor.filename || descriptor.file.name);
  }
  fd.append("include_rewrite", descriptor.includeRewrite ? "true" : "false");
  fd.append("variants", String(descriptor.variants || 3));
  if (Array.isArray(feedbackList) && feedbackList.length > 0) {
    fd.append("user_feedback", JSON.stringify(feedbackList));
  }
  return fd;
}

// ─── Live SSE Progress Stepper ──────────────────────────────────────────────
function resetProgressStepper(includeRewrite) {
  state.stepStates = {};
  state.checkersDone = 0;
  state.checkersTotal = 6;
  state.checkersHadFailure = false;
  dom.checkersCounter.textContent = "0/6";
  dom.progressCard.classList.remove("is-complete");
  dom.progressStageLabel.textContent = "Запуск анализа…";
  dom.progressSubMessage.textContent = "Подключение к потоку проверки";
  setProgressBar(2);

  for (const pill of dom.stagePills) {
    pill.className = "stage-pill";
    const stage = pill.dataset.stage;
    if (!includeRewrite && (stage === "editor" || stage === "verify_and_score")) {
      pill.classList.add("is-skipped");
    }
  }
}

function setProgressBar(pct) {
  const clamped = Math.max(0, Math.min(100, Math.round(pct)));
  dom.progressPct.textContent = `${clamped}%`;
  dom.progressBarFill.style.width = `${clamped}%`;
  dom.progressBarTrack.setAttribute("aria-valuenow", String(clamped));
}

function startTimer() {
  stopTimer();
  state.runStartedAt = performance.now();
  dom.progressTimer.textContent = "0.0 с";
  state.timerId = window.setInterval(() => {
    const elapsed = (performance.now() - state.runStartedAt) / 1000;
    dom.progressTimer.textContent = `${elapsed.toFixed(1)} с`;
  }, 100);
}

function stopTimer() {
  if (state.timerId !== null) {
    window.clearInterval(state.timerId);
    state.timerId = null;
  }
}

function markStep(stepKey, statusClass) {
  const pill = dom.stagePills.find((p) => p.dataset.stage === stepKey);
  if (!pill) return;
  pill.classList.remove("is-active", "is-done", "is-skipped", "is-warn");
  if (statusClass) pill.classList.add(statusClass);
  state.stepStates[stepKey] = statusClass;
}

function handleProgressEvent(evt, includeRewrite) {
  if (!evt || typeof evt !== "object") return;
  const pct = typeof evt.progress_pct === "number" ? evt.progress_pct : 0;
  setProgressBar(pct);
  dom.progressStageLabel.textContent = evt.message || "Выполняется проверка…";

  if (typeof evt.elapsed_s === "number") {
    dom.progressTimer.textContent = `${evt.elapsed_s.toFixed(1)} с`;
  }

  const stage = evt.stage;
  const detail = evt.detail || {};

  if (stage === "checkers") {
    const total = typeof detail.total === "number" ? detail.total : state.checkersTotal;
    const done = typeof detail.completed === "number" ? detail.completed : state.checkersDone;
    state.checkersTotal = total;
    state.checkersDone = done;
    if (detail.failed) state.checkersHadFailure = true;
    if (Array.isArray(detail.failed_checkers) && detail.failed_checkers.length > 0) {
      state.checkersHadFailure = true;
    }
    dom.checkersCounter.textContent = `${done}/${total}`;
  }

  if (stage === "classifier" && detail.drug_class) {
    const label = DRUG_CLASS_LABELS[detail.drug_class] || detail.drug_class;
    dom.progressSubMessage.textContent = `Категория препарата: ${label}`;
  } else if (stage === "aggregator" && typeof detail.violations_count === "number") {
    dom.progressSubMessage.textContent = `Найдено нарушений: ${detail.violations_count}`;
  } else if (stage === "verify_and_score" && typeof detail.completed === "number" && typeof detail.total === "number") {
    dom.progressSubMessage.textContent = `Проверено и оценено задач: ${detail.completed}/${detail.total}`;
  } else if (evt.status === "started") {
    dom.progressSubMessage.textContent = "Обработка этапа…";
  }

  const stepKey = STAGE_TO_STEP[stage];
  if (stage === "done") {
    for (const key of STEPPER_ORDER) {
      if (state.stepStates[key] === "is-warn") continue;
      if (!includeRewrite && (key === "editor" || key === "verify_and_score")) {
        markStep(key, "is-skipped");
      } else if (state.stepStates[key] !== "is-skipped") {
        markStep(key, "is-done");
      }
    }
    dom.progressCard.classList.add("is-complete");
    return;
  }

  if (stepKey) {
    if (stage === "checkers" && evt.status === "completed") {
      markStep("checkers", state.checkersHadFailure ? "is-warn" : "is-done");
    } else if (stage === "aggregator") {
      markStep("precedents", "is-active");
    } else if (evt.status === "completed") {
      markStep(stepKey, "is-done");
    } else {
      markStep(stepKey, "is-active");
    }
  }
}

// ─── Running Checks via SSE ─────────────────────────────────────────────────
async function executeCheck(descriptor, feedbackList = [], { onFailureRollback = null } = {}) {
  if (state.running) return;
  clearInputError();
  closeExportMenu();

  state.running = true;
  state.abortController = new AbortController();
  if (state.hideProgressTimerId !== null) {
    window.clearTimeout(state.hideProgressTimerId);
    state.hideProgressTimerId = null;
  }
  updateRunButtonState();

  resetProgressStepper(descriptor.includeRewrite);
  dom.progressCard.hidden = false;
  dom.emptyState.hidden = true;
  dom.progressCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
  startTimer();

  let streamError = null;
  let finalResult = null;
  let succeeded = false;

  try {
    const response = await fetch("/api/v1/check/stream", {
      method: "POST",
      headers: authHeaders(),
      body: buildFormData(descriptor, feedbackList),
      signal: state.abortController.signal,
    });

    if (!response.ok) {
      let detail = `Ошибка сервера (HTTP ${response.status})`;
      try {
        const body = await response.json();
        if (body && typeof body.detail === "string" && body.detail.trim()) {
          detail = body.detail;
        }
      } catch (_err) {
        // non-JSON response
      }
      if (response.status === 401) {
        showInputError("Требуется авторизация", detail, { showTokenAction: true });
        openTokenDialog();
      } else {
        showInputError(
          response.status === 413 ? "Файл слишком большой" : "Ошибка запроса",
          detail,
        );
      }
      showToast(detail, "err");
      if (onFailureRollback) onFailureRollback();
      return;
    }

    await consumeSseStream(response, ({ event, data }) => {
      let payload;
      try {
        payload = JSON.parse(data);
      } catch (_err) {
        return;
      }
      if (event === "progress") {
        handleProgressEvent(payload, descriptor.includeRewrite);
      } else if (event === "result") {
        finalResult = payload;
      } else if (event === "error") {
        streamError = payload;
      }
    });

    if (streamError) {
      const code = streamError.status_code || 500;
      const msg = streamError.detail || "Ошибка во время выполнения проверки.";
      showInputError(
        code === 401 ? "Требуется авторизация" : "Проверка завершилась с ошибкой",
        msg,
        { showTokenAction: code === 401 },
      );
      showToast(msg, "err");
      if (onFailureRollback) onFailureRollback();
      return;
    }

    if (!finalResult || !finalResult.report) {
      const msg = "Поток проверки оборвался до получения отчёта. Попробуйте повторить запрос.";
      showInputError("Неполный ответ сервера", msg);
      showToast(msg, "err");
      if (onFailureRollback) onFailureRollback();
      return;
    }

    setProgressBar(100);
    dom.progressCard.classList.add("is-complete");
    dom.progressStageLabel.textContent = `Готово за ${Number(finalResult.elapsed_s || 0).toFixed(1)} с`;
    dom.progressSubMessage.textContent = "Отчёт сформирован и добавлен в историю сессии.";

    const entry = createHistoryEntry(descriptor, finalResult, feedbackList);
    state.history.unshift(entry);
    if (state.history.length > MAX_HISTORY_ITEMS) {
      state.history.length = MAX_HISTORY_ITEMS;
    }
    state.activeEntryId = entry.id;
    state.activeVariantIdx = 0;
    state.diffModeByVariant = {};

    dom.inputCollapseBtn.hidden = false;
    setInputCollapsed(true);
    closeRefineDrawer();
    renderHistory();
    renderActiveEntry();
    succeeded = true;
    showToast(`Проверка завершена за ${Number(finalResult.elapsed_s || 0).toFixed(1)} с`, "ok");
  } catch (err) {
    if (err?.name === "AbortError") {
      showToast("Проверка отменена.", "warn");
      if (onFailureRollback) onFailureRollback();
      return;
    }
    const msg = "Не удалось связаться с локальным сервером. Проверьте, что сервер запущен.";
    showInputError("Сетевая ошибка", msg);
    showToast(msg, "err");
    if (onFailureRollback) onFailureRollback();
  } finally {
    stopTimer();
    state.running = false;
    state.abortController = null;
    updateRunButtonState();
    if (succeeded) {
      state.hideProgressTimerId = window.setTimeout(() => {
        state.hideProgressTimerId = null;
        if (!state.running && getActiveEntry()) {
          dom.progressCard.hidden = true;
        }
      }, 900);
    } else {
      dom.progressCard.hidden = true;
      dom.emptyState.hidden = Boolean(getActiveEntry());
    }
  }
}

function createHistoryEntry(descriptor, checkResult, feedbackList) {
  const report = checkResult.report;
  const counts = countBySeverity(report.violations);
  const iteration = feedbackList.length + 1;
  return {
    id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    createdAt: new Date(),
    request: { ...descriptor },
    snippet: descriptor.snippet || (report.extracted_text || "").slice(0, 84) || "Проверка креатива",
    iteration,
    result: checkResult,
    feedback: [...feedbackList],
    counts,
    isCompliant: isReportCompliant(report),
    approved: false,
    approvedPath: null,
  };
}

function getActiveEntry() {
  if (!state.activeEntryId) return null;
  return state.history.find((item) => item.id === state.activeEntryId) || null;
}

// ─── Session History Sidebar ────────────────────────────────────────────────
function renderHistory() {
  dom.historyCount.textContent = String(state.history.length);
  clearNode(dom.historyList);

  if (state.history.length === 0) {
    dom.historyList.appendChild(
      el("p", {
        className: "history-empty",
        text: "Завершённые проверки появятся здесь для быстрого переключения.",
      }),
    );
    return;
  }

  for (const entry of state.history) {
    const isActive = entry.id === state.activeEntryId;
    const drug = DRUG_CLASS_LABELS[entry.result.report.drug_class] || entry.result.report.drug_class;
    const statusBadge = entry.isCompliant
      ? el("span", { className: "badge badge--ok", text: "ОК" })
      : el("span", { className: "badge badge--critical", text: `${entry.counts.CRITICAL} крит.` });

    const badges = [statusBadge, el("span", { className: "badge badge--neutral", text: drug })];
    if (entry.iteration > 1) {
      badges.push(el("span", { className: "badge badge--neutral", text: `итер. ${entry.iteration}` }));
    }
    if (entry.approved) {
      badges.push(el("span", { className: "badge badge--ok", text: "в БЗ" }));
    }

    const btn = el("button", {
      type: "button",
      className: isActive ? "history-item is-active" : "history-item",
      role: "listitem",
      "aria-current": isActive ? "true" : null,
      onClick: () => {
        state.activeEntryId = entry.id;
        state.activeVariantIdx = 0;
        state.diffModeByVariant = {};
        closeRefineDrawer();
        renderHistory();
        renderActiveEntry();
        setSidebarOpen(false);
      },
    }, [
      el("div", { className: "history-item-top" }, [
        el("span", { text: SOURCE_KIND_LABELS[entry.result.report.source_kind] || entry.request.mode }),
        el("span", { className: "tabular", text: formatTimeShort(entry.createdAt) }),
      ]),
      el("div", { className: "history-item-snippet", text: entry.snippet }),
      el("div", { className: "history-item-badges" }, badges),
    ]);
    dom.historyList.appendChild(btn);
  }
}

// ─── Results Rendering ──────────────────────────────────────────────────────
function renderActiveEntry() {
  const entry = getActiveEntry();
  if (!entry) {
    dom.resultsView.hidden = true;
    dom.emptyState.hidden = false;
    return;
  }

  const { report, elapsed_s: elapsedS, annotated_segments: segments } = entry.result;
  const counts = countBySeverity(report.violations);
  const verdict = formatVerdict(report);
  const failed = getFailedCheckers(report);

  dom.emptyState.hidden = true;
  dom.resultsView.hidden = false;

  // Verdict Banner
  dom.verdictBanner.className = `verdict-banner verdict-banner--${verdict.tone}`;
  clearNode(dom.verdictIcon);
  if (verdict.tone === "ok") {
    dom.verdictIcon.appendChild(createSvgIcon([{ tag: "polyline", attrs: { points: "20 6 9 17 4 12" } }], 16));
  } else if (verdict.tone === "warn") {
    dom.verdictIcon.appendChild(createSvgIcon([
      { tag: "line", attrs: { x1: 12, y1: 8, x2: 12, y2: 13 } },
      { tag: "circle", attrs: { cx: 12, cy: 17, r: 0.6, fill: "currentColor" } },
    ], 16));
  } else {
    dom.verdictIcon.appendChild(createSvgIcon([
      { tag: "line", attrs: { x1: 18, y1: 6, x2: 6, y2: 18 } },
      { tag: "line", attrs: { x1: 6, y1: 6, x2: 18, y2: 18 } },
    ], 15));
  }
  dom.verdictTitle.textContent = verdict.title;
  dom.verdictDesc.textContent = verdict.desc;

  clearNode(dom.verdictMeta);
  dom.verdictMeta.appendChild(
    el("span", { className: "verdict-chip tabular", text: `За ${Number(elapsedS || 0).toFixed(1)} с` }),
  );
  if (entry.feedback.length > 0) {
    dom.verdictMeta.appendChild(
      el("span", {
        className: "verdict-chip tabular",
        text: `Итерация №${entry.iteration} · комментариев: ${entry.feedback.length}`,
      }),
    );
  }
  if (report.source_kind === "pdf" && report.metadata?.page_count) {
    dom.verdictMeta.appendChild(
      el("span", { className: "verdict-chip", text: `Страниц: ${report.metadata.page_count}` }),
    );
  }
  if (report.source_kind === "pdf" && report.metadata?.ocr_pages) {
    dom.verdictMeta.appendChild(
      el("span", { className: "verdict-chip", text: `Vision OCR: стр. ${report.metadata.ocr_pages}` }),
    );
  }

  // 4 KPI Cards (zero truncation)
  dom.kpiDrugClass.textContent = DRUG_CLASS_LABELS[report.drug_class] || report.drug_class;
  dom.kpiSourceKind.textContent = SOURCE_KIND_LABELS[report.source_kind] || report.source_kind;
  dom.kpiTotalViolations.textContent = String((report.violations || []).length);
  dom.kpiSevBreakdown.textContent = `${counts.CRITICAL} крит. · ${counts.WARNING} пред. · ${counts.RECOMMENDATION} рек.`;
  dom.kpiCriticalCount.textContent = String(counts.CRITICAL);
  dom.kpiCriticalCard.className = counts.CRITICAL > 0 ? "kpi-card kpi-card--crit" : "kpi-card";
  dom.kpiFz38Status.textContent = verdict.short;
  dom.kpiFz38Sub.textContent = isReportCompliant(report) ? "запуск без блокеров" : "требуется правка";
  dom.kpiStatusCard.className = `kpi-card kpi-card--${verdict.tone}`;

  // Partial results warning
  if (failed.length > 0) {
    dom.partialAlert.hidden = false;
    clearNode(dom.partialAlertText);
    dom.partialAlertText.appendChild(
      document.createTextNode("Не удалось выполнить следующие чекеры: "),
    );
    failed.forEach((name, idx) => {
      if (idx > 0) dom.partialAlertText.appendChild(document.createTextNode(", "));
      dom.partialAlertText.appendChild(el("code", { text: name }));
    });
    dom.partialAlertText.appendChild(
      document.createTextNode(". Отчёт содержит частичные результаты — повторите проверку для полноты."),
    );
  } else {
    dom.partialAlert.hidden = true;
  }

  // Annotated Source Text
  renderAnnotatedSource(report, segments);

  // Persona Views
  renderLegalPersona(entry);
  renderMarketerPersona(entry);
  applyPersona(state.persona);

  // Feedback History
  if (entry.feedback.length > 0) {
    dom.feedbackHistoryCard.hidden = false;
    dom.feedbackHistoryTitle.textContent = `История комментариев пользователя (${entry.feedback.length})`;
    clearNode(dom.feedbackHistoryList);
    for (const fb of entry.feedback) {
      dom.feedbackHistoryList.appendChild(el("li", { text: fb }));
    }
  } else {
    dom.feedbackHistoryCard.hidden = true;
  }

  // Approve button & notice
  dom.approveBtn.disabled = entry.approved;
  dom.approveBtnLabel.textContent = entry.approved ? "Уже сохранён" : "Сохранить в базу знаний";
  if (entry.approved && entry.approvedPath) {
    dom.approvedNotice.hidden = false;
    clearNode(dom.approvedNotice);
    dom.approvedNotice.appendChild(document.createTextNode("Отчёт добавлен в базу знаний: "));
    dom.approvedNotice.appendChild(el("code", { text: entry.approvedPath }));
  } else {
    dom.approvedNotice.hidden = true;
  }

  // Refine badge
  dom.refineIterBadge.textContent = `Итерация №${entry.iteration + 1}`;
}

function renderAnnotatedSource(report, segments) {
  if (report.source_kind === "url" && report.metadata?.truncated === "true") {
    dom.annotatedMetaNote.hidden = false;
    dom.annotatedMetaNote.textContent =
      `Лендинг обрезан до ${report.metadata.truncated_to || "?"} из ${report.metadata.original_length || "?"} символов. ` +
      "Для проверки футера или FAQ скопируйте раздел отдельно в режим «Текст».";
  } else {
    dom.annotatedMetaNote.hidden = true;
  }

  clearNode(dom.annotatedText);
  const segList = Array.isArray(segments) && segments.length > 0
    ? segments
    : (report.extracted_text ? [{ text: report.extracted_text, severity: null, violation_index: null, rule_id: null }] : []);

  if (segList.length === 0) {
    dom.annotatedText.appendChild(el("span", { className: "muted", text: "(текст отсутствует)" }));
    return;
  }

  for (const seg of segList) {
    if (!seg.severity || seg.violation_index === null || seg.violation_index === undefined) {
      dom.annotatedText.appendChild(document.createTextNode(seg.text || ""));
      continue;
    }
    const sevMeta = SEVERITY_META[seg.severity] || SEVERITY_META.WARNING;
    const ruleLabel = RULE_LABELS[seg.rule_id] || seg.rule_id || seg.severity;
    const btn = el("button", {
      type: "button",
      className: `hl ${sevMeta.hlClass}`,
      title: `${sevMeta.label}: ${ruleLabel} — нажмите для перехода к строке`,
      "aria-label": `Перейти к нарушению: ${sevMeta.label}, ${ruleLabel}`,
      dataset: { violationIndex: seg.violation_index },
      text: seg.text || "",
      onClick: () => jumpToViolationRow(seg.violation_index),
    });
    dom.annotatedText.appendChild(btn);
  }
}

function jumpToViolationRow(origIndex) {
  const activePanel = state.persona === "marketer" ? dom.personaMarketerPanel : dom.personaLegalPanel;
  const row = activePanel.querySelector(`tr[data-violation-index="${CSS.escape(String(origIndex))}"]`);
  if (!row) {
    showToast("Нарушение не найдено в текущей таблице.", "warn");
    return;
  }
  row.scrollIntoView({ behavior: "smooth", block: "center" });
  row.classList.remove("row-flash");
  // Force reflow so rapid consecutive clicks restart the flash animation.
  void row.offsetWidth;
  row.classList.add("row-flash");
}

function buildViolationsTable(violations, { includeIntent = false, includePrecedents = false } = {}) {
  const sorted = sortedViolationsWithIndex(violations);
  const colgroup = el("colgroup", null, [
    el("col", { className: "col-src" }),
    el("col", { className: "col-fix" }),
    el("col", { className: "col-cmt" }),
  ]);
  const thead = el("thead", null, [
    el("tr", null, [
      el("th", { scope: "col", text: "Исходный текст" }),
      el("th", { scope: "col", text: "Compliant вариант" }),
      el("th", { scope: "col", text: "Статья и комментарий" }),
    ]),
  ]);
  const tbody = el("tbody");

  for (const { violation: v, origIndex } of sorted) {
    const sevMeta = SEVERITY_META[v.severity] || { label: v.severity, badgeClass: "badge--neutral" };
    const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
    const artRef = RULE_ARTICLE_REFS[v.rule_id] || "";

    const commentChildren = [
      el("div", { className: "cmt-head" }, [
        el("span", { className: `badge ${sevMeta.badgeClass}`, text: sevMeta.label }),
        el("span", { className: "cmt-rule", text: ruleLabel }),
        artRef ? el("span", { className: "cmt-article", text: `${artRef} ФЗ-38` }) : null,
      ]),
      el("p", { className: "cmt-exp", text: v.explanation || "" }),
    ];

    if (includeIntent && v.intent_hypothesis) {
      commentChildren.push(
        el("div", { className: "cmt-intent" }, [
          el("strong", { text: "Замысел бренда: " }),
          document.createTextNode(v.intent_hypothesis),
        ]),
      );
    }

    if (includePrecedents && Array.isArray(v.precedents) && v.precedents.length > 0) {
      const summaryPieces = v.precedents.slice(0, 3).map((ref) => {
        const year = extractYear(ref.date);
        const base = `${ref.party || "Дело"} ${year}`.trim();
        return ref.fine_rub ? `${base} (${formatRub(ref.fine_rub)})` : base;
      });
      commentChildren.push(
        el("div", { className: "cmt-prec" }, [
          el("strong", { text: "Похожие дела: " }),
          document.createTextNode(summaryPieces.join("; ")),
        ]),
      );
    }

    const tr = el("tr", { dataset: { violationIndex: origIndex } }, [
      el("td", {
        className: v.quote ? "quote-cell" : "quote-cell--absent",
        text: v.quote ? `«${v.quote}»` : "(отсутствует в креативе)",
      }),
      el("td", { text: v.suggested_fix || "—" }),
      el("td", null, commentChildren),
    ]);
    tbody.appendChild(tr);
  }

  return el("div", { className: "table-wrap" }, [
    el("table", { className: "violations-table" }, [colgroup, thead, tbody]),
  ]);
}

function buildPrecedentCard(ref) {
  const safeUrl = safeHttpUrl(ref.url);
  const year = extractYear(ref.date);
  const sourceLabel = ref.source === "fas" ? "ФАС" : "База знаний";

  const metaParts = [
    el("span", { className: "badge badge--neutral", text: sourceLabel }),
    year ? el("span", { className: "tabular", text: ref.date || year }) : null,
    ref.fine_rub ? el("span", { className: "fine-pill tabular", text: `Штраф ${formatRub(ref.fine_rub)}` }) : null,
  ];

  const cardChildren = [
    el("div", { className: "prec-card-top" }, [
      el("span", { className: "prec-party", text: ref.party || ref.case_id || "Решение" }),
    ]),
    el("div", { className: "prec-meta-row" }, metaParts),
    ref.short_quote ? el("p", { className: "prec-quote", text: `«${ref.short_quote}»` }) : null,
  ];

  if (safeUrl) {
    cardChildren.push(
      el("a", {
        className: "prec-link",
        href: safeUrl,
        target: "_blank",
        rel: "noopener noreferrer",
        text: "Источник ↗",
      }),
    );
  }

  return el("article", { className: "prec-card" }, cardChildren);
}

// ─── Legal Persona View ─────────────────────────────────────────────────────
function renderLegalPersona(entry) {
  const report = entry.result.report;
  const counts = countBySeverity(report.violations);
  clearNode(dom.personaLegalPanel);

  // Severity summary row
  dom.personaLegalPanel.appendChild(
    el("div", { className: "sev-grid" }, [
      el("div", { className: "sev-card sev-card--crit" }, [
        el("div", null, [
          el("span", { className: "sev-card-label", text: "Блокеры запуска" }),
          el("span", { className: "sev-card-desc", text: "CRITICAL — высокий риск штрафа ФАС" }),
        ]),
        el("span", { className: "sev-card-num tabular", text: String(counts.CRITICAL) }),
      ]),
      el("div", { className: "sev-card sev-card--warn" }, [
        el("div", null, [
          el("span", { className: "sev-card-label", text: "Рискованные" }),
          el("span", { className: "sev-card-desc", text: "WARNING — нужна юр. проверка" }),
        ]),
        el("span", { className: "sev-card-num tabular", text: String(counts.WARNING) }),
      ]),
      el("div", { className: "sev-card sev-card--rec" }, [
        el("div", null, [
          el("span", { className: "sev-card-label", text: "Стилистические" }),
          el("span", { className: "sev-card-desc", text: "RECOMMENDATION — на усмотрение" }),
        ]),
        el("span", { className: "sev-card-num tabular", text: String(counts.RECOMMENDATION) }),
      ]),
    ]),
  );

  // Prioritized Violations Table
  const tableCard = el("section", { className: "card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Нарушения (по приоритету)" }),
      el("p", { className: "section-sub", text: "Статьи ФЗ-38 и ссылки на похожие решения ФАС" }),
    ]),
  ]);
  if (Array.isArray(report.violations) && report.violations.length > 0) {
    tableCard.appendChild(
      buildViolationsTable(report.violations, { includeIntent: false, includePrecedents: true }),
    );
  } else {
    tableCard.appendChild(
      el("p", { className: "muted", text: "Нарушений по ст. 24 ФЗ-38 не выявлено." }),
    );
  }
  dom.personaLegalPanel.appendChild(tableCard);

  // Expanded FAS Precedent Cards for CRITICAL violations
  const withPrecedents = (report.violations || []).filter(
    (v) => v.severity === "CRITICAL" && Array.isArray(v.precedents) && v.precedents.length > 0,
  );
  if (withPrecedents.length > 0) {
    const groups = el("div", { className: "precedent-groups" });
    for (const v of withPrecedents) {
      const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
      const artRef = RULE_ARTICLE_REFS[v.rule_id] || "";
      const cardsGrid = el("div", { className: "prec-cards" });
      for (const ref of v.precedents) {
        cardsGrid.appendChild(buildPrecedentCard(ref));
      }
      groups.appendChild(
        el("div", { className: "prec-group" }, [
          el("div", { className: "prec-group-head" }, [
            el("span", { className: "badge badge--critical", text: "КРИТИЧНО" }),
            el("strong", { text: ruleLabel }),
            artRef ? el("span", { className: "cmt-article", text: `${artRef} · прецедентов: ${v.precedents.length}` }) : null,
          ]),
          v.quote ? el("blockquote", { className: "prec-group-quote", text: `«${v.quote}»` }) : null,
          cardsGrid,
        ]),
      );
    }
    dom.personaLegalPanel.appendChild(
      el("section", { className: "card" }, [
        el("div", { className: "section-head" }, [
          el("h3", { className: "section-title", text: "Прецеденты ФАС по критичным нарушениям" }),
          el("p", { className: "section-sub", text: "Из базы решений ФАС и утверждённых внутренних отчётов" }),
        ]),
        groups,
      ]),
    );
  }

  // Collapsed Rewrites (secondary for Legal)
  const variants = Array.isArray(report.rewrite_variants) ? report.rewrite_variants : [];
  if (variants.length > 0 || report.rewritten_text) {
    const countLabel = variants.length > 0 ? variants.length : 1;
    const body = el("div", { className: "collapse-body" });
    if (variants.length > 0) {
      for (const variant of variants) {
        const frameLabel = FRAME_LABELS[variant.frame] || variant.frame;
        const total = variant.quality_score ? variant.quality_score.total : null;
        const tone = scoreToneClass(total);
        body.appendChild(
          el("article", { className: "variant-card" }, [
            el("div", { className: "variant-head" }, [
              el("div", { className: "variant-status-row" }, [
                el("strong", { text: frameLabel }),
                el("span", {
                  className: variant.compliance_passed ? "badge badge--ok" : "badge badge--warning",
                  text: variant.compliance_passed
                    ? "Прошёл проверку"
                    : `Остаточных нарушений: ${variant.recheck_violations?.length || 0}`,
                }),
              ]),
              el("div", { className: "variant-status-row" }, [
                el("span", { className: `score-pill score-pill--${tone}`, text: total !== null ? `${total}/100` : "—/100" }),
                el("button", {
                  type: "button",
                  className: "ghost-btn ghost-btn--sm",
                  text: "Копировать",
                  onClick: () => copyTextToClipboard(variant.text, `Вариант «${frameLabel}» скопирован`),
                }),
              ]),
            ]),
            el("div", { className: "variant-text-box", text: variant.text }),
          ]),
        );
      }
    } else {
      body.appendChild(el("div", { className: "variant-text-box", text: report.rewritten_text }));
    }

    const details = el("details", null, [
      el("summary", { className: "ref-summary" }, [
        el("span", { text: `Compliant-переписанные варианты (${countLabel}) — справочно` }),
        createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 16),
      ]),
      body,
    ]);
    dom.personaLegalPanel.appendChild(el("section", { className: "card collapse-card" }, [details]));
  }
}

// ─── Brand-Manager Persona View ─────────────────────────────────────────────
function renderScoreBreakdown(score) {
  if (!score || !score.breakdown) {
    return el("p", {
      className: "muted",
      text: "Оценка качества недоступна (сбой scoring-пасса).",
    });
  }
  const grid = el("div", { className: "score-grid" });
  for (const criterion of SCORE_CRITERIA) {
    const val = typeof score.breakdown[criterion.key] === "number"
      ? score.breakdown[criterion.key]
      : 0;
    const pct = Math.max(0, Math.min(100, (val / 20) * 100));
    const fillClass = val >= 14
      ? "score-bar-fill"
      : val >= 10
        ? "score-bar-fill score-bar-fill--mid"
        : "score-bar-fill score-bar-fill--low";

    grid.appendChild(
      el("div", { className: "score-bar-item" }, [
        el("div", { className: "score-bar-head" }, [
          el("span", { className: "score-bar-label", text: criterion.label }),
          el("span", { className: "score-bar-val tabular", text: `${val}/20` }),
        ]),
        el("div", {
          className: "score-bar-track",
          role: "meter",
          "aria-label": criterion.label,
          "aria-valuemin": "0",
          "aria-valuemax": "20",
          "aria-valuenow": String(val),
        }, [
          el("div", { className: fillClass, style: `width: ${pct}%;` }),
        ]),
      ]),
    );
  }
  return grid;
}

function renderDiffTokens(tokens, fallbackText) {
  const box = el("div", { className: "variant-text-box" });
  if (!Array.isArray(tokens) || tokens.length === 0) {
    box.textContent = fallbackText || "";
    return box;
  }
  for (const tok of tokens) {
    if (tok.op === "delete") {
      box.appendChild(el("del", { className: "diff-del", text: tok.text || "" }));
    } else if (tok.op === "insert") {
      box.appendChild(el("ins", { className: "diff-ins", text: tok.text || "" }));
    } else {
      box.appendChild(document.createTextNode(tok.text || ""));
    }
  }
  return box;
}

function renderMarketerPersona(entry) {
  const report = entry.result.report;
  const diffs = entry.result.variant_diffs || {};
  const variants = Array.isArray(report.rewrite_variants) ? report.rewrite_variants : [];
  clearNode(dom.personaMarketerPanel);

  // 1. Rewrite Variants FIRST
  const variantsCard = el("section", { className: "card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Compliant-варианты переписки" }),
      el("p", { className: "section-sub", text: "Выберите рамку под tone-of-voice бренда, сравните правки и скопируйте" }),
    ]),
  ]);

  if (variants.length > 0) {
    if (state.activeVariantIdx >= variants.length) state.activeVariantIdx = 0;

    const tabsRow = el("div", { className: "variant-tabs", role: "tablist", "aria-label": "Варианты переписки" });
    variants.forEach((variant, idx) => {
      const frameLabel = FRAME_LABELS[variant.frame] || variant.frame;
      const total = variant.quality_score ? variant.quality_score.total : null;
      const isSelected = idx === state.activeVariantIdx;
      tabsRow.appendChild(
        el("button", {
          type: "button",
          className: isSelected ? "variant-tab is-active" : "variant-tab",
          role: "tab",
          "aria-selected": isSelected ? "true" : "false",
          onClick: () => {
            state.activeVariantIdx = idx;
            renderMarketerPersona(entry);
          },
        }, [
          el("span", { text: frameLabel }),
          el("span", { className: "variant-tab-score tabular", text: total !== null ? `${total}/100` : "—" }),
        ]),
      );
    });
    variantsCard.appendChild(tabsRow);

    const activeVariant = variants[state.activeVariantIdx];
    const frameKey = String(activeVariant.frame);
    const frameLabel = FRAME_LABELS[frameKey] || frameKey;
    const total = activeVariant.quality_score ? activeVariant.quality_score.total : null;
    const tone = scoreToneClass(total);
    const showDiff = Boolean(state.diffModeByVariant[frameKey]);

    const card = el("article", { className: "variant-card" });

    // Top status & score row
    card.appendChild(
      el("div", { className: "variant-head" }, [
        el("div", { className: "variant-status-row" }, [
          el("strong", { text: frameLabel }),
          el("span", {
            className: activeVariant.compliance_passed ? "badge badge--ok" : "badge badge--warning",
            text: activeVariant.compliance_passed
              ? "Прошёл compliance-проверку"
              : `Остаточных нарушений: ${activeVariant.recheck_violations?.length || 0}`,
          }),
        ]),
        el("span", {
          className: `score-pill score-pill--${tone} tabular`,
          text: total !== null ? `Оценка: ${total}/100` : "Оценка: —/100",
        }),
      ]),
    );

    // 5-bar horizontal criterion breakdown + notes
    card.appendChild(renderScoreBreakdown(activeVariant.quality_score));
    if (activeVariant.quality_score?.notes) {
      card.appendChild(el("p", { className: "score-notes", text: activeVariant.quality_score.notes }));
    }

    // Toolbar: Diff toggle + Copy button
    const toolbar = el("div", { className: "variant-toolbar" }, [
      el("div", { className: "diff-toggle", role: "group", "aria-label": "Режим отображения варианта" }, [
        el("button", {
          type: "button",
          className: !showDiff ? "diff-toggle-btn is-active" : "diff-toggle-btn",
          "aria-pressed": !showDiff ? "true" : "false",
          text: "Текст",
          onClick: () => {
            state.diffModeByVariant[frameKey] = false;
            renderMarketerPersona(entry);
          },
        }),
        el("button", {
          type: "button",
          className: showDiff ? "diff-toggle-btn is-active" : "diff-toggle-btn",
          "aria-pressed": showDiff ? "true" : "false",
          text: "Сравнить с оригиналом",
          onClick: () => {
            state.diffModeByVariant[frameKey] = true;
            renderMarketerPersona(entry);
          },
        }),
      ]),
      el("button", {
        type: "button",
        className: "secondary-btn",
        text: "Копировать вариант",
        onClick: () => copyTextToClipboard(activeVariant.text, `Вариант «${frameLabel}» скопирован`),
      }),
    ]);
    card.appendChild(toolbar);

    // Text or word-level Diff view
    if (showDiff) {
      const tokens = diffs[frameKey];
      card.appendChild(
        el("div", { className: "diff-legend" }, [
          el("span", null, [el("del", { className: "diff-del", text: "удалено" })]),
          el("span", null, [el("ins", { className: "diff-ins", text: "добавлено" })]),
        ]),
      );
      if (Array.isArray(tokens) && tokens.length > 0) {
        card.appendChild(renderDiffTokens(tokens, activeVariant.text));
      } else {
        card.appendChild(el("p", { className: "muted", text: "Дифф для этого варианта недоступен — показан итоговый текст." }));
        card.appendChild(el("div", { className: "variant-text-box", text: activeVariant.text }));
      }
    } else {
      card.appendChild(el("div", { className: "variant-text-box", text: activeVariant.text }));
    }

    // Residual violations if any
    if (!activeVariant.compliance_passed && Array.isArray(activeVariant.recheck_violations) && activeVariant.recheck_violations.length > 0) {
      const rvList = el("ul", { className: "residual-list" });
      for (const rv of activeVariant.recheck_violations) {
        const rvLabel = RULE_LABELS[rv.rule_id] || rv.rule_id;
        rvList.appendChild(
          el("li", null, [
            el("strong", { text: `[${rv.severity}] ${rvLabel}` }),
            rv.quote ? document.createTextNode(` — «${rv.quote}»`) : null,
            rv.explanation ? el("div", { className: "muted", text: rv.explanation }) : null,
          ]),
        );
      }
      card.appendChild(
        el("details", { className: "residual-details" }, [
          el("summary", { className: "ref-summary" }, [
            el("span", { text: `Остаточные нарушения (${activeVariant.recheck_violations.length})` }),
            createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 15),
          ]),
          rvList,
        ]),
      );
    }

    // Per-variant feedback
    const fbTextarea = el("textarea", {
      className: "text-input text-input--sm",
      rows: "2",
      placeholder: "Например: «Сделайте формулировку короче и теплее».",
      "aria-label": `Комментарий по варианту ${frameLabel}`,
    });
    const fbSubmit = el("button", {
      type: "button",
      className: "primary-btn",
      disabled: true,
      text: "Доработать с этим комментарием",
      onClick: () => {
        const comment = fbTextarea.value.trim();
        if (!comment) return;
        const tagged = `[вариант ${frameKey}-led] ${comment}`;
        runRefinement(entry, tagged);
      },
    });
    fbTextarea.addEventListener("input", () => {
      fbSubmit.disabled = !fbTextarea.value.trim() || state.running;
    });

    card.appendChild(
      el("details", { className: "variant-feedback-details" }, [
        el("summary", { className: "ref-summary" }, [
          el("span", { text: "Доработать этот вариант" }),
          createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 15),
        ]),
        el("div", { className: "variant-feedback-form" }, [
          fbTextarea,
          el("div", { className: "variant-feedback-actions" }, [fbSubmit]),
        ]),
      ]),
    );

    variantsCard.appendChild(card);
  } else if (report.rewritten_text) {
    variantsCard.appendChild(el("div", { className: "variant-text-box", text: report.rewritten_text }));
  } else if (Array.isArray(report.violations) && report.violations.length > 0) {
    variantsCard.appendChild(
      el("p", {
        className: "muted",
        text: "Переписка не запускалась (опция «Сгенерировать compliant-варианты» была отключена). Включите её и перезапустите проверку.",
      }),
    );
  } else {
    variantsCard.appendChild(
      el("p", {
        className: "muted",
        text: "Нарушений не обнаружено — переписывать текст не требуется.",
      }),
    );
  }
  dom.personaMarketerPanel.appendChild(variantsCard);

  // 2. Violations table with intent_hypothesis
  const tableCard = el("section", { className: "card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Что менять в исходнике" }),
      el("p", { className: "section-sub", text: "Фокус на «было → стало» и коммерческом замысле бренда" }),
    ]),
  ]);
  if (Array.isArray(report.violations) && report.violations.length > 0) {
    tableCard.appendChild(
      buildViolationsTable(report.violations, { includeIntent: true, includePrecedents: false }),
    );
  } else {
    tableCard.appendChild(el("p", { className: "muted", text: "Нарушений не найдено — можно готовить к запуску." }));
  }
  dom.personaMarketerPanel.appendChild(tableCard);

  // 3. Collapsed precedents
  const withPrecedents = (report.violations || []).filter(
    (v) => v.severity === "CRITICAL" && Array.isArray(v.precedents) && v.precedents.length > 0,
  );
  if (withPrecedents.length > 0) {
    const totalPrec = withPrecedents.reduce((sum, v) => sum + v.precedents.length, 0);
    const body = el("div", { className: "collapse-body" });
    for (const v of withPrecedents) {
      const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
      const cardsGrid = el("div", { className: "prec-cards" });
      for (const ref of v.precedents) cardsGrid.appendChild(buildPrecedentCard(ref));
      body.appendChild(el("div", null, [el("strong", { text: ruleLabel }), cardsGrid]));
    }
    dom.personaMarketerPanel.appendChild(
      el("section", { className: "card collapse-card" }, [
        el("details", null, [
          el("summary", { className: "ref-summary" }, [
            el("span", { text: `Прецеденты ФАС по этим нарушениям (${totalPrec})` }),
            createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 16),
          ]),
          body,
        ]),
      ]),
    );
  }

  // 4. Collapsed referenced articles
  if (Array.isArray(report.violations) && report.violations.length > 0) {
    const seen = new Set();
    const list = el("ul", { className: "ref-article-list" });
    for (const v of report.violations) {
      if (seen.has(v.rule_id)) continue;
      seen.add(v.rule_id);
      list.appendChild(
        el("li", null, [
          el("strong", { text: RULE_LABELS[v.rule_id] || v.rule_id }),
          document.createTextNode(` — ${RULE_ARTICLE_REFS[v.rule_id] || ""} ФЗ-38`),
        ]),
      );
    }
    dom.personaMarketerPanel.appendChild(
      el("section", { className: "card collapse-card" }, [
        el("details", null, [
          el("summary", { className: "ref-summary" }, [
            el("span", { text: "Подпункты ст. 24 ФЗ-38 в этом отчёте" }),
            createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 16),
          ]),
          el("div", { className: "collapse-body" }, [list]),
        ]),
      ]),
    );
  }
}

// ─── Persona Switcher ───────────────────────────────────────────────────────
function applyPersona(persona) {
  state.persona = persona === "marketer" ? "marketer" : "legal";
  savePersona(state.persona);
  const isLegal = state.persona === "legal";

  dom.personaLegalBtn.classList.toggle("is-active", isLegal);
  dom.personaLegalBtn.setAttribute("aria-selected", isLegal ? "true" : "false");
  dom.personaLegalBtn.setAttribute("tabindex", isLegal ? "0" : "-1");

  dom.personaMarketerBtn.classList.toggle("is-active", !isLegal);
  dom.personaMarketerBtn.setAttribute("aria-selected", !isLegal ? "true" : "false");
  dom.personaMarketerBtn.setAttribute("tabindex", !isLegal ? "0" : "-1");

  dom.personaLegalPanel.hidden = !isLegal;
  dom.personaMarketerPanel.hidden = isLegal;
}

// ─── Refinement, Approve, and Export Actions ────────────────────────────────
function openRefineDrawer() {
  dom.refineDrawer.hidden = false;
  dom.refineToggleBtn.setAttribute("aria-expanded", "true");
  dom.refineTextarea.focus();
}

function closeRefineDrawer() {
  dom.refineDrawer.hidden = true;
  dom.refineToggleBtn.setAttribute("aria-expanded", "false");
  dom.refineTextarea.value = "";
  dom.refineSubmitBtn.disabled = true;
}

function runRefinement(entry, commentText) {
  if (!entry || !commentText || state.running) return;
  const nextFeedback = [...entry.feedback, commentText];
  const descriptor = {
    ...entry.request,
    // Preserve the entry's includeRewrite setting when refining via feedback.
    includeRewrite: entry.request.includeRewrite,
  };
  executeCheck(descriptor, nextFeedback, {
    onFailureRollback: () => {
      // entry.feedback is immutable so rollback is automatic if request fails.
    },
  });
}

async function handleApprove() {
  const entry = getActiveEntry();
  if (!entry || entry.approved) return;

  const isActive = () => getActiveEntry()?.id === entry.id;
  dom.approveBtn.disabled = true;
  dom.approveBtnLabel.textContent = "Сохранение…";
  try {
    const resp = await fetch("/api/v1/reports/approve", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ report: entry.result.report, feedback: entry.feedback }),
    });
    if (resp.status === 401) {
      if (isActive()) {
        dom.approveBtn.disabled = false;
        dom.approveBtnLabel.textContent = "Сохранить в базу знаний";
      }
      showToast("Требуется Bearer-токен для сохранения отчёта.", "err");
      openTokenDialog();
      return;
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        if (body?.detail) detail = body.detail;
      } catch (_err) {
        // ignore
      }
      throw new Error(detail);
    }
    const data = await resp.json();
    entry.approved = true;
    entry.approvedPath = data.saved_path || "saved";
    if (typeof data.approved_reports_count === "number") {
      updateKbCount(data.approved_reports_count);
    }
    renderHistory();
    if (isActive()) {
      renderActiveEntry();
    }
    showToast("Отчёт сохранён в базу знаний", "ok");
  } catch (err) {
    if (isActive()) {
      dom.approveBtn.disabled = false;
      dom.approveBtnLabel.textContent = "Сохранить в базу знаний";
    }
    showToast(`Не удалось сохранить отчёт: ${err?.message || "ошибка"}`, "err");
  }
}

function toggleExportMenu() {
  const nextOpen = dom.exportMenu.hidden;
  dom.exportMenu.hidden = !nextOpen;
  dom.exportMenuBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
}

function closeExportMenu() {
  dom.exportMenu.hidden = true;
  dom.exportMenuBtn.setAttribute("aria-expanded", "false");
}

async function handleExport(format) {
  closeExportMenu();
  const entry = getActiveEntry();
  if (!entry) return;

  try {
    const resp = await fetch("/api/v1/reports/export", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        report: entry.result.report,
        feedback: entry.feedback,
        format,
      }),
    });
    if (resp.status === 401) {
      showToast("Требуется Bearer-токен для экспорта отчёта.", "err");
      openTokenDialog();
      return;
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        if (body?.detail) detail = body.detail;
      } catch (_err) {
        // ignore
      }
      throw new Error(detail);
    }

    const blob = await resp.blob();
    const disp = resp.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/i);
    const filename = match ? match[1] : `compliance-report.${format}`;

    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(`Файл ${filename} скачан`, "ok");
  } catch (err) {
    showToast(`Ошибка экспорта: ${err?.message || "неизвестная ошибка"}`, "err");
  }
}

// ─── Token Dialog & Mobile Sidebar ──────────────────────────────────────────
function openTokenDialog() {
  dom.tokenInput.value = getStoredToken();
  if (typeof dom.tokenDialog.showModal === "function") {
    dom.tokenDialog.showModal();
  }
}

function setSidebarOpen(open) {
  dom.sidebar.classList.toggle("is-open", open);
  dom.sidebarBackdrop.hidden = !open;
  dom.sidebarToggle.setAttribute("aria-expanded", open ? "true" : "false");
}

// ─── Event Wiring ───────────────────────────────────────────────────────────
function bindEvents() {
  dom.themeToggle.addEventListener("click", toggleTheme);

  dom.sidebarToggle.addEventListener("click", () => {
    setSidebarOpen(!dom.sidebar.classList.contains("is-open"));
  });
  dom.sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));

  dom.tokenBtn.addEventListener("click", openTokenDialog);
  dom.errorTokenBtn.addEventListener("click", openTokenDialog);
  dom.tokenCloseBtn.addEventListener("click", () => dom.tokenDialog.close());
  dom.tokenClearBtn.addEventListener("click", () => {
    setStoredToken("");
    dom.tokenInput.value = "";
    dom.tokenDialog.close();
    showToast("Токен сброшен");
    fetchPresets();
  });
  dom.tokenForm.addEventListener("submit", (event) => {
    event.preventDefault();
    setStoredToken(dom.tokenInput.value);
    dom.tokenDialog.close();
    clearInputError();
    showToast("Bearer-токен сохранён для текущей вкладки", "ok");
    fetchPresets();
  });

  dom.inputCollapseBtn.addEventListener("click", () => {
    setInputCollapsed(!state.inputCollapsed);
  });

  // Segmented input tabs + keyboard arrows
  dom.modeTabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => setMode(tab.dataset.mode));
    tab.addEventListener("keydown", (event) => {
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        const dir = event.key === "ArrowRight" ? 1 : -1;
        const nextTab = dom.modeTabs[(idx + dir + dom.modeTabs.length) % dom.modeTabs.length];
        setMode(nextTab.dataset.mode, { focusTab: true });
      }
    });
  });

  dom.inputText.addEventListener("input", () => {
    updateCharCount();
    if (state.selectedPresetId) {
      const selected = state.presets.find((p) => p.id === state.selectedPresetId);
      if (selected?.kind === "text" && selected.text !== dom.inputText.value) {
        state.selectedPresetId = null;
        renderPresets();
      }
    }
    updateRunButtonState();
  });
  dom.inputText.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && canRunCurrentInput()) {
      event.preventDefault();
      const descriptor = buildRequestDescriptorFromForm();
      if (descriptor) executeCheck(descriptor, []);
    }
  });

  dom.inputUrl.addEventListener("input", updateRunButtonState);
  dom.inputUrl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && canRunCurrentInput()) {
      event.preventDefault();
      const descriptor = buildRequestDescriptorFromForm();
      if (descriptor) executeCheck(descriptor, []);
    }
  });

  wireDropzone(dom.imageDropzone, dom.imageFileInput, acceptImageFile);
  dom.clearImageFile.addEventListener("click", () => clearImageFile(false));
  dom.clearImagePreset.addEventListener("click", clearSelectedImagePreset);

  wireDropzone(dom.pdfDropzone, dom.pdfFileInput, acceptPdfFile);
  dom.clearPdfFile.addEventListener("click", clearPdfFile);

  dom.inputErrorClose.addEventListener("click", clearInputError);
  dom.optIncludeRewrite.addEventListener("change", updateRunButtonState);

  dom.runBtn.addEventListener("click", () => {
    const descriptor = buildRequestDescriptorFromForm();
    if (descriptor) executeCheck(descriptor, []);
  });

  dom.cancelRunBtn.addEventListener("click", () => {
    if (state.abortController) {
      state.abortController.abort();
    }
  });

  // Annotated panel toggle & pin
  dom.annotatedToggle.addEventListener("click", () => {
    const expanded = dom.annotatedToggle.getAttribute("aria-expanded") === "true";
    dom.annotatedToggle.setAttribute("aria-expanded", expanded ? "false" : "true");
    dom.annotatedBody.hidden = expanded;
  });
  dom.annotatedPinBtn.addEventListener("click", () => {
    state.annotatedPinned = !state.annotatedPinned;
    dom.annotatedPanel.classList.toggle("is-pinned", state.annotatedPinned);
    dom.annotatedPinBtn.setAttribute("aria-pressed", state.annotatedPinned ? "true" : "false");
    dom.annotatedPinBtn.textContent = state.annotatedPinned ? "Открепить" : "Закрепить";
  });

  // Persona switcher + arrow keys
  const personaTabs = [dom.personaLegalBtn, dom.personaMarketerBtn];
  personaTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => applyPersona(btn.dataset.persona));
    btn.addEventListener("keydown", (event) => {
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        const next = personaTabs[(idx + 1) % personaTabs.length];
        applyPersona(next.dataset.persona);
        next.focus();
      }
    });
  });

  // Action bar
  dom.copyReportBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (!entry) return;
    const text = formatPlainTextReport(entry.result.report, entry.feedback);
    copyTextToClipboard(text, "Полный отчёт скопирован");
  });

  dom.exportMenuBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleExportMenu();
  });
  for (const item of dom.exportMenu.querySelectorAll("[data-export-format]")) {
    item.addEventListener("click", () => handleExport(item.dataset.exportFormat));
  }
  document.addEventListener("click", (event) => {
    if (!dom.exportMenu.hidden && !dom.exportMenu.contains(event.target) && event.target !== dom.exportMenuBtn) {
      closeExportMenu();
    }
  });

  dom.approveBtn.addEventListener("click", handleApprove);

  dom.refineToggleBtn.addEventListener("click", () => {
    if (dom.refineDrawer.hidden) {
      openRefineDrawer();
    } else {
      closeRefineDrawer();
    }
  });
  dom.refineCancelBtn.addEventListener("click", closeRefineDrawer);
  dom.refineTextarea.addEventListener("input", () => {
    dom.refineSubmitBtn.disabled = !dom.refineTextarea.value.trim() || state.running;
  });
  dom.refineSubmitBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    const comment = dom.refineTextarea.value.trim();
    if (!entry || !comment) return;
    runRefinement(entry, comment);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeExportMenu();
      setSidebarOpen(false);
    }
  });
}

// ─── Bootstrap ──────────────────────────────────────────────────────────────
function init() {
  populateArt24Reference();
  applyPersona(state.persona);
  updateCharCount();
  updateRunButtonState();
  bindEvents();
  fetchHealth();
  fetchPresets();
}

init();
