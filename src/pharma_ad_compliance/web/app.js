/* Комплаенс рекламы ЛС — Zero-Build Offline Web UI (no CDN, strict DOM nodes only) */

const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 МБ
const MAX_BATCH_FILES = 20;
const MAX_BATCH_TOTAL_BYTES = 100 * 1024 * 1024; // 100 МБ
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
  OHLP_MISMATCH: "Расхождение с ОХЛП / ИМП",
  BRAND_STOPWORD: "Запрещённое стоп-слово бренда",
  ART5_COMPARISON: "Некорректное сравнение / превосходство",
  ART25_BAD: "Нарушение требований к рекламе БАД",
  ART18_1_ERIR: "Отсутствует маркировка рекламы / ЕРИР",
  ART24_DISCLAIMER_AREA: "Недостаточная площадь / контраст предупреждения",
};

const RULE_ARTICLE_REFS = {
  ART24_P1_MINORS: "ст. 24 ч. 1 п. 1",
  ART24_P2_SPECIFIC_CASES: "ст. 24 ч. 1 п. 2",
  ART24_P3_NO_SIDE_EFFECTS: "ст. 24 ч. 1 п. 8",
  ART24_P4_DOCTOR_RECOMMENDATION: "ст. 24 ч. 1 п. 4",
  ART24_P5_MANDATORY_DISCLAIMER: "ст. 24 ч. 7",
  ART24_OTHER: "ст. 24 (различные подпункты)",
  OHLP_MISMATCH: "ст. 24 ч. 6 (ОХЛП / ИМП)",
  BRAND_STOPWORD: "редполитика бренда (MLR)",
  ART5_COMPARISON: "ст. 5 ч. 2 п. 1, ч. 3 п. 1",
  ART25_BAD: "ст. 25 ч. 1",
  ART18_1_ERIR: "ст. 18.1",
  ART24_DISCLAIMER_AREA: "ст. 24 ч. 7 (площадь ≥ 5%)",
};

const CHECKER_LABELS = {
  art24_p1_minors: "Обращение к несовершеннолетним (ст. 24)",
  art24_p2_specific_cases: "Случаи излечения (ст. 24)",
  art24_p3_no_side_effects: "Гарантии безопасности (ст. 24)",
  art24_p4_doctor_recommendation: "Рекомендации врачей (ст. 24)",
  art24_p5_mandatory_disclaimer: "Обязательное предупреждение (ст. 24)",
  art24_other: "Прочие нормы ст. 24 ФЗ-38",
  art5_comparisons: "Сравнения и превосходство (ст. 5)",
  art25_supplements: "Правила рекламы БАД (ст. 25)",
  art18_1_erir: "Маркировка рекламы / ЕРИР (ст. 18.1)",
  ohlp_matcher: "Сверка с ОХЛП и стоп-словами",
  banner_geometry: "Площадь и контраст дисклеймера",
};

function formatCheckerName(slug) {
  return CHECKER_LABELS[slug] || slug;
}

const ROLE_LEVEL = {
  author: 1,
  reviewer: 2,
  admin: 3,
};

const ROLE_LABELS = {
  author: "Автор",
  reviewer: "Медсоветник · Юрист",
  admin: "Администратор",
};

const DRUG_CLASS_LABELS = {
  RX: "Рецептурный (Rx)",
  OTC: "Безрецептурный (OTC)",
  BAD: "БАД",
  UNKNOWN: "Не определена",
};

const SOURCE_KIND_LABELS = {
  text: "Текст",
  image: "Баннер (распознавание текста)",
  url: "Ссылка",
  pdf: "PDF-документ",
  docx: "DOCX-документ",
  pptx: "PPTX-презентация",
  batch: "Пакет баннеров",
};

const FRAME_LABELS = {
  mechanism: "Механизм действия",
  jtbd: "Сценарий применения",
  benefit: "Польза для пациента",
};

const SEVERITY_META = {
  CRITICAL: { label: "КРИТИЧНО", rank: 0, badgeClass: "badge--critical", hlClass: "hl-critical" },
  WARNING: { label: "ПРЕДУПРЕЖДЕНИЕ", rank: 1, badgeClass: "badge--warning", hlClass: "hl-warning" },
  RECOMMENDATION: { label: "РЕКОМЕНДАЦИЯ", rank: 2, badgeClass: "badge--recommendation", hlClass: "hl-recommendation" },
};

const SCORE_CRITERIA = [
  { key: "concreteness", label: "Конкретность" },
  { key: "mechanism", label: "Механизм" },
  { key: "jtbd", label: "Сценарий" },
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

function formatRuleSource(ruleId, drugClass = null) {
  // BRAND_STOPWORD is internal MLR policy, not a statutory FZ-38 clause.
  if (ruleId === "BRAND_STOPWORD") return "редполитика бренда (MLR)";
  if (ruleId === "ART24_DISCLAIMER_AREA" && drugClass === "BAD") {
    return "ст. 25 ч. 1.1 (площадь ≥ 10%) ФЗ-38";
  }
  const ref = RULE_ARTICLE_REFS[ruleId] || "";
  if (!ref) return "";
  return `${ref} ФЗ-38`;
}

function hasMinRole(role, required) {
  return (ROLE_LEVEL[role] || 0) >= (ROLE_LEVEL[required] || 99);
}

function hasAnyMinRole(required) {
  const user = state.currentUser;
  if (!user) return false;
  if (Array.isArray(user.memberships) && user.memberships.length > 0) {
    return user.memberships.some((m) => hasMinRole(m.role, required));
  }
  return hasMinRole(user.role, required);
}

function hasMinRoleForBrand(required, brandId) {
  const user = state.currentUser;
  if (!user) return false;
  if (Array.isArray(user.memberships) && user.memberships.length > 0) {
    const orgMatch = user.memberships.find((m) => m.brand_id === null || m.brand_id === undefined);
    if (orgMatch && hasMinRole(orgMatch.role, required)) return true;
    if (brandId) {
      const brandMatch = user.memberships.find((m) => m.brand_id === brandId);
      if (brandMatch && hasMinRole(brandMatch.role, required)) return true;
    }
    return false;
  }
  if (user.brand_ids === null || user.brand_ids === undefined) {
    return hasMinRole(user.role, required);
  }
  if (brandId && Array.isArray(user.brand_ids) && user.brand_ids.includes(brandId)) {
    return hasMinRole(user.role, required);
  }
  return false;
}

function isOrgAdmin() {
  return state.apiAuthMode === "rbac" && hasMinRoleForBrand("admin", null);
}

function canManageCatalog() {
  return state.apiAuthMode === "rbac" && hasAnyMinRole("reviewer");
}

function canApproveForBrand(brandId) {
  if (state.apiAuthMode !== "rbac") return true;
  return hasMinRoleForBrand("reviewer", brandId || null);
}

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

function hasContrastUnavailable(report) {
  return Boolean(report?.diagnostics?.banner_contrast_unavailable);
}

function isIncompleteReport(report) {
  return getFailedCheckers(report).length > 0 || hasContrastUnavailable(report);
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
  const failed = getFailedCheckers(report);
  const contrastMissing = hasContrastUnavailable(report);
  if (!isReportCompliant(report)) {
    const n = counts.CRITICAL;
    return {
      tone: "crit",
      title: `Не соответствует ФЗ-38 (критичных: ${n})`,
      short: "Не соответствует",
      desc: `Обнаружено ${n} ${pluralRu(n, "критическое нарушение", "критических нарушения", "критических нарушений")} — запускать рекламу в текущем виде нельзя.`,
    };
  }
  if (failed.length > 0 || contrastMissing) {
    const reasons = [];
    if (failed.length > 0) reasons.push(`не сработали проверки: ${failed.map(formatCheckerName).join(", ")}`);
    if (contrastMissing) reasons.push("контрастность дисклеймера не измерена");
    return {
      tone: "warn",
      title: "Проверка выполнена не полностью",
      short: "Неполная проверка",
      desc: `Критических нарушений не найдено, но проверка неполная (${reasons.join("; ")}). Повторите проверку перед запуском.`,
    };
  }
  if (violations.length === 0) {
    return {
      tone: "ok",
      title: "Соответствует требованиям ФЗ-38",
      short: "Соответствует",
      desc: "Нарушений не выявлено. Перед публикацией рекомендуем финальный просмотр юриста и медсоветника.",
    };
  }
  return {
    tone: "warn",
    title: "Критических нарушений нет (есть риски)",
    short: "Есть риски",
    desc: `Предупреждений: ${counts.WARNING}, рекомендаций: ${counts.RECOMMENDATION}. Желательна юридическая проверка перед запуском.`,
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

  if (failed.length > 0 || hasContrastUnavailable(report)) {
    out.push("ЧАСТИЧНЫЙ РЕЗУЛЬТАТ");
    out.push("-".repeat(60));
    if (failed.length > 0) {
      out.push(`Не удалось выполнить проверки: ${failed.map(formatCheckerName).join(", ")}. Повторите проверку для полноты.`);
    }
    if (hasContrastUnavailable(report)) {
      out.push("Не удалось прочитать изображение баннера для измерения контрастности дисклеймера.");
    }
    out.push("");
  }

  if (sorted.length > 0) {
    out.push("НАЙДЕННЫЕ НАРУШЕНИЯ");
    out.push("-".repeat(60));
    sorted.forEach(({ violation: v }, idx) => {
      const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
      const sourceLabel = formatRuleSource(v.rule_id, report?.drug_class);
      out.push(`${idx + 1}. [${v.severity}] ${ruleLabel}`);
      if (sourceLabel) out.push(`   Источник: ${sourceLabel}`);
      if (v.quote) out.push(`   Цитата: «${v.quote}»`);
      out.push(`   Почему: ${v.explanation}`);
      if (v.intent_hypothesis) out.push(`   Замысел бренда: ${v.intent_hypothesis}`);
      if (v.suggested_fix) out.push(`   Как исправить: ${v.suggested_fix}`);
      out.push("");
    });
  }

  const variants = Array.isArray(report?.rewrite_variants) ? report.rewrite_variants : [];
  if (variants.length > 0) {
    out.push("БЕЗОПАСНЫЕ ВАРИАНТЫ ФОРМУЛИРОВОК");
    out.push("-".repeat(60));
    variants.forEach((variant, idx) => {
      const frameLabel = FRAME_LABELS[variant.frame] || variant.frame;
      const scoreText = variant.quality_score ? `${variant.quality_score.total}/100` : "—/100";
      out.push(`${idx + 1}. ${frameLabel} · ${scoreText}`);
      out.push(variant.compliance_passed ? "   Статус: соответствует требованиям ФЗ-38" : `   Статус: остаточных нарушений ${variant.recheck_violations?.length || 0}`);
      out.push(variant.text);
      out.push("");
    });
  } else if (report?.rewritten_text) {
    out.push("БЕЗОПАСНЫЙ ВАРИАНТ ФОРМУЛИРОВКИ", "-".repeat(60), report.rewritten_text, "");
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
  batchFiles: [],
  officeFile: null,
  officeKind: null,
  persona: loadPersona(),
  history: [],
  activeEntryId: null,
  activeEntryObj: null,
  activeDrillEntry: null,
  batchDrillReturnId: null,
  activeVariantIdx: 0,
  diffModeByVariant: {},
  running: false,
  abortController: null,
  timerId: null,
  hideProgressTimerId: null,
  runStartedAt: 0,
  stepStates: {},
  checkersDone: 0,
  checkersTotal: 9,
  checkersHadFailure: false,
  kbCount: 0,
  healthMode: "loading",
  apiAuthMode: "local",
  currentUser: null,
  brands: [],
  products: [],
  allProducts: [],
  selectedBrandId: "",
  selectedProductId: "",
  historyBrandFilter: "",
  inputCollapsed: false,
  annotatedPinned: false,
  catalogTab: "brands",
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
  homeLogoBtn: document.getElementById("home-logo-btn"),
  sidebar: document.getElementById("sidebar"),
  sidebarToggle: document.getElementById("sidebar-toggle"),
  sidebarCloseBtn: document.getElementById("sidebar-close-btn"),
  sidebarBackdrop: document.getElementById("sidebar-backdrop"),
  refOpenBtn: document.getElementById("ref-open-btn"),
  refDialog: document.getElementById("ref-dialog"),
  refCloseBtn: document.getElementById("ref-close-btn"),
  systemInfoBtn: document.getElementById("system-info-btn"),
  systemPopover: document.getElementById("system-popover"),
  serpBar: document.getElementById("serp-bar"),
  serpQueryKind: document.getElementById("serp-query-kind"),
  serpQueryText: document.getElementById("serp-query-text"),
  newCheckBtn: document.getElementById("new-check-btn"),
  inputSection: document.getElementById("input-section"),
  searchFrame: document.getElementById("search-frame"),
  healthDot: document.getElementById("health-dot"),
  healthLabel: document.getElementById("health-label"),
  kbCount: document.getElementById("kb-count"),
  appVersion: document.getElementById("app-version"),
  metaMainModel: document.getElementById("meta-main-model"),
  metaFastModel: document.getElementById("meta-fast-model"),
  historyHeading: document.getElementById("history-heading"),
  historyBrandFilter: document.getElementById("history-brand-filter"),
  historyCount: document.getElementById("history-count"),
  historyList: document.getElementById("history-list"),
  art24RefList: document.getElementById("art24-ref-list"),
  themeToggle: document.getElementById("theme-toggle"),
  tokenBtn: document.getElementById("token-btn"),
  userPill: document.getElementById("user-pill"),
  userAvatar: document.getElementById("user-avatar"),
  userDisplayName: document.getElementById("user-display-name"),
  roleBadge: document.getElementById("role-badge"),
  logoutBtn: document.getElementById("logout-btn"),
  tokenDialog: document.getElementById("token-dialog"),
  tokenForm: document.getElementById("token-form"),
  tokenInput: document.getElementById("token-input"),
  tokenCloseBtn: document.getElementById("token-close-btn"),
  tokenClearBtn: document.getElementById("token-clear-btn"),

  loginDialog: document.getElementById("login-dialog"),
  loginForm: document.getElementById("login-form"),
  loginEmail: document.getElementById("login-email"),
  loginPassword: document.getElementById("login-password"),
  loginError: document.getElementById("login-error"),
  loginSubmitBtn: document.getElementById("login-submit-btn"),

  brandProductBar: document.getElementById("brand-product-bar"),
  brandSelect: document.getElementById("brand-select"),
  productSelect: document.getElementById("product-select"),
  ohlpVersionBadge: document.getElementById("ohlp-version-badge"),
  catalogManageBtn: document.getElementById("catalog-manage-btn"),

  catalogDialog: document.getElementById("catalog-dialog"),
  catalogCloseBtn: document.getElementById("catalog-close-btn"),
  catalogTabs: Array.from(document.querySelectorAll("[data-catalog-tab]")),
  catalogPanels: {
    brands: document.getElementById("catalog-panel-brands"),
    products: document.getElementById("catalog-panel-products"),
    ohlp: document.getElementById("catalog-panel-ohlp"),
    stopwords: document.getElementById("catalog-panel-stopwords"),
  },
  catalogStatusAlert: document.getElementById("catalog-status-alert"),
  brandAdminOnlyNote: document.getElementById("brand-admin-only-note"),
  createBrandForm: document.getElementById("create-brand-form"),
  newBrandName: document.getElementById("new-brand-name"),
  newBrandDesc: document.getElementById("new-brand-desc"),
  catalogBrandsList: document.getElementById("catalog-brands-list"),
  createProductForm: document.getElementById("create-product-form"),
  newProdBrand: document.getElementById("new-prod-brand"),
  newProdName: document.getElementById("new-prod-name"),
  newProdInn: document.getElementById("new-prod-inn"),
  newProdReg: document.getElementById("new-prod-reg"),
  newProdClass: document.getElementById("new-prod-class"),
  newProdStopwords: document.getElementById("new-prod-stopwords"),
  catalogProductsList: document.getElementById("catalog-products-list"),
  uploadOhlpForm: document.getElementById("upload-ohlp-form"),
  ohlpProductSelect: document.getElementById("ohlp-product-select"),
  ohlpVersionLabel: document.getElementById("ohlp-version-label"),
  ohlpEffectiveDate: document.getElementById("ohlp-effective-date"),
  ohlpFileInput: document.getElementById("ohlp-file-input"),
  ohlpInlineText: document.getElementById("ohlp-inline-text"),
  ohlpActivate: document.getElementById("ohlp-activate"),
  stopwordsForm: document.getElementById("stopwords-form"),
  stopwordsProductSelect: document.getElementById("stopwords-product-select"),
  stopwordsTextarea: document.getElementById("stopwords-textarea"),
  stopwordsSaveBtn: document.getElementById("stopwords-save-btn"),

  inputCollapseBtn: document.getElementById("input-collapse-btn"),
  inputCardBody: document.getElementById("input-card-body"),
  presetsContainer: document.getElementById("presets-container"),
  modeTabs: Array.from(document.querySelectorAll(".seg-tab")),
  modePanels: {
    text: document.getElementById("panel-text"),
    image: document.getElementById("panel-image"),
    batch: document.getElementById("panel-batch"),
    office: document.getElementById("panel-office"),
    url: document.getElementById("panel-url"),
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
  batchDropzone: document.getElementById("batch-dropzone"),
  batchFileInput: document.getElementById("batch-file-input"),
  batchSummaryBar: document.getElementById("batch-summary-bar"),
  batchSummaryText: document.getElementById("batch-summary-text"),
  clearBatchFiles: document.getElementById("clear-batch-files"),
  batchFileList: document.getElementById("batch-file-list"),
  officeDropzone: document.getElementById("office-dropzone"),
  officeFileInput: document.getElementById("office-file-input"),
  officeChip: document.getElementById("office-chip"),
  officeFileBadge: document.getElementById("office-file-badge"),
  officeFileName: document.getElementById("office-file-name"),
  officeFileSize: document.getElementById("office-file-size"),
  clearOfficeFile: document.getElementById("clear-office-file"),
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
  stageStepper: document.getElementById("stage-stepper"),
  stagePills: Array.from(document.querySelectorAll(".stage-pill")),
  checkersCounter: document.getElementById("checkers-counter"),

  emptyState: document.getElementById("empty-state"),
  batchResultsView: document.getElementById("batch-results-view"),
  batchVerdictBanner: document.getElementById("batch-verdict-banner"),
  batchVerdictIcon: document.getElementById("batch-verdict-icon"),
  batchVerdictTitle: document.getElementById("batch-verdict-title"),
  batchVerdictDesc: document.getElementById("batch-verdict-desc"),
  batchVerdictMeta: document.getElementById("batch-verdict-meta"),
  batchKpiTotal: document.getElementById("batch-kpi-total"),
  batchKpiCrit: document.getElementById("batch-kpi-crit"),
  batchKpiCritCard: document.getElementById("batch-kpi-crit-card"),
  batchKpiErr: document.getElementById("batch-kpi-err"),
  batchKpiErrCard: document.getElementById("batch-kpi-err-card"),
  batchKpiStatus: document.getElementById("batch-kpi-status"),
  batchKpiSub: document.getElementById("batch-kpi-sub"),
  batchKpiStatusCard: document.getElementById("batch-kpi-status-card"),
  batchIncompleteAlert: document.getElementById("batch-incomplete-alert"),
  batchIncompleteText: document.getElementById("batch-incomplete-text"),
  batchMatrixBody: document.getElementById("batch-matrix-body"),
  batchWaiverNoteInput: document.getElementById("batch-waiver-note-input"),
  batchQuickPdfBtn: document.getElementById("batch-quick-pdf-btn"),
  batchPassportPdfBtn: document.getElementById("batch-passport-pdf-btn"),
  batchPassportHtmlBtn: document.getElementById("batch-passport-html-btn"),

  resultsView: document.getElementById("results-view"),
  batchBackBar: document.getElementById("batch-back-bar"),
  batchBackBtn: document.getElementById("batch-back-btn"),
  batchBackLabel: document.getElementById("batch-back-label"),
  verdictBanner: document.getElementById("verdict-banner"),
  verdictIcon: document.getElementById("verdict-icon"),
  verdictTitle: document.getElementById("verdict-title"),
  verdictDesc: document.getElementById("verdict-desc"),
  verdictMeta: document.getElementById("verdict-meta"),
  quickPassportBtn: document.getElementById("quick-passport-btn"),
  singleKpiGrid: document.getElementById("single-kpi-grid"),
  kpiDrugClass: document.getElementById("kpi-drug-class"),
  kpiSourceKind: document.getElementById("kpi-source-kind"),
  kpiTotalViolations: document.getElementById("kpi-total-violations"),
  kpiSevBreakdown: document.getElementById("kpi-sev-breakdown"),
  kpiCriticalCard: document.getElementById("kpi-critical-card"),
  kpiCriticalCount: document.getElementById("kpi-critical-count"),
  kpiStatusCard: document.getElementById("kpi-status-card"),
  kpiFz38Status: document.getElementById("kpi-fz38-status"),
  kpiFz38Sub: document.getElementById("kpi-fz38-sub"),
  kpiBannerGeometry: document.getElementById("kpi-banner-geometry"),
  kpiGeoArea: document.getElementById("kpi-geo-area"),
  kpiGeoContrast: document.getElementById("kpi-geo-contrast"),
  partialAlert: document.getElementById("partial-alert"),
  partialAlertText: document.getElementById("partial-alert-text"),

  annotatedPanel: document.getElementById("annotated-panel"),
  annotatedToggle: document.getElementById("annotated-toggle"),
  annotatedBody: document.getElementById("annotated-body"),
  annotatedMetaNote: document.getElementById("annotated-meta-note"),
  annotatedText: document.getElementById("annotated-text"),

  personaLegalBtn: document.getElementById("persona-legal-btn"),
  personaMarketerBtn: document.getElementById("persona-marketer-btn"),
  personaLegalCount: document.getElementById("persona-legal-count"),
  personaMarketerCount: document.getElementById("persona-marketer-count"),
  serpQuickMetrics: document.getElementById("serp-quick-metrics"),
  personaLegalPanel: document.getElementById("persona-legal-panel"),
  personaMarketerPanel: document.getElementById("persona-marketer-panel"),

  feedbackHistoryCard: document.getElementById("feedback-history-card"),
  feedbackHistoryTitle: document.getElementById("feedback-history-title"),
  feedbackHistoryList: document.getElementById("feedback-history-list"),

  waiverNoteInput: document.getElementById("waiver-note-input"),
  passportPdfBtn: document.getElementById("passport-pdf-btn"),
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

// ─── Reference Dialog & Health / Presets ────────────────────────────────────
function populateArt24Reference() {
  clearNode(dom.art24RefList);
  for (const [ruleId, label] of Object.entries(RULE_LABELS)) {
    const artText = ruleId === "ART24_DISCLAIMER_AREA"
      ? "ст. 24 ч. 7 (≥ 5% ЛС) / ст. 25 ч. 1.1 (≥ 10% БАД) ФЗ-38"
      : formatRuleSource(ruleId);
    const li = el("li", null, [
      el("span", { className: "ref-rule-title", text: label }),
      el("span", { className: "ref-rule-art", text: artText }),
    ]);
    dom.art24RefList.appendChild(li);
  }
}

function setAppView(view) {
  const mode = view === "results" ? "results" : "home";
  document.body.setAttribute("data-view", mode);
  dom.serpBar.hidden = mode !== "results";
  dom.inputSection.classList.toggle("is-collapsed", mode === "results" && state.inputCollapsed);
}

function updateSerpHeaderSummary(entry) {
  if (!entry) {
    dom.serpQueryKind.textContent = "Текст";
    dom.serpQueryText.textContent = "Изменить запрос…";
    return;
  }
  const srcKind = entry.sourceKind || entry.result?.report?.source_kind || entry.request?.mode || "text";
  dom.serpQueryKind.textContent = SOURCE_KIND_LABELS[srcKind] || srcKind;
  dom.serpQueryText.textContent = entry.snippet || "Проверка креатива";
}

function returnToHome({ clearActive = true } = {}) {
  closeSystemPopover();
  closeExportMenu();
  closeRefineDrawer();
  if (clearActive) {
    state.activeEntryId = null;
    state.activeEntryObj = null;
    state.activeDrillEntry = null;
    state.batchDrillReturnId = null;
    dom.resultsView.hidden = true;
    dom.batchResultsView.hidden = true;
    renderHistory();
  }
  setInputCollapsed(false);
  setAppView("home");
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (state.mode === "text") {
    dom.inputText.focus();
  } else if (state.mode === "url") {
    dom.inputUrl.focus();
  }
}

function toggleSystemPopover() {
  const nextOpen = dom.systemPopover.hidden;
  dom.systemPopover.hidden = !nextOpen;
  dom.systemInfoBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
}

function closeSystemPopover() {
  dom.systemPopover.hidden = true;
  dom.systemInfoBtn.setAttribute("aria-expanded", "false");
}

function autoResizeTextarea() {
  if (!dom.inputText) return;
  dom.inputText.style.height = "auto";
  const nextH = Math.max(108, Math.min(dom.inputText.scrollHeight, 320));
  dom.inputText.style.height = `${nextH}px`;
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
    state.apiAuthMode = data.api_auth_mode === "rbac" ? "rbac" : "local";
    state.healthMode = configured ? "ok" : "warn";
  } catch (_err) {
    dom.healthDot.className = "status-dot status-dot--err";
    dom.healthLabel.textContent = "Сервер недоступен";
    state.healthMode = "err";
  }
}

function closeSecondaryDialogs() {
  if (dom.catalogDialog?.open) dom.catalogDialog.close();
  if (dom.tokenDialog?.open) dom.tokenDialog.close();
  if (dom.refDialog?.open) dom.refDialog.close();
  closeSystemPopover();
}

function abortInFlightCheck() {
  if (state.hideProgressTimerId !== null) {
    window.clearTimeout(state.hideProgressTimerId);
    state.hideProgressTimerId = null;
  }
  if (state.abortController) {
    state.abortController.abort();
    state.abortController = null;
  }
  stopTimer();
  state.running = false;
  dom.progressCard.hidden = true;
  dom.stageStepper.hidden = false;
  updateRunButtonState();
}

function clearSessionWorkspace() {
  abortInFlightCheck();
  closeSecondaryDialogs();
  state.brands = [];
  state.products = [];
  state.allProducts = [];
  state.selectedBrandId = "";
  state.selectedProductId = "";
  state.presets = [];
  state.selectedPresetId = null;
  state.history = [];
  state.activeEntryId = null;
  state.activeEntryObj = null;
  state.activeDrillEntry = null;
  state.batchDrillReturnId = null;
  state.historyBrandFilter = "";

  dom.inputText.value = "";
  updateCharCount();
  dom.inputUrl.value = "";
  clearImageFile(true);
  clearBatchFiles();
  clearOfficeFile();
  dom.waiverNoteInput.value = "";
  dom.batchWaiverNoteInput.value = "";
  clearInputError();
  closeRefineDrawer();
  closeExportMenu();
  setInputCollapsed(false);
  setAppView("home");

  dom.createBrandForm.reset();
  dom.createProductForm.reset();
  dom.uploadOhlpForm.reset();
  dom.stopwordsForm.reset();
  setCatalogStatus("");

  renderPresets();
  renderBrandSelectors();
  renderCatalogLists();
  renderHistory();
  dom.resultsView.hidden = true;
  dom.batchResultsView.hidden = true;
  dom.emptyState.hidden = false;
}

function handleUnauthorized(detail = "Сессия истекла. Войдите снова.") {
  if (state.apiAuthMode === "rbac") {
    setStoredToken("");
    state.currentUser = null;
    clearSessionWorkspace();
    renderAuthChrome();
    openLoginDialog(detail);
    return;
  }
  abortInFlightCheck();
  if (dom.catalogDialog?.open) dom.catalogDialog.close();
  dom.emptyState.hidden = Boolean(getActiveEntry());
  openTokenDialog();
}

function renderAuthChrome() {
  const isRbac = state.apiAuthMode === "rbac";
  dom.tokenBtn.hidden = isRbac;
  dom.brandProductBar.hidden = !isRbac || state.allProducts.length === 0;
  dom.brandSelect.hidden = true;
  dom.historyBrandFilter.hidden = !isRbac || state.brands.length <= 1;
  dom.historyHeading.textContent = isRbac ? "История проверок" : "История сессии";

  if (isRbac && state.currentUser) {
    dom.userPill.hidden = false;
    const display = state.currentUser.full_name || state.currentUser.email || "Пользователь";
    dom.userAvatar.textContent = (display.trim()[0] || "П").toUpperCase();
    dom.userDisplayName.textContent = display;
    dom.userDisplayName.title = state.currentUser.email || display;
    const role = state.currentUser.role || "author";
    dom.roleBadge.textContent = ROLE_LABELS[role] || role;
    dom.roleBadge.className = role === "admin"
      ? "role-badge role-badge--admin"
      : role === "author"
        ? "role-badge role-badge--author"
        : "role-badge";
    dom.catalogManageBtn.hidden = !canManageCatalog();
  } else {
    dom.userPill.hidden = true;
    dom.catalogManageBtn.hidden = true;
  }

  // Update approve gating when viewing an active entry
  const entry = getActiveEntry();
  if (entry && entry.kind !== "batch") {
    updateApproveButtonState(entry);
  }
}

function openLoginDialog(errorMessage = "") {
  if (errorMessage) {
    dom.loginError.textContent = errorMessage;
    dom.loginError.hidden = false;
  } else {
    dom.loginError.textContent = "";
    dom.loginError.hidden = true;
  }
  if (!dom.loginDialog.open && typeof dom.loginDialog.showModal === "function") {
    dom.loginDialog.showModal();
  }
  dom.loginEmail.focus();
}

function closeLoginDialog() {
  if (dom.loginDialog.open) {
    dom.loginDialog.close();
  }
  dom.loginPassword.value = "";
  dom.loginError.textContent = "";
  dom.loginError.hidden = true;
}

async function fetchCurrentUser() {
  const token = getStoredToken();
  if (!token) return false;
  try {
    const resp = await fetch("/api/v1/auth/me", {
      headers: authHeaders(),
      cache: "no-store",
    });
    if (resp.status === 401) {
      setStoredToken("");
      state.currentUser = null;
      return false;
    }
    if (!resp.ok) return false;
    state.currentUser = await resp.json();
    return true;
  } catch (_err) {
    return false;
  }
}

async function handleLoginSubmit(event) {
  event.preventDefault();
  const email = dom.loginEmail.value.trim();
  const password = dom.loginPassword.value;
  if (!email || !password) return;

  dom.loginSubmitBtn.disabled = true;
  dom.loginSubmitBtn.textContent = "Вход…";
  dom.loginError.hidden = true;

  try {
    const resp = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
    if (!resp.ok) {
      let detail = `Ошибка входа (HTTP ${resp.status})`;
      try {
        const body = await resp.json();
        if (body?.detail) detail = body.detail;
      } catch (_err) {
        // ignore
      }
      dom.loginError.textContent = detail;
      dom.loginError.hidden = false;
      return;
    }
    const data = await resp.json();
    setStoredToken(data.access_token || "");
    state.currentUser = data.user || null;
    closeLoginDialog();
    renderAuthChrome();
    showToast(`Добро пожаловать, ${state.currentUser?.full_name || state.currentUser?.email || ""}`, "ok");
    await Promise.all([fetchPresets(), loadBrandsAndProducts(), fetchServerHistory()]);
  } catch (_err) {
    dom.loginError.textContent = "Не удалось связаться с сервером для авторизации.";
    dom.loginError.hidden = false;
  } finally {
    dom.loginSubmitBtn.disabled = false;
    dom.loginSubmitBtn.textContent = "Войти";
  }
}

function handleLogout() {
  setStoredToken("");
  state.currentUser = null;
  clearSessionWorkspace();
  renderAuthChrome();
  openLoginDialog();
  showToast("Вы вышли из аккаунта.");
}

// ─── Brands, Products, ОХЛП & Stop-words ────────────────────────────────────
async function apiJson(url, options = {}) {
  const resp = await fetch(url, {
    ...options,
    headers: authHeaders(options.headers || {}),
    cache: "no-store",
  });
  if (resp.status === 401) {
    let detail = "Сессия истекла. Войдите снова.";
    try {
      const body = await resp.json();
      if (body?.detail) detail = body.detail;
    } catch (_err) {
      // ignore
    }
    handleUnauthorized(detail);
    throw new Error(detail);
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
  return resp.json();
}

async function loadBrandsAndProducts() {
  if (state.apiAuthMode !== "rbac" || !state.currentUser) return;
  try {
    const [brands, allProducts] = await Promise.all([
      apiJson("/api/v1/brands"),
      apiJson("/api/v1/products"),
    ]);
    state.brands = Array.isArray(brands) ? brands : [];
    state.allProducts = Array.isArray(allProducts) ? allProducts : [];

    if (!state.allProducts.some((p) => p.id === state.selectedProductId)) {
      state.selectedProductId = state.allProducts.length > 0 ? state.allProducts[0].id : "";
    }
    const activeProd = getSelectedProduct();
    state.selectedBrandId = activeProd ? activeProd.brand_id : "";
    state.products = state.selectedBrandId
      ? state.allProducts.filter((p) => p.brand_id === state.selectedBrandId)
      : [...state.allProducts];

    renderBrandSelectors();
    renderCatalogLists();
  } catch (err) {
    if (state.currentUser) {
      showToast(`Не удалось загрузить бренды/препараты: ${err?.message || "ошибка"}`, "warn");
    }
  }
}

function getSelectedBrand() {
  return state.brands.find((b) => b.id === state.selectedBrandId) || null;
}

function getSelectedProduct() {
  return state.allProducts.find((p) => p.id === state.selectedProductId) || null;
}

function renderBrandSelectors() {
  const isRbac = state.apiAuthMode === "rbac";
  dom.brandSelect.hidden = true;
  dom.brandProductBar.hidden = !isRbac || state.allProducts.length === 0;
  dom.historyBrandFilter.hidden = !isRbac || state.brands.length <= 1;

  clearNode(dom.brandSelect);
  dom.brandSelect.appendChild(el("option", { value: "", text: "Выберите бренд…" }));
  for (const b of state.brands) {
    dom.brandSelect.appendChild(el("option", { value: b.id, text: b.name }));
  }
  dom.brandSelect.value = state.selectedBrandId;

  clearNode(dom.historyBrandFilter);
  dom.historyBrandFilter.appendChild(el("option", { value: "", text: "Все доступные бренды" }));
  for (const b of state.brands) {
    dom.historyBrandFilter.appendChild(el("option", { value: b.id, text: b.name }));
  }
  dom.historyBrandFilter.value = state.historyBrandFilter;

  clearNode(dom.productSelect);
  const canCheckWithoutProduct = !state.currentUser || state.currentUser.brand_ids === null;
  if (canCheckWithoutProduct) {
    dom.productSelect.appendChild(el("option", { value: "", text: "Без привязки к препарату" }));
  } else {
    dom.productSelect.appendChild(el("option", { value: "", text: "Выберите препарат…" }));
  }

  const brandsWithProducts = state.brands.filter((b) =>
    state.allProducts.some((p) => p.brand_id === b.id),
  );
  if (brandsWithProducts.length > 1) {
    for (const b of brandsWithProducts) {
      const group = el("optgroup", { label: b.name });
      for (const p of state.allProducts.filter((item) => item.brand_id === b.id)) {
        group.appendChild(el("option", { value: p.id, text: p.name }));
      }
      dom.productSelect.appendChild(group);
    }
  } else {
    for (const p of state.allProducts) {
      dom.productSelect.appendChild(el("option", { value: p.id, text: p.name }));
    }
  }
  dom.productSelect.disabled = state.allProducts.length === 0;
  dom.productSelect.value = state.selectedProductId;

  const prod = getSelectedProduct();
  if (prod && prod.active_ohlp_version_label) {
    dom.ohlpVersionBadge.hidden = false;
    dom.ohlpVersionBadge.className = "ohlp-badge ohlp-badge--ok";
    dom.ohlpVersionBadge.textContent = `ОХЛП: ${prod.active_ohlp_version_label}`;
  } else if (prod) {
    dom.ohlpVersionBadge.hidden = false;
    dom.ohlpVersionBadge.className = "ohlp-badge ohlp-badge--missing";
    dom.ohlpVersionBadge.textContent = "ОХЛП не загружена";
  } else {
    dom.ohlpVersionBadge.hidden = true;
    dom.ohlpVersionBadge.className = "ohlp-badge";
    dom.ohlpVersionBadge.textContent = "";
  }
  updateRunButtonState();
}

function setCatalogStatus(message, tone = "ok") {
  if (!message) {
    dom.catalogStatusAlert.hidden = true;
    dom.catalogStatusAlert.textContent = "";
    return;
  }
  dom.catalogStatusAlert.hidden = false;
  dom.catalogStatusAlert.className = tone === "err"
    ? "alert alert-error alert--compact"
    : "alert alert-ok alert--compact";
  dom.catalogStatusAlert.textContent = message;
}

function setCatalogTab(tabName) {
  state.catalogTab = tabName;
  for (const btn of dom.catalogTabs) {
    const active = btn.dataset.catalogTab === tabName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
  for (const [key, panel] of Object.entries(dom.catalogPanels)) {
    panel.hidden = key !== tabName;
  }
  setCatalogStatus("");
}

function renderCatalogLists() {
  const admin = isOrgAdmin();
  dom.brandAdminOnlyNote.hidden = admin;
  dom.createBrandForm.hidden = !admin;

  clearNode(dom.catalogBrandsList);
  if (state.brands.length === 0) {
    dom.catalogBrandsList.appendChild(el("li", { className: "muted", text: "Брендов пока нет." }));
  } else {
    for (const b of state.brands) {
      dom.catalogBrandsList.appendChild(
        el("li", { className: "drawer-list-item" }, [
          el("div", { className: "drawer-list-item-head" }, [
            el("strong", { text: b.name }),
          ]),
          b.description ? el("span", { className: "muted", text: b.description }) : null,
        ]),
      );
    }
  }

  const brandMap = new Map(state.brands.map((b) => [b.id, b.name]));
  const editableBrands = state.brands.filter((b) => hasMinRoleForBrand("reviewer", b.id));
  clearNode(dom.newProdBrand);
  for (const b of editableBrands) {
    dom.newProdBrand.appendChild(el("option", { value: b.id, text: b.name }));
  }
  if (state.selectedBrandId && editableBrands.some((b) => b.id === state.selectedBrandId)) {
    dom.newProdBrand.value = state.selectedBrandId;
  }

  const editableProducts = state.allProducts.filter((p) => hasMinRoleForBrand("reviewer", p.brand_id));
  for (const selectEl of [dom.ohlpProductSelect, dom.stopwordsProductSelect]) {
    const prev = selectEl.value;
    clearNode(selectEl);
    for (const p of editableProducts) {
      const bName = brandMap.get(p.brand_id) || "";
      selectEl.appendChild(el("option", { value: p.id, text: bName ? `${bName} — ${p.name}` : p.name }));
    }
    if (prev && editableProducts.some((p) => p.id === prev)) {
      selectEl.value = prev;
    } else if (state.selectedProductId && editableProducts.some((p) => p.id === state.selectedProductId)) {
      selectEl.value = state.selectedProductId;
    }
  }
  syncStopwordsTextarea();

  clearNode(dom.catalogProductsList);
  if (state.allProducts.length === 0) {
    dom.catalogProductsList.appendChild(el("li", { className: "muted", text: "Препаратов пока нет." }));
  } else {
    for (const p of state.allProducts) {
      const bName = brandMap.get(p.brand_id) || "—";
      const drugLabel = DRUG_CLASS_LABELS[p.drug_class] || p.drug_class;
      const ohlpText = p.active_ohlp_version_label
        ? `ОХЛП: ${p.active_ohlp_version_label}`
        : "ОХЛП не загружена";
      dom.catalogProductsList.appendChild(
        el("li", { className: "drawer-list-item" }, [
          el("div", { className: "drawer-list-item-head" }, [
            el("strong", { text: p.name }),
            el("span", { className: "badge badge--neutral", text: drugLabel }),
          ]),
          el("span", { className: "muted", text: `Бренд: ${bName} · ${ohlpText} · стоп-слов: ${(p.stopwords || []).length}` }),
        ]),
      );
    }
  }
}

function syncStopwordsTextarea() {
  const prodId = dom.stopwordsProductSelect.value;
  const prod = state.allProducts.find((p) => p.id === prodId);
  dom.stopwordsTextarea.value = prod && Array.isArray(prod.stopwords)
    ? prod.stopwords.join("\n")
    : "";
}

function parseStopwordsList(raw) {
  return String(raw || "")
    .split(/[\n,;]+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
}

function openCatalogDialog(tab = "brands") {
  renderCatalogLists();
  setCatalogTab(tab);
  if (typeof dom.catalogDialog.showModal === "function") {
    dom.catalogDialog.showModal();
  }
}

async function handleCreateBrand(event) {
  event.preventDefault();
  const name = dom.newBrandName.value.trim();
  const description = dom.newBrandDesc.value.trim();
  if (!name) return;
  setCatalogStatus("");
  try {
    const created = await apiJson("/api/v1/brands", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description }),
    });
    dom.newBrandName.value = "";
    dom.newBrandDesc.value = "";
    state.selectedBrandId = created.id;
    await loadBrandsAndProducts();
    setCatalogStatus(`Бренд «${created.name}» создан.`);
    showToast(`Бренд «${created.name}» создан`, "ok");
  } catch (err) {
    setCatalogStatus(`Не удалось создать бренд: ${err?.message || "ошибка"}`, "err");
  }
}

async function handleCreateProduct(event) {
  event.preventDefault();
  const brandId = dom.newProdBrand.value;
  const name = dom.newProdName.value.trim();
  if (!brandId || !name) return;
  setCatalogStatus("");
  try {
    const created = await apiJson("/api/v1/products", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        brand_id: brandId,
        name,
        inn: dom.newProdInn.value.trim(),
        reg_number: dom.newProdReg.value.trim(),
        drug_class: dom.newProdClass.value || "UNKNOWN",
        stopwords: parseStopwordsList(dom.newProdStopwords.value),
      }),
    });
    dom.newProdName.value = "";
    dom.newProdInn.value = "";
    dom.newProdReg.value = "";
    dom.newProdStopwords.value = "";
    state.selectedBrandId = created.brand_id;
    state.selectedProductId = created.id;
    await loadBrandsAndProducts();
    setCatalogStatus(`Препарат «${created.name}» создан.`);
    showToast(`Препарат «${created.name}» создан`, "ok");
  } catch (err) {
    setCatalogStatus(`Не удалось создать препарат: ${err?.message || "ошибка"}`, "err");
  }
}

async function handleUploadOhlp(event) {
  event.preventDefault();
  const productId = dom.ohlpProductSelect.value;
  const versionLabel = dom.ohlpVersionLabel.value.trim();
  const file = dom.ohlpFileInput.files && dom.ohlpFileInput.files[0];
  const inlineText = dom.ohlpInlineText.value.trim();
  if (!productId || !versionLabel) return;
  if (!file && !inlineText) {
    setCatalogStatus("Прикрепите файл ОХЛП (PDF/DOCX/TXT) или вставьте текст.", "err");
    return;
  }
  const fd = new FormData();
  fd.append("version_label", versionLabel);
  if (dom.ohlpEffectiveDate.value) fd.append("effective_date", dom.ohlpEffectiveDate.value);
  fd.append("activate", dom.ohlpActivate.checked ? "true" : "false");
  if (file) {
    fd.append("file", file, file.name);
  } else {
    fd.append("text", inlineText);
  }
  setCatalogStatus("");
  try {
    const res = await apiJson(`/api/v1/products/${encodeURIComponent(productId)}/ohlp`, {
      method: "POST",
      body: fd,
    });
    dom.ohlpVersionLabel.value = "";
    dom.ohlpEffectiveDate.value = "";
    dom.ohlpFileInput.value = "";
    dom.ohlpInlineText.value = "";
    await loadBrandsAndProducts();
    setCatalogStatus(`ОХЛП «${res.version_label}» загружена (разделов: ${res.chunks_count}).`);
    showToast(`Версия ОХЛП «${res.version_label}» загружена`, "ok");
  } catch (err) {
    setCatalogStatus(`Ошибка загрузки ОХЛП: ${err?.message || "ошибка"}`, "err");
  }
}

async function handleSaveStopwords(event) {
  event.preventDefault();
  const productId = dom.stopwordsProductSelect.value;
  if (!productId) return;
  const stopwords = parseStopwordsList(dom.stopwordsTextarea.value);
  setCatalogStatus("");
  try {
    const updated = await apiJson(`/api/v1/products/${encodeURIComponent(productId)}/stopwords`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stopwords }),
    });
    await loadBrandsAndProducts();
    setCatalogStatus(`Стоп-слова обновлены (${updated.stopwords.length} шт.).`);
    showToast("Стоп-слова бренда сохранены", "ok");
  } catch (err) {
    setCatalogStatus(`Ошибка сохранения стоп-слов: ${err?.message || "ошибка"}`, "err");
  }
}

async function fetchServerHistory() {
  if (state.apiAuthMode !== "rbac" || !state.currentUser) return;
  try {
    const params = new URLSearchParams({ limit: String(MAX_HISTORY_ITEMS) });
    if (state.historyBrandFilter) {
      params.set("brand_id", state.historyBrandFilter);
    }
    const items = await apiJson(`/api/v1/history?${params.toString()}`);
    if (!Array.isArray(items)) return;

    const brandMap = new Map(state.brands.map((b) => [b.id, b.name]));
    const prodMap = new Map(state.allProducts.map((p) => [p.id, p.name]));
    const existingByRunId = new Map(
      state.history.filter((h) => h.checkRunId).map((h) => [h.checkRunId, h]),
    );
    state.history = items.map((run) => {
      const cached = existingByRunId.get(run.id);
      const bName = run.brand_id ? (brandMap.get(run.brand_id) || "") : "";
      const pName = run.product_id ? (prodMap.get(run.product_id) || "") : "";
      const label = [bName, pName].filter(Boolean).join(" · ")
        || SOURCE_KIND_LABELS[run.source_kind]
        || run.source_kind;
      return {
        id: cached?.id || `srv-${run.id}`,
        checkRunId: run.id,
        kind: run.source_kind === "batch" ? "batch" : "single",
        createdAt: new Date(run.created_at),
        snippet: cached?.snippet || `${label} (${run.creative_sha256.slice(0, 8)})`,
        brandId: run.brand_id || null,
        productId: run.product_id || null,
        brandName: bName || null,
        productName: pName || null,
        ohlpVersion: cached?.ohlpVersion || null,
        sourceKind: run.source_kind,
        isCompliant: Boolean(run.is_compliant),
        criticalCount: run.critical_count || 0,
        waiverNote: run.waiver_note || "",
        iteration: cached?.iteration || 1,
        request: cached?.request || null,
        result: cached?.result || null,
        batchReport: cached?.batchReport || null,
        feedback: cached?.feedback || [],
        counts: cached?.counts || { CRITICAL: run.critical_count || 0, WARNING: 0, RECOMMENDATION: 0 },
        approved: cached?.approved || false,
        approvedPath: cached?.approvedPath || null,
        isServerStub: !cached?.result && !cached?.batchReport,
      };
    });
    renderHistory();
  } catch (err) {
    if (state.currentUser) {
      showToast(`Не удалось загрузить историю проверок: ${err?.message || "ошибка"}`, "warn");
    }
  }
}

async function openHistoryEntry(entry) {
  state.batchDrillReturnId = null;
  if (entry.isServerStub && entry.checkRunId) {
    try {
      const detail = await apiJson(`/api/v1/history/${encodeURIComponent(entry.checkRunId)}`);
      entry.waiverNote = detail.waiver_note || entry.waiverNote || "";
      if (detail.source_kind === "batch" || Array.isArray(detail.report_json?.items)) {
        entry.kind = "batch";
        entry.batchReport = detail.report_json;
      } else {
        const rep = detail.report_json;
        entry.kind = "single";
        entry.result = {
          report: rep,
          elapsed_s: 0,
          annotated_segments: buildAnnotatedSegmentsLocal(rep.extracted_text || "", rep.violations || []),
          variant_diffs: {},
        };
        entry.counts = countBySeverity(rep.violations);
        entry.isCompliant = isReportCompliant(rep);
        entry.snippet = (rep.extracted_text || "").slice(0, 84) || entry.snippet;
      }
      entry.isServerStub = false;
    } catch (err) {
      showToast(`Не удалось загрузить отчёт: ${err?.message || "ошибка"}`, "err");
      return;
    }
  }
  state.activeEntryId = entry.id;
  state.activeEntryObj = entry;
  state.activeDrillEntry = null;
  state.activeVariantIdx = 0;
  state.diffModeByVariant = {};
  closeRefineDrawer();
  setAppView("results");
  setInputCollapsed(true);
  renderHistory();
  renderActiveEntry();
  setSidebarOpen(false);
}

function buildAnnotatedSegmentsLocal(text, violations) {
  if (!text) return [];
  const spans = [];
  const lower = text.toLowerCase();
  (violations || []).forEach((v, idx) => {
    const q = (v?.quote || "").trim();
    if (!q) return;
    const pos = lower.indexOf(q.toLowerCase());
    if (pos === -1) return;
    spans.push({
      start: pos,
      end: pos + q.length,
      severity: v.severity,
      rule_id: v.rule_id,
      violation_index: idx,
      rank: SEVERITY_META[v.severity]?.rank ?? 99,
    });
  });
  if (spans.length === 0) {
    return [{ text, severity: null, violation_index: null, rule_id: null }];
  }
  const boundaries = new Set([0, text.length]);
  for (const sp of spans) {
    boundaries.add(sp.start);
    boundaries.add(sp.end);
  }
  const sortedBounds = Array.from(boundaries).sort((a, b) => a - b);
  const segs = [];
  for (let i = 0; i < sortedBounds.length - 1; i += 1) {
    const s = sortedBounds[i];
    const e = sortedBounds[i + 1];
    if (s >= e) continue;
    let best = null;
    for (const sp of spans) {
      if (sp.start <= s && sp.end >= e) {
        if (!best || sp.rank < best.rank) best = sp;
      }
    }
    segs.push({
      text: text.slice(s, e),
      severity: best ? best.severity : null,
      violation_index: best ? best.violation_index : null,
      rule_id: best ? best.rule_id : null,
    });
  }
  return segs;
}

async function fetchPresets() {
  if (!dom.presetsContainer) return;
  clearNode(dom.presetsContainer);
  try {
    const resp = await fetch("/api/v1/presets", {
      headers: authHeaders(),
      cache: "no-store",
    });
    if (resp.status === 401) {
      if (state.apiAuthMode === "rbac") {
        handleUnauthorized("Сессия истекла. Войдите снова.");
        return;
      }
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
  if (!dom.presetsContainer) return;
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
  if (dom.searchFrame) dom.searchFrame.dataset.mode = nextMode;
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
  const inResults = document.body.getAttribute("data-view") === "results";
  dom.inputSection.classList.toggle("is-collapsed", inResults && collapsed);
  dom.inputCollapseBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
}

function updateCharCount() {
  const len = dom.inputText.value.length;
  dom.textCharCount.textContent = len > 0
    ? `${len.toLocaleString("ru-RU")} ${pluralRu(len, "символ", "символа", "символов")} · ⌘↵`
    : "";
  autoResizeTextarea();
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

function clearOfficeFile() {
  state.officeFile = null;
  state.officeKind = null;
  dom.officeFileInput.value = "";
  dom.officeChip.hidden = true;
  dom.officeFileName.textContent = "";
  dom.officeFileSize.textContent = "";
  updateRunButtonState();
}

function detectOfficeKind(file) {
  const name = (file?.name || "").toLowerCase();
  if (name.endsWith(".pdf") || file?.type === "application/pdf") return "pdf";
  if (
    name.endsWith(".docx")
    || file?.type === "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
  ) {
    return "docx";
  }
  if (
    name.endsWith(".pptx")
    || file?.type === "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  ) {
    return "pptx";
  }
  return null;
}

function acceptOfficeFile(file) {
  clearInputError();
  if (!file) return;
  const kind = detectOfficeKind(file);
  if (!kind) {
    const msg = "Выберите файл в формате PDF, DOCX или PPTX.";
    showInputError("Неподдерживаемый формат файла", msg);
    showToast(msg, "err");
    return;
  }
  if (file.size === 0) {
    showInputError("Пустой файл", "Выбранный документ не содержит данных.");
    return;
  }
  if (file.size > MAX_FILE_BYTES) {
    const msg = `Файл ${formatBytes(file.size)} превышает лимит 20 МБ.`;
    showInputError("Файл слишком большой", msg);
    showToast(msg, "err");
    return;
  }
  clearOfficeFile();
  state.officeFile = file;
  state.officeKind = kind;
  dom.officeFileBadge.textContent = kind.toUpperCase();
  dom.officeFileName.textContent = file.name;
  dom.officeFileSize.textContent = formatBytes(file.size);
  dom.officeChip.hidden = false;
  updateRunButtonState();
}

function renderBatchFileList() {
  clearNode(dom.batchFileList);
  if (state.batchFiles.length === 0) {
    dom.batchSummaryBar.hidden = true;
    updateRunButtonState();
    return;
  }
  const totalBytes = state.batchFiles.reduce((sum, f) => sum + f.size, 0);
  dom.batchSummaryBar.hidden = false;
  dom.batchSummaryText.textContent = `Выбрано файлов: ${state.batchFiles.length}/${MAX_BATCH_FILES} · ${formatBytes(totalBytes)} / 100 МБ`;

  state.batchFiles.forEach((file, idx) => {
    dom.batchFileList.appendChild(
      el("li", { className: "batch-file-item" }, [
        el("span", { className: "batch-file-name", title: file.name, text: file.name }),
        el("button", {
          type: "button",
          className: "icon-btn icon-btn--sm",
          "aria-label": `Удалить ${file.name}`,
          text: "×",
          onClick: () => {
            state.batchFiles.splice(idx, 1);
            renderBatchFileList();
          },
        }),
      ]),
    );
  });
  updateRunButtonState();
}

function clearBatchFiles() {
  state.batchFiles = [];
  dom.batchFileInput.value = "";
  renderBatchFileList();
}

function acceptBatchFiles(fileList) {
  clearInputError();
  const incoming = Array.from(fileList || []);
  if (incoming.length === 0) return;

  const next = [...state.batchFiles];
  let totalBytes = next.reduce((sum, f) => sum + f.size, 0);
  const errors = [];

  for (const file of incoming) {
    if (next.length >= MAX_BATCH_FILES) {
      errors.push(`Достигнут лимит ${MAX_BATCH_FILES} файлов в пакете.`);
      break;
    }
    if (!ALLOWED_IMAGE_RE.test(file.name) && !/^image\/(png|jpeg|webp|gif)$/i.test(file.type)) {
      errors.push(`Пропущен «${file.name}»: неподдерживаемый формат.`);
      continue;
    }
    if (file.size === 0) {
      errors.push(`Пропущен «${file.name}»: пустой файл.`);
      continue;
    }
    if (file.size > MAX_FILE_BYTES) {
      errors.push(`Пропущен «${file.name}»: превышает 20 МБ.`);
      continue;
    }
    if (totalBytes + file.size > MAX_BATCH_TOTAL_BYTES) {
      errors.push(`Пропущен «${file.name}»: превышен суммарный лимит 100 МБ.`);
      continue;
    }
    next.push(file);
    totalBytes += file.size;
  }

  state.batchFiles = next;
  dom.batchFileInput.value = "";
  renderBatchFileList();
  if (errors.length > 0) {
    showInputError("Часть файлов не добавлена", errors.join(" "));
    showToast(errors[0], "warn");
  }
}

function wireDropzone(zoneEl, inputEl, onFiles, { multiple = false } = {}) {
  zoneEl.addEventListener("click", () => inputEl.click());
  zoneEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      inputEl.click();
    }
  });
  inputEl.addEventListener("change", () => {
    if (multiple) {
      if (inputEl.files && inputEl.files.length > 0) onFiles(inputEl.files);
    } else {
      const file = inputEl.files && inputEl.files[0];
      if (file) onFiles(file);
    }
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
    const files = event.dataTransfer && event.dataTransfer.files;
    if (!files || files.length === 0) return;
    if (multiple) {
      onFiles(files);
    } else {
      onFiles(files[0]);
    }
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
  if (state.mode === "batch") return state.batchFiles.length > 0;
  if (state.mode === "office") return Boolean(state.officeFile && state.officeKind);
  return false;
}

function updateRunButtonState() {
  dom.runBtn.disabled = !canRunCurrentInput();
  dom.optVariants.disabled = !dom.optIncludeRewrite.checked || state.running;
  dom.cancelRunBtn.hidden = !state.running;
  dom.runBtnLabel.textContent = state.running ? "Проверка…" : "Проверить";
}

function buildRequestDescriptorFromForm() {
  const includeRewrite = dom.optIncludeRewrite.checked;
  const variants = Number(dom.optVariants.value) || 3;
  const brand = getSelectedBrand();
  const prod = getSelectedProduct();
  const ctxFields = {
    brandId: brand?.id || null,
    brandName: brand?.name || null,
    productId: prod?.id || null,
    productName: prod?.name || null,
    ohlpVersion: prod?.active_ohlp_version_label || null,
  };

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
      ...ctxFields,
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
      ...ctxFields,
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
        ...ctxFields,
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
        ...ctxFields,
      };
    }
    return null;
  }
  if (state.mode === "office" && state.officeFile && state.officeKind) {
    return {
      mode: state.officeKind,
      text: null,
      url: null,
      presetId: null,
      file: state.officeFile,
      filename: state.officeFile.name,
      includeRewrite,
      variants,
      snippet: `${state.officeKind.toUpperCase()}: ${state.officeFile.name}`,
      ...ctxFields,
    };
  }
  if (state.mode === "batch" && state.batchFiles.length > 0) {
    return {
      mode: "batch",
      files: [...state.batchFiles],
      includeRewrite,
      variants,
      snippet: `Пакет баннеров (${state.batchFiles.length} шт.)`,
      ...ctxFields,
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
  } else if (
    (descriptor.mode === "image" || descriptor.mode === "pdf" || descriptor.mode === "docx" || descriptor.mode === "pptx")
    && descriptor.file
  ) {
    fd.append("file", descriptor.file, descriptor.filename || descriptor.file.name);
  }
  if (descriptor.productId) {
    fd.append("product_id", descriptor.productId);
  }
  fd.append("include_rewrite", descriptor.includeRewrite ? "true" : "false");
  fd.append("variants", String(descriptor.variants || 3));
  if (Array.isArray(feedbackList) && feedbackList.length > 0) {
    fd.append("user_feedback", JSON.stringify(feedbackList));
  }
  return fd;
}

// ─── Live SSE Progress Stepper ──────────────────────────────────────────────
function resetProgressStepper(includeRewrite, mode = state.mode) {
  const expectedTotal = mode === "text" ? 7 : 9;
  state.stepStates = {};
  state.checkersDone = 0;
  state.checkersTotal = expectedTotal;
  state.checkersHadFailure = false;
  dom.checkersCounter.textContent = `0/${expectedTotal}`;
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
    dom.progressSubMessage.textContent = `Проверено и оценено: ${detail.completed}/${detail.total}`;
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

// ─── Running Checks via SSE & Batch JSON ────────────────────────────────────
async function executeBatchCheck(descriptor, feedbackList = []) {
  if (state.running) return;
  if (state.apiAuthMode === "rbac" && state.currentUser?.brand_ids !== null && !descriptor.productId) {
    showInputError("Выберите препарат", "Для вашей учётной записи необходимо выбрать бренд и препарат перед запуском проверки.");
    return;
  }
  clearInputError();
  closeExportMenu();

  state.running = true;
  const controller = new AbortController();
  state.abortController = controller;
  if (state.hideProgressTimerId !== null) {
    window.clearTimeout(state.hideProgressTimerId);
    state.hideProgressTimerId = null;
  }
  updateRunButtonState();

  dom.stageStepper.hidden = true;
  dom.progressCard.classList.remove("is-complete");
  dom.progressStageLabel.textContent = `Пакетная проверка (${descriptor.files.length} банн.)…`;
  dom.progressSubMessage.textContent = "Распознавание текста, размер предупреждения и правила ФЗ-38";
  setProgressBar(35);
  dom.progressCard.hidden = false;
  dom.emptyState.hidden = true;
  dom.progressCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
  startTimer();

  const fd = new FormData();
  for (const file of descriptor.files) {
    fd.append("files[]", file, file.name);
  }
  if (descriptor.productId) fd.append("product_id", descriptor.productId);
  fd.append("include_rewrite", descriptor.includeRewrite ? "true" : "false");
  fd.append("variants", String(descriptor.variants || 3));
  if (Array.isArray(feedbackList) && feedbackList.length > 0) {
    fd.append("user_feedback", JSON.stringify(feedbackList));
  }

  let succeeded = false;
  try {
    const response = await fetch("/api/v1/check/batch", {
      method: "POST",
      headers: authHeaders(),
      body: fd,
      signal: controller.signal,
    });
    if (controller.signal.aborted) return;
    if (!response.ok) {
      let detail = `Ошибка сервера (HTTP ${response.status})`;
      try {
        const body = await response.json();
        if (body?.detail) detail = body.detail;
      } catch (_err) {
        // non-JSON
      }
      if (controller.signal.aborted) return;
      if (response.status === 401) {
        showInputError("Требуется авторизация", detail, { showTokenAction: state.apiAuthMode === "local" });
        handleUnauthorized(detail);
      } else {
        showInputError(
          response.status === 413 ? "Пакет превышает лимит" : "Ошибка пакетной проверки",
          detail,
        );
      }
      showToast(detail, "err");
      return;
    }

    const batchReport = await response.json();
    if (controller.signal.aborted) return;
    const checkRunId = response.headers.get("X-Check-Run-Id") || null;
    const totalCritical = computeBatchCriticalCount(batchReport);
    setProgressBar(100);
    dom.progressCard.classList.add("is-complete");
    dom.progressStageLabel.textContent = "Пакетная проверка завершена";

    const entry = {
      id: checkRunId ? `srv-${checkRunId}` : `batch-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      checkRunId,
      kind: "batch",
      createdAt: new Date(),
      snippet: descriptor.snippet,
      brandId: descriptor.brandId || null,
      brandName: descriptor.brandName || null,
      productId: descriptor.productId || null,
      productName: descriptor.productName || null,
      ohlpVersion: descriptor.ohlpVersion || null,
      sourceKind: "batch",
      batchReport,
      isCompliant: isBatchCompliant(batchReport),
      criticalCount: totalCritical,
      waiverNote: "",
      iteration: 1,
      feedback: [...feedbackList],
      counts: { CRITICAL: totalCritical, WARNING: 0, RECOMMENDATION: 0 },
      approved: false,
      approvedPath: null,
      isServerStub: false,
    };

    state.history.unshift(entry);
    if (state.history.length > MAX_HISTORY_ITEMS) state.history.length = MAX_HISTORY_ITEMS;
    state.activeEntryId = entry.id;
    state.activeEntryObj = entry;
    state.activeDrillEntry = null;
    state.batchDrillReturnId = null;

    setAppView("results");
    setInputCollapsed(true);
    closeRefineDrawer();
    renderHistory();
    renderActiveEntry();
    succeeded = true;
    showToast(`Пакет проверен: ${batchReport.items?.length || 0} файл(ов)`, "ok");
    if (state.apiAuthMode === "rbac") {
      await fetchServerHistory();
    }
  } catch (err) {
    if (err?.name === "AbortError" || controller.signal.aborted) {
      if (!controller.signal.aborted || state.abortController === controller) {
        showToast("Пакетная проверка отменена.", "warn");
      }
      return;
    }
    const msg = "Не удалось связаться с локальным сервером. Проверьте, что сервер запущен.";
    showInputError("Сетевая ошибка", msg);
    showToast(msg, "err");
  } finally {
    if (state.abortController === controller) {
      stopTimer();
      state.running = false;
      state.abortController = null;
      updateRunButtonState();
      if (succeeded) {
        state.hideProgressTimerId = window.setTimeout(() => {
          state.hideProgressTimerId = null;
          if (!state.running && getActiveEntry()) {
            dom.progressCard.hidden = true;
            dom.stageStepper.hidden = false;
          }
        }, 800);
      } else {
        dom.progressCard.hidden = true;
        dom.stageStepper.hidden = false;
        dom.emptyState.hidden = Boolean(getActiveEntry());
      }
    }
  }
}

async function executeCheck(descriptor, feedbackList = [], { onFailureRollback = null } = {}) {
  if (descriptor.mode === "batch") {
    return executeBatchCheck(descriptor, feedbackList);
  }
  if (state.running) return;
  if (state.apiAuthMode === "rbac" && state.currentUser?.brand_ids !== null && !descriptor.productId) {
    showInputError("Выберите препарат", "Для вашей учётной записи необходимо выбрать бренд и препарат перед запуском проверки.");
    return;
  }
  clearInputError();
  closeExportMenu();

  state.running = true;
  const controller = new AbortController();
  state.abortController = controller;
  if (state.hideProgressTimerId !== null) {
    window.clearTimeout(state.hideProgressTimerId);
    state.hideProgressTimerId = null;
  }
  updateRunButtonState();

  dom.stageStepper.hidden = false;
  resetProgressStepper(descriptor.includeRewrite, descriptor.mode);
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
      signal: controller.signal,
    });
    if (controller.signal.aborted) return;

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
      if (controller.signal.aborted) return;
      if (response.status === 401) {
        showInputError("Требуется авторизация", detail, { showTokenAction: state.apiAuthMode === "local" });
        handleUnauthorized(detail);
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
      if (controller.signal.aborted) return;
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
    if (controller.signal.aborted) return;

    if (streamError) {
      const code = streamError.status_code || 500;
      const msg = streamError.detail || "Ошибка во время выполнения проверки.";
      showInputError(
        code === 401 ? "Требуется авторизация" : "Проверка завершилась с ошибкой",
        msg,
        { showTokenAction: code === 401 && state.apiAuthMode === "local" },
      );
      if (code === 401) handleUnauthorized(msg);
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
    dom.progressSubMessage.textContent = "Отчёт сформирован и добавлен в историю.";

    const entry = createHistoryEntry(descriptor, finalResult, feedbackList);
    state.history.unshift(entry);
    if (state.history.length > MAX_HISTORY_ITEMS) {
      state.history.length = MAX_HISTORY_ITEMS;
    }
    state.activeEntryId = entry.id;
    state.activeEntryObj = entry;
    state.activeDrillEntry = null;
    state.batchDrillReturnId = null;
    state.activeVariantIdx = 0;
    state.diffModeByVariant = {};

    setAppView("results");
    setInputCollapsed(true);
    closeRefineDrawer();
    renderHistory();
    renderActiveEntry();
    succeeded = true;
    showToast(`Проверка завершена за ${Number(finalResult.elapsed_s || 0).toFixed(1)} с`, "ok");
    if (state.apiAuthMode === "rbac") {
      await fetchServerHistory();
    }
  } catch (err) {
    if (err?.name === "AbortError" || controller.signal.aborted) {
      if (!controller.signal.aborted || state.abortController === controller) {
        showToast("Проверка отменена.", "warn");
      }
      if (onFailureRollback) onFailureRollback();
      return;
    }
    const msg = "Не удалось связаться с локальным сервером. Проверьте, что сервер запущен.";
    showInputError("Сетевая ошибка", msg);
    showToast(msg, "err");
    if (onFailureRollback) onFailureRollback();
  } finally {
    if (state.abortController === controller) {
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
}

function computeBatchCriticalCount(batchReport) {
  if (typeof batchReport?.total_critical === "number" && Number.isFinite(batchReport.total_critical)) {
    return batchReport.total_critical;
  }
  const items = Array.isArray(batchReport?.items) ? batchReport.items : [];
  return items.reduce((sum, item) => sum + countBySeverity(item?.report?.violations).CRITICAL, 0);
}

function isBatchCompliant(batchReport) {
  const items = Array.isArray(batchReport?.items) ? batchReport.items : [];
  return items.every((item) => !item.error && item.report && isReportCompliant(item.report));
}

function getBatchIncompleteItems(batchReport) {
  const items = Array.isArray(batchReport?.items) ? batchReport.items : [];
  return items.filter((item) => item?.report && isIncompleteReport(item.report));
}

function createHistoryEntry(descriptor, checkResult, feedbackList) {
  const report = checkResult.report;
  const counts = countBySeverity(report.violations);
  const iteration = feedbackList.length + 1;
  const checkRunId = typeof checkResult?.check_run_id === "string" && checkResult.check_run_id.trim()
    ? checkResult.check_run_id.trim()
    : null;
  return {
    id: checkRunId ? `srv-${checkRunId}` : `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    checkRunId,
    kind: "single",
    createdAt: new Date(),
    request: { ...descriptor },
    brandId: descriptor.brandId || null,
    brandName: descriptor.brandName || null,
    productId: descriptor.productId || null,
    productName: descriptor.productName || null,
    ohlpVersion: descriptor.ohlpVersion || null,
    sourceKind: report.source_kind || descriptor.mode,
    snippet: descriptor.snippet || (report.extracted_text || "").slice(0, 84) || "Проверка креатива",
    iteration,
    result: checkResult,
    batchReport: null,
    feedback: [...feedbackList],
    counts,
    isCompliant: isReportCompliant(report),
    criticalCount: counts.CRITICAL,
    waiverNote: "",
    approved: false,
    approvedPath: null,
    isServerStub: false,
  };
}

function getActiveEntry() {
  if (!state.activeEntryId) return null;
  if (state.activeDrillEntry && state.activeDrillEntry.id === state.activeEntryId) {
    return state.activeDrillEntry;
  }
  const found = state.history.find((item) => item.id === state.activeEntryId);
  if (found) return found;
  if (state.activeEntryObj && state.activeEntryObj.id === state.activeEntryId) {
    return state.activeEntryObj;
  }
  return null;
}

// ─── Session / Server History Drawer ────────────────────────────────────────
function renderHistory() {
  dom.historyCount.textContent = String(state.history.length);
  dom.historyCount.dataset.zero = state.history.length === 0 ? "true" : "false";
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
    const isActive = entry.id === state.activeEntryId || entry.id === state.batchDrillReturnId;
    const isBatch = entry.kind === "batch";
    const incomplete = !isBatch && entry.result?.report && isIncompleteReport(entry.result.report);
    const critCount = isBatch ? (entry.criticalCount || 0) : (entry.counts?.CRITICAL || 0);
    const statusBadge = !entry.isCompliant
      ? el("span", { className: "badge badge--critical", text: critCount > 0 ? `${critCount} крит.` : "Ошибка" })
      : incomplete
        ? el("span", { className: "badge badge--warning", text: "Неполн." })
        : el("span", { className: "badge badge--ok", text: "ОК" });

    const badges = [statusBadge];
    if (isBatch) {
      const cnt = entry.batchReport?.items?.length;
      badges.push(el("span", { className: "badge badge--neutral", text: cnt ? `Пакет (${cnt})` : "Пакет" }));
    } else if (entry.result?.report?.drug_class) {
      const drug = DRUG_CLASS_LABELS[entry.result.report.drug_class] || entry.result.report.drug_class;
      badges.push(el("span", { className: "badge badge--neutral", text: drug }));
    } else if (entry.productName) {
      badges.push(el("span", { className: "badge badge--neutral", text: entry.productName }));
    }
    if (entry.iteration > 1) {
      badges.push(el("span", { className: "badge badge--neutral", text: `итер. ${entry.iteration}` }));
    }
    if (entry.approved) {
      badges.push(el("span", { className: "badge badge--ok", text: "в БЗ" }));
    }

    const srcKind = entry.sourceKind || entry.result?.report?.source_kind || entry.request?.mode || "";
    const btn = el("button", {
      type: "button",
      className: isActive ? "history-item is-active" : "history-item",
      role: "listitem",
      "aria-current": isActive ? "true" : null,
      onClick: () => openHistoryEntry(entry),
    }, [
      el("div", { className: "history-item-top" }, [
        el("span", { text: SOURCE_KIND_LABELS[srcKind] || srcKind || "Проверка" }),
        el("span", { className: "tabular", text: formatTimeShort(entry.createdAt) }),
      ]),
      el("div", { className: "history-item-snippet", text: entry.snippet }),
      el("div", { className: "history-item-badges" }, badges),
    ]);
    dom.historyList.appendChild(btn);
  }
}

// ─── Results Rendering (Single & Batch) ─────────────────────────────────────
function renderVerdictIcon(targetNode, tone) {
  clearNode(targetNode);
  if (tone === "ok") {
    targetNode.appendChild(createSvgIcon([{ tag: "polyline", attrs: { points: "20 6 9 17 4 12" } }], 16));
  } else if (tone === "warn") {
    targetNode.appendChild(createSvgIcon([
      { tag: "line", attrs: { x1: 12, y1: 8, x2: 12, y2: 13 } },
      { tag: "circle", attrs: { cx: 12, cy: 17, r: 0.6, fill: "currentColor" } },
    ], 16));
  } else {
    targetNode.appendChild(createSvgIcon([
      { tag: "line", attrs: { x1: 18, y1: 6, x2: 6, y2: 18 } },
      { tag: "line", attrs: { x1: 6, y1: 6, x2: 18, y2: 18 } },
    ], 15));
  }
}

function renderBatchView(entry) {
  const batch = entry.batchReport;
  const items = Array.isArray(batch?.items) ? batch.items : [];
  const failedItems = items.filter((item) => Boolean(item.error)).length;
  const totalCritical = computeBatchCriticalCount(batch);
  const compliant = isBatchCompliant(batch);
  const incompleteItems = getBatchIncompleteItems(batch);

  setAppView("results");
  updateSerpHeaderSummary(entry);
  dom.emptyState.hidden = true;
  dom.resultsView.hidden = true;
  dom.batchResultsView.hidden = false;

  let tone = "ok";
  let title = "Пакет соответствует требованиям ФЗ-38";
  let desc = "Критических нарушений и ошибок обработки среди загруженных баннеров не выявлено.";
  let shortStatus = "Соответствует";
  if (!compliant) {
    tone = "crit";
    title = `Пакет требует доработки (критичных: ${totalCritical}, ошибок: ${failedItems})`;
    desc = "Один или несколько баннеров содержат критические нарушения или не были обработаны.";
    shortStatus = "Не соответствует";
  } else if (incompleteItems.length > 0) {
    tone = "warn";
    title = "Пакетная проверка выполнена не полностью";
    desc = `Часть проверок не завершилась у ${incompleteItems.length} баннер(ов). Повторите проверку перед запуском.`;
    shortStatus = "Неполная";
  }

  dom.batchVerdictBanner.className = `verdict-banner verdict-banner--${tone}`;
  renderVerdictIcon(dom.batchVerdictIcon, tone);
  dom.batchVerdictTitle.textContent = title;
  dom.batchVerdictDesc.textContent = desc;

  clearNode(dom.batchVerdictMeta);
  if (entry.brandName) {
    dom.batchVerdictMeta.appendChild(el("span", { className: "verdict-chip", text: entry.brandName }));
  }
  if (entry.productName) {
    dom.batchVerdictMeta.appendChild(el("span", { className: "verdict-chip", text: entry.productName }));
  }
  if (entry.ohlpVersion) {
    dom.batchVerdictMeta.appendChild(el("span", { className: "verdict-chip", text: `ОХЛП: ${entry.ohlpVersion}` }));
  }

  dom.batchKpiTotal.textContent = String(items.length);
  dom.batchKpiCrit.textContent = String(totalCritical);
  dom.batchKpiCritCard.className = totalCritical > 0 ? "metric-chip metric-chip--crit" : "metric-chip";
  dom.batchKpiErr.textContent = String(failedItems);
  dom.batchKpiErrCard.className = failedItems > 0 ? "metric-chip metric-chip--crit" : "metric-chip";
  dom.batchKpiStatus.textContent = shortStatus;
  dom.batchKpiSub.textContent = compliant && incompleteItems.length === 0 ? "без блокеров" : "нужно внимание";
  dom.batchKpiStatusCard.className = `metric-chip metric-chip--${tone}`;

  if (incompleteItems.length > 0) {
    dom.batchIncompleteAlert.hidden = false;
    dom.batchIncompleteText.textContent = incompleteItems.map((it) => {
      const reasons = [];
      const fc = getFailedCheckers(it.report);
      if (fc.length > 0) reasons.push(`сбой: ${fc.map(formatCheckerName).join(", ")}`);
      if (hasContrastUnavailable(it.report)) reasons.push("контраст не измерен");
      return `${it.filename} (${reasons.join("; ")})`;
    }).join(" · ");
  } else {
    dom.batchIncompleteAlert.hidden = true;
  }

  clearNode(dom.batchMatrixBody);
  items.forEach((item, itemIndex) => {
    const sizeText = Array.isArray(item.image_size) && item.image_size.length === 2
      ? `${item.image_size[0]}×${item.image_size[1]}`
      : "—";
    if (item.error || !item.report) {
      dom.batchMatrixBody.appendChild(
        el("tr", null, [
          el("td", { text: item.filename || "—" }),
          el("td", { className: "tabular", text: sizeText }),
          el("td", null, [el("span", { className: "badge badge--critical", text: "ОШИБКА" })]),
          el("td", { text: "—" }),
          el("td", { text: "—" }),
          el("td", { text: "—" }),
          el("td", { text: item.error || "Не удалось обработать баннер" }),
          el("td", { text: "—" }),
        ]),
      );
      return;
    }

    const rep = item.report;
    const c = countBySeverity(rep.violations);
    const inc = isIncompleteReport(rep);
    const repOk = isReportCompliant(rep);
    const badge = !repOk
      ? el("span", { className: "badge badge--critical", text: "БЛОКЕР" })
      : inc
        ? el("span", { className: "badge badge--warning", text: "НЕПОЛН." })
        : el("span", { className: "badge badge--ok", text: "ОК" });

    const geo = rep.banner_geometry;
    const areaText = geo ? `${Number(geo.disclaimer_area_pct).toFixed(1)}% / ≥ ${Number(geo.required_area_pct).toFixed(0)}%` : "—";
    const contrastText = geo && typeof geo.min_contrast_ratio === "number"
      ? `${geo.min_contrast_ratio.toFixed(2)}:1`
      : hasContrastUnavailable(rep)
        ? "не измерен"
        : "—";

    const noteParts = [];
    const seen = new Set();
    for (const { violation: v } of sortedViolationsWithIndex(rep.violations)) {
      if (seen.has(v.rule_id)) continue;
      seen.add(v.rule_id);
      noteParts.push(RULE_LABELS[v.rule_id] || v.rule_id);
      if (noteParts.length >= 2) break;
    }
    if (getFailedCheckers(rep).length > 0) noteParts.push(`Сбой: ${getFailedCheckers(rep).map(formatCheckerName).join(", ")}`);
    if (hasContrastUnavailable(rep)) noteParts.push("Контраст не измерен");

    const openBtn = el("button", {
      type: "button",
      className: "secondary-btn secondary-btn--sm",
      text: "Открыть",
      onClick: () => drillIntoBatchItem(entry, item, sizeText, itemIndex),
    });

    dom.batchMatrixBody.appendChild(
      el("tr", null, [
        el("td", { text: item.filename || "—" }),
        el("td", { className: "tabular", text: sizeText }),
        el("td", null, [badge]),
        el("td", { className: "tabular", text: `${c.CRITICAL} / ${c.WARNING} / ${c.RECOMMENDATION}` }),
        el("td", { className: "tabular", text: areaText }),
        el("td", { className: "tabular", text: contrastText }),
        el("td", { text: noteParts.length > 0 ? noteParts.join("; ") : "Без замечаний" }),
        el("td", null, [openBtn]),
      ]),
    );
  });

  dom.batchWaiverNoteInput.value = entry.waiverNote || "";
}

function drillIntoBatchItem(batchEntry, item, sizeText, itemIndex = null) {
  const rep = item.report;
  const drillId = `drill-${batchEntry.id}-${itemIndex !== null ? itemIndex : item.filename}`;
  const drillEntry = {
    id: drillId,
    checkRunId: batchEntry.checkRunId || null,
    batchItemIndex: typeof itemIndex === "number" ? itemIndex : null,
    kind: "single",
    isBatchItem: true,
    batchItemLabel: `${item.filename} (${sizeText})`,
    createdAt: batchEntry.createdAt,
    request: null,
    brandId: batchEntry.brandId,
    brandName: batchEntry.brandName,
    productId: batchEntry.productId,
    productName: batchEntry.productName,
    ohlpVersion: batchEntry.ohlpVersion,
    sourceKind: rep.source_kind || "image",
    snippet: item.filename,
    iteration: 1,
    result: {
      report: rep,
      elapsed_s: 0,
      annotated_segments: buildAnnotatedSegmentsLocal(rep.extracted_text || "", rep.violations || []),
      variant_diffs: {},
    },
    feedback: [],
    counts: countBySeverity(rep.violations),
    isCompliant: isReportCompliant(rep),
    waiverNote: batchEntry.waiverNote || "",
    approved: false,
    approvedPath: null,
    isServerStub: false,
  };
  state.batchDrillReturnId = batchEntry.id;
  state.activeDrillEntry = drillEntry;
  state.activeEntryId = drillId;
  state.activeVariantIdx = 0;
  state.diffModeByVariant = {};
  renderActiveEntry();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function updateApproveButtonState(entry) {
  if (entry.approved) {
    dom.approveBtn.disabled = true;
    dom.approveBtn.setAttribute("aria-disabled", "true");
    dom.approveBtn.title = "Отчёт уже утверждён в базу знаний";
    dom.approveBtnLabel.textContent = "Уже утверждён";
    return;
  }
  const allowed = canApproveForBrand(entry.brandId);
  if (!allowed) {
    dom.approveBtn.disabled = true;
    dom.approveBtn.setAttribute("aria-disabled", "true");
    dom.approveBtn.title = "Утверждение в базу знаний доступно только медсоветнику / юристу или администратору.";
    dom.approveBtnLabel.textContent = "Утвердить в базу знаний";
    return;
  }
  dom.approveBtn.disabled = false;
  dom.approveBtn.removeAttribute("aria-disabled");
  dom.approveBtn.title = "";
  dom.approveBtnLabel.textContent = "Утвердить в базу знаний";
}

function renderActiveEntry() {
  const entry = getActiveEntry();
  if (!entry) {
    dom.resultsView.hidden = true;
    dom.batchResultsView.hidden = true;
    dom.emptyState.hidden = true;
    setAppView("home");
    return;
  }

  if (entry.kind === "batch") {
    renderBatchView(entry);
    return;
  }

  if (!entry.result || !entry.result.report) {
    dom.resultsView.hidden = true;
    dom.batchResultsView.hidden = true;
    dom.emptyState.hidden = true;
    setAppView("home");
    return;
  }

  const { report, elapsed_s: elapsedS, annotated_segments: segments } = entry.result;
  const counts = countBySeverity(report.violations);
  const verdict = formatVerdict(report);
  const failed = getFailedCheckers(report);
  const contrastMissing = hasContrastUnavailable(report);
  const violationsCount = Array.isArray(report.violations) ? report.violations.length : 0;
  const variantsCount = Array.isArray(report.rewrite_variants) ? report.rewrite_variants.length : 0;

  setAppView("results");
  updateSerpHeaderSummary(entry);
  dom.emptyState.hidden = true;
  dom.batchResultsView.hidden = true;
  dom.resultsView.hidden = false;

  // SERP Persona Tab Counters & Inline Quick Metrics
  dom.personaLegalCount.textContent = violationsCount > 0 ? String(violationsCount) : "";
  dom.personaMarketerCount.textContent = variantsCount > 0 ? String(variantsCount) : "";
  clearNode(dom.serpQuickMetrics);
  const drugLabelShort = DRUG_CLASS_LABELS[report.drug_class] || report.drug_class || "—";
  dom.serpQuickMetrics.appendChild(el("span", { className: "badge badge--neutral", text: drugLabelShort }));
  if (counts.CRITICAL > 0) {
    dom.serpQuickMetrics.appendChild(
      el("span", { className: "badge badge--critical tabular", text: `Критичных: ${counts.CRITICAL}` }),
    );
  } else if (isIncompleteReport(report)) {
    dom.serpQuickMetrics.appendChild(el("span", { className: "badge badge--warning", text: "Проверка неполная" }));
  } else {
    dom.serpQuickMetrics.appendChild(el("span", { className: "badge badge--ok", text: "Без блокеров" }));
  }
  if (report.banner_geometry) {
    const geoArea = Number(report.banner_geometry.disclaimer_area_pct || 0).toFixed(1);
    dom.serpQuickMetrics.appendChild(
      el("span", {
        className: report.banner_geometry.passed ? "badge badge--ok tabular" : "badge badge--critical tabular",
        text: `Дисклеймер: ${geoArea}%`,
      }),
    );
  }

  if (entry.isBatchItem && state.batchDrillReturnId) {
    dom.batchBackBar.hidden = false;
    dom.batchBackLabel.textContent = entry.batchItemLabel || entry.snippet;
    dom.refineToggleBtn.hidden = true;
  } else {
    dom.batchBackBar.hidden = true;
    dom.refineToggleBtn.hidden = !entry.request;
  }

  // Verdict Banner
  dom.verdictBanner.className = `verdict-banner verdict-banner--${verdict.tone}`;
  renderVerdictIcon(dom.verdictIcon, verdict.tone);
  dom.verdictTitle.textContent = verdict.title;
  dom.verdictDesc.textContent = verdict.desc;

  clearNode(dom.verdictMeta);
  if (elapsedS > 0) {
    dom.verdictMeta.appendChild(
      el("span", { className: "verdict-chip tabular", text: `За ${Number(elapsedS).toFixed(1)} с` }),
    );
  }
  if (entry.brandName || entry.productName) {
    dom.verdictMeta.appendChild(
      el("span", {
        className: "verdict-chip",
        text: [entry.brandName, entry.productName].filter(Boolean).join(" · "),
      }),
    );
  }
  if (entry.ohlpVersion) {
    dom.verdictMeta.appendChild(
      el("span", { className: "verdict-chip", text: `ОХЛП: ${entry.ohlpVersion}` }),
    );
  }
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
      el("span", { className: "verdict-chip", text: `Распознано страниц: ${report.metadata.ocr_pages}` }),
    );
  }

  // Compact Fact Box Metrics (+ Banner Geometry row when applicable)
  dom.kpiDrugClass.textContent = DRUG_CLASS_LABELS[report.drug_class] || report.drug_class;
  dom.kpiSourceKind.textContent = SOURCE_KIND_LABELS[report.source_kind] || report.source_kind;
  dom.kpiTotalViolations.textContent = String((report.violations || []).length);
  dom.kpiSevBreakdown.textContent = `${counts.CRITICAL} крит. · ${counts.WARNING} пред. · ${counts.RECOMMENDATION} рек.`;
  dom.kpiCriticalCount.textContent = String(counts.CRITICAL);
  dom.kpiCriticalCard.className = counts.CRITICAL > 0 ? "fact-row fact-row--crit" : "fact-row";
  dom.kpiFz38Status.textContent = verdict.short;
  dom.kpiFz38Sub.textContent = isReportCompliant(report) && !isIncompleteReport(report)
    ? "запуск без блокеров"
    : "требуется внимание";
  dom.kpiStatusCard.className = `fact-row fact-row--${verdict.tone}`;

  const geo = report.banner_geometry;
  if (geo || contrastMissing) {
    dom.kpiBannerGeometry.hidden = false;
    if (geo) {
      const areaPct = Number(geo.disclaimer_area_pct || 0).toFixed(1);
      const reqPct = Number(geo.required_area_pct || 5).toFixed(0);
      dom.kpiGeoArea.textContent = geo.disclaimer_found
        ? `${areaPct}% (нужно ≥ ${reqPct}%)`
        : `Не найден (≥ ${reqPct}%)`;
      if (typeof geo.min_contrast_ratio === "number") {
        dom.kpiGeoContrast.textContent = `Контраст: ${geo.min_contrast_ratio.toFixed(2)}:1`;
      } else if (contrastMissing) {
        dom.kpiGeoContrast.textContent = "Контраст не измерен";
      } else {
        dom.kpiGeoContrast.textContent = "Контраст: не измерялся";
      }
      dom.kpiBannerGeometry.className = !geo.passed
        ? "fact-row fact-row--geo fact-row--crit"
        : contrastMissing
          ? "fact-row fact-row--geo fact-row--warn"
          : "fact-row fact-row--geo fact-row--ok";
    } else {
      dom.kpiGeoArea.textContent = "Не измерена";
      dom.kpiGeoContrast.textContent = "Контраст не измерен";
      dom.kpiBannerGeometry.className = "fact-row fact-row--geo fact-row--warn";
    }
  } else {
    dom.kpiBannerGeometry.hidden = true;
  }

  // Partial results / incomplete warning (failed_checkers + banner_contrast_unavailable)
  if (failed.length > 0 || contrastMissing) {
    dom.partialAlert.hidden = false;
    clearNode(dom.partialAlertText);
    if (failed.length > 0) {
      dom.partialAlertText.appendChild(
        document.createTextNode("Не удалось выполнить следующие проверки: "),
      );
      failed.forEach((name, idx) => {
        if (idx > 0) dom.partialAlertText.appendChild(document.createTextNode(", "));
        dom.partialAlertText.appendChild(el("strong", { text: formatCheckerName(name) }));
      });
      dom.partialAlertText.appendChild(document.createTextNode(". "));
    }
    if (contrastMissing) {
      dom.partialAlertText.appendChild(
        document.createTextNode("Не удалось прочитать изображение баннера для измерения контрастности дисклеймера. "),
      );
    }
    dom.partialAlertText.appendChild(
      document.createTextNode("Отчёт содержит неполные результаты — повторите проверку перед запуском."),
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

  // Waiver note
  dom.waiverNoteInput.value = entry.waiverNote || "";

  // Approve button & notice (role-gated in RBAC mode)
  updateApproveButtonState(entry);
  if (entry.approved) {
    dom.approvedNotice.hidden = false;
    dom.approvedNotice.textContent = "Отчёт утверждён и добавлен в базу знаний.";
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
      `Страница обрезана до ${report.metadata.truncated_to || "?"} из ${report.metadata.original_length || "?"} символов. ` +
      "Для проверки нижней части страницы или частых вопросов скопируйте раздел отдельно во вкладку «Текст».";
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
    const spanBtn = el("span", {
      role: "button",
      tabindex: "0",
      className: `hl ${sevMeta.hlClass}`,
      title: `${sevMeta.label}: ${ruleLabel} — нажмите для перехода к нарушению`,
      "aria-label": `Перейти к нарушению: ${sevMeta.label}, ${ruleLabel}`,
      dataset: { violationIndex: seg.violation_index },
      text: seg.text || "",
      onClick: () => jumpToViolationRow(seg.violation_index),
      onKeydown: (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          jumpToViolationRow(seg.violation_index);
        }
      },
    });
    dom.annotatedText.appendChild(spanBtn);
  }
}

function jumpToViolationRow(origIndex) {
  const activePanel = state.persona === "marketer" ? dom.personaMarketerPanel : dom.personaLegalPanel;
  const target = activePanel.querySelector(`[data-violation-index="${CSS.escape(String(origIndex))}"]`);
  if (!target) {
    showToast("Нарушение не найдено в текущем разделе.", "warn");
    return;
  }
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.classList.remove("row-flash");
  // Force reflow so rapid consecutive clicks restart the flash animation.
  void target.offsetWidth;
  target.classList.add("row-flash");
}

function buildViolationsTable(
  violations,
  { includeIntent = false, includePrecedents = false, drugClass = null } = {},
) {
  const sorted = sortedViolationsWithIndex(violations);
  const list = el("div", { className: "violations-list" });

  sorted.forEach(({ violation: v, origIndex }, idx) => {
    const sevMeta = SEVERITY_META[v.severity] || { label: v.severity, badgeClass: "badge--neutral" };
    const ruleLabel = RULE_LABELS[v.rule_id] || v.rule_id;
    const sourceLabel = formatRuleSource(v.rule_id, drugClass);

    const cardChildren = [
      el("div", { className: "v-card-head" }, [
        el("div", { className: "v-card-title-wrap" }, [
          el("span", { className: `badge ${sevMeta.badgeClass}`, text: sevMeta.label }),
          el("span", { className: "v-card-title", text: `${idx + 1}. ${ruleLabel}` }),
        ]),
        sourceLabel ? el("span", { className: "v-card-art", text: sourceLabel }) : null,
      ]),
      el("div", { className: "v-compare" }, [
        el("div", { className: v.quote ? "v-quote-box" : "v-quote-box v-quote-box--absent" }, [
          el("span", { className: "v-box-kicker", text: "Было в креативе" }),
          document.createTextNode(v.quote ? `«${v.quote}»` : "(отсутствует в креативе)"),
        ]),
        el("div", { className: "v-fix-box" }, [
          el("span", { className: "v-box-kicker", text: "Рекомендуемая правка" }),
          document.createTextNode(v.suggested_fix || "—"),
        ]),
      ]),
      el("p", { className: "v-explanation", text: v.explanation || "" }),
    ];

    if (includeIntent && v.intent_hypothesis) {
      cardChildren.push(
        el("div", { className: "v-extra-note" }, [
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
      cardChildren.push(
        el("div", { className: "v-extra-note" }, [
          el("strong", { text: "Похожие дела: " }),
          document.createTextNode(summaryPieces.join("; ")),
        ]),
      );
    }

    list.appendChild(
      el("article", { className: "violation-card", dataset: { violationIndex: origIndex } }, cardChildren),
    );
  });

  return list;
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

  // Compact severity summary strip
  dom.personaLegalPanel.appendChild(
    el("div", { className: "sev-strip" }, [
      el("div", { className: "sev-pill-card sev-pill-card--crit" }, [
        el("div", null, [
          el("span", { className: "sev-pill-label", text: "Блокеры запуска" }),
          el("span", { className: "sev-pill-sub", text: "высокий риск штрафа ФАС" }),
        ]),
        el("span", { className: "sev-pill-num tabular", text: String(counts.CRITICAL) }),
      ]),
      el("div", { className: "sev-pill-card sev-pill-card--warn" }, [
        el("div", null, [
          el("span", { className: "sev-pill-label", text: "Рискованные" }),
          el("span", { className: "sev-pill-sub", text: "нужна юридическая оценка" }),
        ]),
        el("span", { className: "sev-pill-num tabular", text: String(counts.WARNING) }),
      ]),
      el("div", { className: "sev-pill-card sev-pill-card--rec" }, [
        el("div", null, [
          el("span", { className: "sev-pill-label", text: "Рекомендации" }),
          el("span", { className: "sev-pill-sub", text: "на усмотрение" }),
        ]),
        el("span", { className: "sev-pill-num tabular", text: String(counts.RECOMMENDATION) }),
      ]),
    ]),
  );

  // Prioritized Violations Stream
  const tableCard = el("section", { className: "surface-card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Найденные нарушения" }),
      el("p", { className: "section-sub", text: "По приоритету · статьи ФЗ-38 и практика ФАС" }),
    ]),
  ]);
  if (Array.isArray(report.violations) && report.violations.length > 0) {
    tableCard.appendChild(
      buildViolationsTable(report.violations, {
        includeIntent: false,
        includePrecedents: true,
        drugClass: report.drug_class,
      }),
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
      const artRef = formatRuleSource(v.rule_id, report.drug_class);
      const cardsGrid = el("div", { className: "prec-cards" });
      for (const ref of v.precedents) {
        cardsGrid.appendChild(buildPrecedentCard(ref));
      }
      groups.appendChild(
        el("div", { className: "prec-group" }, [
          el("div", { className: "prec-group-head" }, [
            el("span", { className: "badge badge--critical", text: "КРИТИЧНО" }),
            el("strong", { text: ruleLabel }),
            artRef ? el("span", { className: "v-card-art", text: `${artRef} · дел: ${v.precedents.length}` }) : null,
          ]),
          v.quote ? el("blockquote", { className: "prec-group-quote", text: `«${v.quote}»` }) : null,
          cardsGrid,
        ]),
      );
    }
    dom.personaLegalPanel.appendChild(
      el("section", { className: "surface-card" }, [
        el("div", { className: "section-head" }, [
          el("h3", { className: "section-title", text: "Прецеденты ФАС по критичным нарушениям" }),
          el("p", { className: "section-sub", text: "Из базы решений ФАС и утверждённых отчётов" }),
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
                  className: "secondary-btn secondary-btn--sm",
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
      el("summary", { className: "collapse-summary" }, [
        el("span", { text: `Безопасные варианты формулировок (${countLabel}) — справочно` }),
        createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 16),
      ]),
      body,
    ]);
    dom.personaLegalPanel.appendChild(el("section", { className: "surface-card collapse-card" }, [details]));
  }
}

// ─── Brand-Manager Persona View ─────────────────────────────────────────────
function renderScoreBreakdown(score) {
  if (!score || !score.breakdown) {
    return el("p", {
      className: "muted",
      text: "Оценка качества временно недоступна.",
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
  const variantsCard = el("section", { className: "surface-card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Безопасные варианты формулировок" }),
      el("p", { className: "section-sub", text: "Выберите подачу под стиль бренда, сравните правки и скопируйте" }),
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
              ? "Соответствует ФЗ-38"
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
        card.appendChild(el("p", { className: "muted", text: "Сравнение с оригиналом недоступно — показан итоговый текст." }));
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
          el("summary", { className: "collapse-summary" }, [
            el("span", { text: `Остаточные нарушения (${activeVariant.recheck_violations.length})` }),
            createSvgIcon([{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], 15),
          ]),
          rvList,
        ]),
      );
    }

    // Per-variant feedback
    const fbTextarea = el("textarea", {
      className: "field-textarea field-textarea--sm",
      rows: "2",
      placeholder: "Например: «Сделайте формулировку короче и теплее».",
      "aria-label": `Комментарий по варианту ${frameLabel}`,
    });
    const fbSubmit = el("button", {
      type: "button",
      className: "ya-cta-btn",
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
        el("summary", { className: "collapse-summary collapse-summary--subtle" }, [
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
        text: "Переписка не запускалась (опция «Переписать» была отключена). Включите её и перезапустите проверку.",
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

  // 2. Violations cards with intent_hypothesis
  const tableCard = el("section", { className: "surface-card" }, [
    el("div", { className: "section-head" }, [
      el("h3", { className: "section-title", text: "Что менять в исходнике" }),
      el("p", { className: "section-sub", text: "Фокус на «было → стало» и коммерческом замысле бренда" }),
    ]),
  ]);
  if (Array.isArray(report.violations) && report.violations.length > 0) {
    tableCard.appendChild(
      buildViolationsTable(report.violations, {
        includeIntent: true,
        includePrecedents: false,
        drugClass: report.drug_class,
      }),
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
      el("section", { className: "surface-card collapse-card" }, [
        el("details", null, [
          el("summary", { className: "collapse-summary" }, [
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
      const srcLabel = formatRuleSource(v.rule_id, report.drug_class);
      list.appendChild(
        el("li", null, [
          el("strong", { text: RULE_LABELS[v.rule_id] || v.rule_id }),
          srcLabel ? document.createTextNode(` — ${srcLabel}`) : null,
        ]),
      );
    }
    dom.personaMarketerPanel.appendChild(
      el("section", { className: "surface-card collapse-card" }, [
        el("details", null, [
          el("summary", { className: "collapse-summary" }, [
            el("span", { text: "Задействованные нормы ФЗ-38 и редполитики в этом отчёте" }),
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
  if (!entry || entry.approved || !entry.result?.report) return;
  if (!canApproveForBrand(entry.brandId)) {
    showToast("Утверждение в базу знаний доступно только медсоветнику / юристу или администратору.", "warn");
    return;
  }

  const isActive = () => getActiveEntry()?.id === entry.id;
  dom.approveBtn.disabled = true;
  dom.approveBtnLabel.textContent = "Утверждение…";
  try {
    const payload = {
      report: entry.result.report,
      feedback: entry.feedback,
    };
    if (entry.brandId) payload.brand_id = entry.brandId;
    if (entry.checkRunId) payload.check_run_id = entry.checkRunId;

    const resp = await fetch("/api/v1/reports/approve", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    if (resp.status === 401) {
      if (isActive()) updateApproveButtonState(entry);
      showToast("Требуется авторизация для утверждения отчёта.", "err");
      handleUnauthorized();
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
    showToast("Отчёт утверждён и добавлен в базу знаний", "ok");
  } catch (err) {
    if (isActive()) updateApproveButtonState(entry);
    showToast(`Не удалось утвердить отчёт: ${err?.message || "ошибка"}`, "err");
  }
}

async function downloadPassport(entry, format = "pdf", waiverNote = "") {
  if (!entry) return;
  const isBatch = entry.kind === "batch";
  const targetReport = isBatch ? entry.batchReport : entry.result?.report;
  if (!entry.checkRunId && !targetReport) return;

  const body = { format };
  const cleanedWaiver = String(waiverNote || "").trim();
  if (cleanedWaiver) {
    body.waiver_note = cleanedWaiver;
  }
  if (entry.checkRunId) {
    body.check_run_id = entry.checkRunId;
    if (typeof entry.batchItemIndex === "number") {
      body.batch_item_index = entry.batchItemIndex;
    }
  } else {
    body.report = targetReport;
    if (state.currentUser?.org_name) body.org_name = state.currentUser.org_name;
    if (entry.brandName) body.brand_name = entry.brandName;
    if (entry.productName) body.product_name = entry.productName;
    if (entry.ohlpVersion) body.ohlp_version = entry.ohlpVersion;
  }

  try {
    const resp = await fetch("/api/v1/reports/passport", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
    });
    if (resp.status === 401) {
      showToast("Требуется авторизация для формирования Паспорта пре-чека.", "err");
      handleUnauthorized();
      return;
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const errBody = await resp.json();
        if (errBody?.detail) detail = errBody.detail;
      } catch (_err) {
        // ignore
      }
      throw new Error(detail);
    }

    const blob = await resp.blob();
    if (cleanedWaiver) {
      entry.waiverNote = cleanedWaiver;
      if (entry.isBatchItem && state.batchDrillReturnId) {
        const parent = state.history.find((item) => item.id === state.batchDrillReturnId);
        if (parent) parent.waiverNote = cleanedWaiver;
      }
    }
    const disp = resp.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/i);
    const filename = match ? match[1] : `passport.${format}`;
    triggerBlobDownload(blob, filename);
    showToast(`Паспорт пре-чека скачан: ${filename}`, "ok");
  } catch (err) {
    showToast(`Ошибка формирования паспорта: ${err?.message || "неизвестная ошибка"}`, "err");
  }
}

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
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
  if (format === "passport-html") {
    return downloadPassport(entry, "html", dom.waiverNoteInput.value);
  }
  if (!entry.result?.report) return;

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
      showToast("Требуется авторизация для экспорта отчёта.", "err");
      handleUnauthorized();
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
    triggerBlobDownload(blob, filename);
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

  dom.homeLogoBtn.addEventListener("click", () => returnToHome({ clearActive: true }));
  dom.newCheckBtn.addEventListener("click", () => returnToHome({ clearActive: true }));

  dom.sidebarToggle.addEventListener("click", () => {
    closeSystemPopover();
    setSidebarOpen(!dom.sidebar.classList.contains("is-open"));
  });
  dom.sidebarCloseBtn.addEventListener("click", () => setSidebarOpen(false));
  dom.sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));

  dom.refOpenBtn.addEventListener("click", () => {
    closeSystemPopover();
    if (typeof dom.refDialog.showModal === "function") dom.refDialog.showModal();
  });
  dom.refCloseBtn.addEventListener("click", () => dom.refDialog.close());

  dom.systemInfoBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleSystemPopover();
  });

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

  // RBAC login modal & logout
  dom.loginForm.addEventListener("submit", handleLoginSubmit);
  dom.loginDialog.addEventListener("cancel", (event) => {
    if (state.apiAuthMode === "rbac" && !state.currentUser) {
      event.preventDefault();
    }
  });
  dom.logoutBtn.addEventListener("click", handleLogout);

  // Brand / Product / History filter
  dom.brandSelect.addEventListener("change", () => {
    state.selectedBrandId = dom.brandSelect.value;
    state.products = state.selectedBrandId
      ? state.allProducts.filter((p) => p.brand_id === state.selectedBrandId)
      : [];
    state.selectedProductId = state.products.length > 0 ? state.products[0].id : "";
    renderBrandSelectors();
  });
  dom.productSelect.addEventListener("change", () => {
    state.selectedProductId = dom.productSelect.value;
    const prod = getSelectedProduct();
    state.selectedBrandId = prod ? prod.brand_id : "";
    renderBrandSelectors();
  });
  dom.historyBrandFilter.addEventListener("change", () => {
    state.historyBrandFilter = dom.historyBrandFilter.value;
    fetchServerHistory();
  });

  // Catalog drawer
  dom.catalogManageBtn.addEventListener("click", () => openCatalogDialog("brands"));
  dom.catalogCloseBtn.addEventListener("click", () => dom.catalogDialog.close());
  dom.catalogTabs.forEach((btn) => {
    btn.addEventListener("click", () => setCatalogTab(btn.dataset.catalogTab));
  });
  dom.createBrandForm.addEventListener("submit", handleCreateBrand);
  dom.createProductForm.addEventListener("submit", handleCreateProduct);
  dom.uploadOhlpForm.addEventListener("submit", handleUploadOhlp);
  dom.stopwordsProductSelect.addEventListener("change", syncStopwordsTextarea);
  dom.stopwordsForm.addEventListener("submit", handleSaveStopwords);

  dom.inputCollapseBtn.addEventListener("click", () => {
    setInputCollapsed(!state.inputCollapsed);
    if (!state.inputCollapsed && state.mode === "text") {
      dom.inputText.focus();
      autoResizeTextarea();
    }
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

  wireDropzone(dom.batchDropzone, dom.batchFileInput, acceptBatchFiles, { multiple: true });
  dom.clearBatchFiles.addEventListener("click", clearBatchFiles);

  wireDropzone(dom.officeDropzone, dom.officeFileInput, acceptOfficeFile);
  dom.clearOfficeFile.addEventListener("click", clearOfficeFile);

  dom.batchBackBtn.addEventListener("click", () => {
    const returnId = state.batchDrillReturnId;
    state.batchDrillReturnId = null;
    state.activeDrillEntry = null;
    if (returnId) {
      state.activeEntryId = returnId;
      const parent = state.history.find((item) => item.id === returnId) || state.activeEntryObj;
      if (parent && parent.id === returnId) state.activeEntryObj = parent;
      renderActiveEntry();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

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

  // Annotated panel toggle
  dom.annotatedToggle.addEventListener("click", () => {
    const expanded = dom.annotatedToggle.getAttribute("aria-expanded") === "true";
    dom.annotatedToggle.setAttribute("aria-expanded", expanded ? "false" : "true");
    dom.annotatedBody.hidden = expanded;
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

  // Action bar (single + batch passport & waiver)
  dom.waiverNoteInput.addEventListener("input", () => {
    const entry = getActiveEntry();
    if (entry) entry.waiverNote = dom.waiverNoteInput.value;
  });
  dom.batchWaiverNoteInput.addEventListener("input", () => {
    const entry = getActiveEntry();
    if (entry && entry.kind === "batch") entry.waiverNote = dom.batchWaiverNoteInput.value;
  });
  dom.passportPdfBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (entry) downloadPassport(entry, "pdf", dom.waiverNoteInput.value);
  });
  dom.quickPassportBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (entry) downloadPassport(entry, "pdf", dom.waiverNoteInput.value);
  });
  dom.batchPassportPdfBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (entry && entry.kind === "batch") downloadPassport(entry, "pdf", dom.batchWaiverNoteInput.value);
  });
  dom.batchQuickPdfBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (entry && entry.kind === "batch") downloadPassport(entry, "pdf", dom.batchWaiverNoteInput.value);
  });
  dom.batchPassportHtmlBtn.addEventListener("click", () => {
    const entry = getActiveEntry();
    if (entry && entry.kind === "batch") downloadPassport(entry, "html", dom.batchWaiverNoteInput.value);
  });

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
    if (!dom.systemPopover.hidden && !dom.systemPopover.contains(event.target) && !dom.systemInfoBtn.contains(event.target)) {
      closeSystemPopover();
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
      closeSystemPopover();
      setSidebarOpen(false);
    }
  });
}

// ─── Bootstrap ──────────────────────────────────────────────────────────────
async function init() {
  populateArt24Reference();
  setAppView("home");
  renderHistory();
  applyPersona(state.persona);
  updateCharCount();
  updateRunButtonState();
  bindEvents();
  await fetchHealth();
  renderAuthChrome();
  if (state.apiAuthMode === "rbac") {
    const ok = await fetchCurrentUser();
    renderAuthChrome();
    if (ok) {
      await Promise.all([fetchPresets(), loadBrandsAndProducts(), fetchServerHistory()]);
    } else {
      openLoginDialog();
    }
    return;
  }
  fetchPresets();
}

init();
