// papers-net dashboard frontend.

const TYPE_SHAPE = {
  compute: "ellipse",
  closed_form: "round-rectangle",
  citation_check: "triangle",
  research: "diamond",
  critique: "star",
  discussion: "hexagon",
  numerical_coincidence: "vee",
  theorem: "barrel",
  verify: "diamond",
};

const STATUS_COLOR = {
  pending:      "#6b7080",
  running:      "#d4a155",
  primary_done: "#5e8de8",
  verifying:    "#e0884f",
  verified:     "#7fb96b",
  conflict:     "#d76c80",
  failed:       "#c4565a",
};

const PROVIDER_COLOR = {
  claude_sub: "#c97a4f",
  openai:     "#1f9b78",
  gemini:     "#4f8be8",
  deepseek:   "#5278d4",
  openrouter: "#d4a155",   // amber — Qwen-3-Max + multi-model umbrella
  unknown:    "#6c7589",
};

// Phase border palette — gives a quick "which topic" visual cue.
const PHASE_COLOR = {
  "_smoke": "#6c7589",
  "faz1":   "#7fb96b",
  "faz2":   "#5e8de8",
  "faz3":   "#bb9af7",
  "faz4":   "#e0884f",
  "faz5":   "#d76c80",
  "faz6":   "#c97a4f",
  "_":      "#6c7589",
};
function phaseColor(p) { return PHASE_COLOR[p] || "#7a8aa0"; }

const PROVIDER_NAME = {
  claude_sub: "claude",
  openai:     "openai",
  gemini:     "gemini",
  deepseek:   "deepseek",
  openrouter: "qwen3-max",
};

const PROVIDER_ORDER = ["claude_sub", "openai", "gemini", "deepseek", "openrouter"];

// Brand marks via simple-icons (CC0). Inlined so currentColor cascades.
const PROVIDER_LOGO_SVG = {
  claude_sub: '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z"/></svg>',
  openai: '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 .3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 .0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0-.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 1.4997-2.6067-1.4997Z"/></svg>',
  gemini: '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M11.04 19.32Q12 21.51 12 24q0-2.49.93-4.68.96-2.19 2.58-3.81t3.81-2.55Q21.51 12 24 12q-2.49 0-4.68-.93a12.3 12.3 0 0 1-3.81-2.58 12.3 12.3 0 0 1-2.58-3.81Q12 2.49 12 0q0 2.49-.96 4.68-.93 2.19-2.55 3.81a12.3 12.3 0 0 1-3.81 2.58Q2.49 12 0 12q2.49 0 4.68.96 2.19.93 3.81 2.55t2.55 3.81"/></svg>',
  deepseek: '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M23.748 4.651c-.254-.124-.364.113-.512.233-.051.04-.094.09-.137.137-.372.397-.806.657-1.373.626-.829-.046-1.537.214-2.163.848-.133-.782-.575-1.248-1.247-1.548-.352-.155-.708-.311-.955-.65-.172-.24-.219-.509-.305-.774-.055-.16-.11-.323-.293-.35-.2-.031-.278.136-.356.276-.313.572-.434 1.202-.422 1.84.027 1.436.633 2.58 1.838 3.393.137.094.172.187.129.323-.082.28-.18.553-.266.833-.055.179-.137.218-.328.14a5.5 5.5 0 0 1-1.737-1.179c-.857-.828-1.631-1.743-2.597-2.46a12 12 0 0 0-.689-.47c-.985-.957.13-1.743.387-1.836.27-.098.094-.433-.778-.428-.872.003-1.67.295-2.687.685a3 3 0 0 1-.465.136 9.6 9.6 0 0 0-2.883-.101c-1.885.21-3.39 1.1-4.497 2.622C.082 8.776-.231 10.854.152 13.02c.403 2.284 1.568 4.175 3.36 5.653 1.857 1.533 3.997 2.284 6.438 2.14 1.482-.085 3.132-.284 4.994-1.86.47.234.962.328 1.78.398.629.058 1.235-.031 1.705-.129.735-.155.684-.836.418-.961-2.155-1.004-1.682-.595-2.112-.926 1.095-1.295 2.768-3.598 3.284-6.733.05-.346.115-.834.108-1.114-.004-.171.035-.238.23-.257a4.2 4.2 0 0 0 1.545-.475c1.397-.763 1.96-2.016 2.093-3.517.02-.23-.004-.467-.247-.588M11.58 18.168c-2.088-1.642-3.101-2.183-3.52-2.16-.39.024-.32.472-.234.763.09.288.207.487.371.74.114.167.192.416-.113.603-.673.416-1.842-.14-1.897-.168-1.361-.801-2.5-1.86-3.301-3.306-.775-1.393-1.225-2.888-1.299-4.482-.02-.385.094-.522.477-.592a4.7 4.7 0 0 1 1.53-.038c2.131.311 3.946 1.264 5.467 2.774.868.86 1.525 1.887 2.202 2.89.72 1.066 1.494 2.082 2.48 2.915.348.291.626.513.892.677-.802.09-2.14.109-3.055-.615zm1.001-6.44a.306.306 0 0 1 .415-.287.3.3 0 0 1 .113.074.3.3 0 0 1 .086.214c0 .17-.136.307-.308.307a.303.303 0 0 1-.306-.307m3.11 1.596c-.2.081-.4.151-.591.16a1.25 1.25 0 0 1-.798-.254c-.274-.23-.47-.358-.551-.758a1.7 1.7 0 0 1 .015-.588c.07-.327-.007-.537-.238-.727-.188-.156-.426-.199-.689-.199a.6.6 0 0 1-.254-.078.253.253 0 0 1-.114-.358 1 1 0 0 1 .192-.21c.356-.202.767-.136 1.146.016.352.144.618.408 1.001.782.392.451.462.576.685.915.176.264.336.536.446.848.066.194-.02.353-.25.45"/></svg>',
  // v3.9.2 (6 May): Qwen 3-Max via OpenRouter — geometric mark (Q within
  // hexagonal frame, Alibaba Tongyi Qianwen-inspired). Pure geometry, no
  // text — scales cleanly at every zoom level.
  openrouter: '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M12 2 L21 7 L21 17 L12 22 L3 17 L3 7 Z M12 6 L7 8.5 L7 13.5 L12 16 L17 13.5 L17 8.5 Z M14 13 L18 17 L16 19 L12 15 Z"/></svg>',
};

const MOON_SVG = '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M21.6 13.3a8.7 8.7 0 0 1-11-11 .8.8 0 0 0-1.1-.9A10.3 10.3 0 1 0 22.5 14.4a.8.8 0 0 0-.9-1.1z"/></svg>';

// v3.6 (4 May): drift-tolerant alias for spawn bodies that LLMs occasionally
// emit with non-canonical provider names. The backend `providers.resolve`
// now maps these too, but the UI wants to render the right logo even if
// the run hasn't been resolved yet.
const PROVIDER_ALIAS = {
  claude: "claude_sub",
  anthropic: "claude_sub",
  opus: "claude_sub",
  sonnet: "claude_sub",
  haiku: "claude_sub",
  chatgpt: "openai",
  gpt: "openai",
  google: "gemini",
};
function providerOf(t) {
  if (!t) return "unknown";
  // v3.9.2 (6 May, Alperen): openrouter is a TRANSPORT, not a family.
  // openrouter:gpt-5  → openai (GPT logo)
  // openrouter:qwen*  → openrouter (Qwen amber logo)
  // openrouter:mistral* → openrouter (fallback amber)
  // openrouter:claude*  → claude_sub
  // Model decides the visual family; only $ accounting goes to openrouter.
  const first = (t.split(",")[0] || "").trim();
  if (first.startsWith("openrouter:")) {
    const model = first.slice("openrouter:".length).toLowerCase();
    if (model.startsWith("gpt-") || model.includes("openai/")) return "openai";
    if (model.startsWith("claude") || model.includes("anthropic/")) return "claude_sub";
    if (model.startsWith("gemini") || model.includes("google/")) return "gemini";
    return "openrouter";  // qwen / mistral / llama / unknown
  }
  // Discussion type packets list multiple comma-separated targets;
  // first one wins for icon purposes. (`first` already declared above)
  const raw = first.split(":")[0] || "unknown";
  return PROVIDER_ALIAS[raw] || raw;
}
function letterOf(t) {
  const m = { claude_sub: "C", openai: "O", gemini: "✦", deepseek: "D", openrouter: "Q" };
  return m[providerOf(t)] || "?";
}
function logoOf(p) { return PROVIDER_LOGO_SVG[p] || ""; }

// Cache: data URI of provider logo with white fill — used as cytoscape node bg.
// SVGs are normalized with explicit width/height + preserveAspectRatio so the
// browser/cytoscape rasterizer has a stable intrinsic size at every zoom level
// (without these, the icon visually grows/shrinks unpredictably as you zoom).
const _LOGO_URI_CACHE = {};
function _normalizeSvg(svg) {
  // v3.6.1 (4 May): explicit pixel dims (not 100%) so cytoscape's
  // background-width controls the rendered size, not the node bounds.
  // SVG with width=100% would fill the node regardless of bg-width.
  return svg.replace(
    "<svg ",
    '<svg width="48" height="48" preserveAspectRatio="xMidYMid meet" fill="white" '
  );
}
function logoBgUri(prov) {
  if (_LOGO_URI_CACHE[prov] !== undefined) return _LOGO_URI_CACHE[prov];
  const svg = PROVIDER_LOGO_SVG[prov];
  if (!svg) { _LOGO_URI_CACHE[prov] = ""; return ""; }
  const uri = "data:image/svg+xml;utf8," + encodeURIComponent(_normalizeSvg(svg));
  _LOGO_URI_CACHE[prov] = uri;
  return uri;
}

// Task icons by status — minimalist Material-style SVGs (no emoji).
const TASK_SVG = {
  pending:      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><circle cx="6" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="18" cy="12" r="2"/></svg>',
  running:      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M12 4a8 8 0 1 1-8 8H6a6 6 0 1 0 6-6V4z"/></svg>',
  primary_done: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg>',
  verifying:    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M15.5 14h-.79l-.28-.27a6.5 6.5 0 1 0-.7.7l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9z"/></svg>',
  verified:     '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>',
  conflict:     '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M1 21h22L12 2zm11-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg>',
  failed:       '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="white"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>',
};
const _TASK_URI_CACHE = {};
function taskIconUri(status) {
  if (_TASK_URI_CACHE[status] !== undefined) return _TASK_URI_CACHE[status];
  const svg = TASK_SVG[status];
  if (!svg) { _TASK_URI_CACHE[status] = ""; return ""; }
  const uri = "data:image/svg+xml;utf8," + encodeURIComponent(_normalizeSvg(svg));
  _TASK_URI_CACHE[status] = uri;
  return uri;
}

// Compact glyph per status — used as a label suffix under the node title.
// Symbols (not emoji) so they render in text fonts.
const TASK_GLYPH = {
  pending:      "···",
  running:      "↻",
  primary_done: "✎",
  verifying:    "⊙",
  verified:     "✓",
  conflict:     "△!",
  failed:       "✗",
};
function shortTitle(s, n = 32) { return !s ? "" : s.length > n ? s.slice(0, n - 1) + "…" : s; }
function escapeHtml(s) {
  return (s == null ? "" : String(s)).replace(/[&<>"']/g, c => (
    {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]
  ));
}
// Gem timestamp: ISO with +00:00 (UTC) → local "MM-DD HH:MM". Backend was
// returning UTC and the old slice(11,19) showed UTC time without date, so
// 2026-05-03 02:04 local read as "23:04:50" with no date hint.
function fmtPinTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso.slice(0, 16);
  const pad = n => String(n).padStart(2, "0");
  return `${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function formatDuration(sec) {
  if (sec == null || sec <= 0) return "—";
  if (sec < 60) return `${sec}s`;
  if (sec < 3600) return `${Math.floor(sec/60)}m ${sec%60}s`;
  const h = Math.floor(sec/3600), m = Math.floor((sec%3600)/60);
  return `${h}h ${String(m).padStart(2,"0")}m`;
}

// state
let cy = null;
let selected = null;
let topologyFP = null;
let currentPower = "night";
const ALL_STATUSES = ["pending", "running", "primary_done", "verifying", "verified", "conflict", "failed"];
let currentFilter = { paper: "", phase: "", statuses: new Set(ALL_STATUSES) };
let currentChatScope = "global";
let chatMode = "list";  // 'list' | 'thread'
let reportsScopeFilter = "";
const POS_KEY = "papers-net:positions:v40";   // v3.6.1 bump (4 May): forces
                                               // fresh cold layout so director
                                               // recentering runs against a
                                               // post-layout centroid, not a
                                               // stale saved pile.

function loadPositions() {
  try { return JSON.parse(localStorage.getItem(POS_KEY) || "{}"); }
  catch { return {}; }
}
function savePositions() {
  if (!cy) return;
  const out = {};
  cy.nodes().forEach(n => { out[n.id()] = n.position(); });
  localStorage.setItem(POS_KEY, JSON.stringify(out));
}
function topologyFingerprint(g) {
  const ids = (g.nodes || []).map(n => n.data.id).sort().join("|");
  const eds = (g.edges || []).map(e => e.data.id).sort().join("|");
  return ids + "##" + eds;
}

// fetchers
async function fetchGraph() {
  // status no longer sent — checked statuses are filtered visually (fade)
  // so the graph topology stays stable as user toggles checkboxes
  const params = [];
  if (currentFilter.paper) params.push(`paper=${encodeURIComponent(currentFilter.paper)}`);
  if (currentFilter.phase) params.push(`phase=${encodeURIComponent(currentFilter.phase)}`);
  const url = "/api/graph" + (params.length ? "?" + params.join("&") : "");
  return (await fetch(url)).json();
}
async function fetchPapers()  { return (await fetch("/api/papers")).json(); }
async function fetchUsage()    { return (await fetch("/api/usage")).json(); }
async function fetchActivity() {
  // v3.10 (6 May): scope counters to active project so the header shows
  // per-project gem/packet counts instead of cross-project totals.
  const url = _activeProjectKey
    ? `/api/activity?project=${encodeURIComponent(_activeProjectKey)}`
    : "/api/activity";
  return (await fetch(url)).json();
}
async function fetchGems() {
  // v3.10 (6 May): project-scoped at server side so the gem list, cluster
  // banner, and tier counts all reflect the active project's papers
  // (including newly spawned sub-papers like sinh-gordon-anchor).
  const url = _activeProjectKey
    ? `/api/gems?project=${encodeURIComponent(_activeProjectKey)}`
    : "/api/gems";
  return (await fetch(url)).json();
}
async function pinGem(pid, note, tier) {
  return (await fetch(`/api/gems/${encodeURIComponent(pid)}`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({note: note || "", tier: tier || 1}),
  })).json();
}
const GEM_TIER_LABEL = {
  1: "● bronze · notable (1-39)",
  2: "◆ silver · important (40-69)",
  3: "★ gold · breakthrough (70-89)",
  4: "✦ diamond · landmark (90-100)",
};
const GEM_TIER_COLOR = {1: "#cd7f32", 2: "#c0c0c0", 3: "#ffd166", 4: "#7ed4ff"};
const GEM_TIER_GLYPH = {1: "●", 2: "◆", 3: "★", 4: "✦"};
async function unpinGem(pid) {
  return (await fetch(`/api/gems/${encodeURIComponent(pid)}`, {method: "DELETE"})).json();
}
// v3.9.2 (6 May): paper → project_id map, populated by applyGraph from
// /api/graph node data. Lets gems/reports/sections popovers filter by
// the active project without backend changes.
const _PAPER_PROJECT = {};

function _paperProject(paperKey) {
  if (!paperKey) return null;
  if (_PAPER_PROJECT[paperKey]) return _PAPER_PROJECT[paperKey];
  // Heuristic fallback: pe/a/b/c/bsc-* → bsc, mass-gap* → mass-gap-1d
  if (["pe","a","b","c","bsc","bsc-postulates","bsc-perturbations","bsc-relic"].includes(paperKey)) return "bsc";
  if (paperKey.startsWith("mass-gap")) return "mass-gap-1d";
  return null;
}

async function renderGems() {
  const list = document.getElementById("gems-list");
  let data = await fetchGems();
  if (!data.gems || data.gems.length === 0) {
    list.innerHTML = '<div class="chat-empty">no gems pinned yet</div>';
    return;
  }
  // v3.9.2: filter by active project
  if (_activeProjectKey) {
    data = {
      ...data,
      gems: data.gems.filter(g => _paperProject(g.paper) === _activeProjectKey),
      clusters: (data.clusters || []).filter(c => _paperProject(c.paper) === _activeProjectKey),
    };
    if (data.gems.length === 0) {
      list.innerHTML = `<div class="chat-empty">no gems for project '${_activeProjectKey}' yet</div>`;
      return;
    }
  }
  // Cluster banner at top — papers with ≥3 silver+ gems = "PE-vari" potential
  // section/paper-launching cluster (PE itself was opened by 3-4 silvers).
  const sections = [];
  if (data.clusters && data.clusters.length) {
    const banner = data.clusters.map(c => {
      const hotBg = c.hot ? "#7c5cff24" : "#7c5cff0a";
      const hotBorder = c.hot ? "#b89bffaa" : "#b89bff44";
      const hotColor = c.hot ? "#e1ccff" : "#a78fc7";
      const opIcon = c.openers > 0 ? `<span style="opacity:0.85">🌱${c.openers}</span>` : "";
      return `<span style="display:inline-block;padding:3px 10px;margin:0 6px 5px 0;border:1px solid ${hotBorder};border-radius:8px;background:${hotBg};color:${hotColor};font-size:11px"
            title="silver+ gems: ${c.silver_plus_count} · top score: ${c.top_score}/100 · section-openers: ${c.openers}${c.hot ? ' · HOT (top≥70 or openers≥2 or silver+≥5)' : ''}">
        ${escapeHtml(c.paper)} · <b>${c.top_score}</b><span style="opacity:0.55">/100</span> · ${c.silver_plus_count}◆+ ${opIcon}
      </span>`;
    }).join("");
    sections.push(
      `<div style="padding:6px 4px 10px;border-bottom:1px solid var(--hairline);margin-bottom:6px">
        <div style="font-size:10.5px;letter-spacing:0.6px;opacity:0.62;margin-bottom:5px">CLUSTERS — by top score (PE was opened by ~4 silvers, top ≈ 66)</div>
        ${banner}
      </div>`
    );
  }
  // Group by tier (diamond, gold, silver, bronze). Within tier, /api/gems
  // already returns sorted by score DESC then dependents DESC.
  const tiered = {4: [], 3: [], 2: [], 1: []};
  data.gems.forEach(g => { tiered[g.gem_tier || 1] = tiered[g.gem_tier || 1] || []; tiered[g.gem_tier || 1].push(g); });
  for (const t of [4, 3, 2, 1]) {
    if (!tiered[t] || !tiered[t].length) continue;
    sections.push(`<div class="sec-title" style="margin-top:8px;color:${GEM_TIER_COLOR[t]}">${GEM_TIER_LABEL[t]} (${tiered[t].length})</div>`);
    sections.push(tiered[t].map(g => {
      const sc = (typeof g.score === "number") ? g.score : null;
      const dp = (typeof g.dependents === "number") ? g.dependents : null;
      const opener = !!g.section_opener;
      const scorePill = sc != null
        ? `<span class="gem-score" title="auto-gem heuristic: baseline 30 + type weight + critic-spawn +15 + min(deps×6, 24)" style="color:${GEM_TIER_COLOR[t]};border:1px solid ${GEM_TIER_COLOR[t]}55;border-radius:6px;padding:1px 6px;font-size:10.5px;font-variant-numeric:tabular-nums;margin-left:6px;opacity:0.92">${sc}/100${dp != null ? ` · ${dp}↓` : ""}</span>`
        : "";
      const openerBadge = opener
        ? `<span title="section opener — 4+ downstream packets explicitly depend on this gem (PE-style breakthrough signal)" style="margin-left:5px;font-size:11px;color:#7ed492">🌱</span>`
        : "";
      return `
      <div class="report-row" data-pid="${escapeHtml(g.id)}" style="cursor:pointer">
        <div class="report-meta">
          <span class="report-scope">${escapeHtml(g.paper)} · ${escapeHtml(g.type)}</span>
          <span class="report-date">${escapeHtml(fmtPinTime(g.gem_pinned_at))}${scorePill}${openerBadge}</span>
        </div>
        <div class="report-snippet"><span style="color:${GEM_TIER_COLOR[t]}">${GEM_TIER_GLYPH[t]}</span> ${escapeHtml(g.title)}${g.gem_note ? ' — <i style="opacity:0.7">'+escapeHtml(g.gem_note)+'</i>' : ''}</div>
      </div>`;
    }).join(""));
  }
  list.innerHTML = sections.join("");
  list.querySelectorAll(".report-row").forEach(row => {
    row.addEventListener("click", () => {
      const pid = row.getAttribute("data-pid");
      closeAllPopovers();
      openGemSummary(pid);
    });
  });
}

async function openGemSummary(pid) {
  // Fetches (and lazy-generates) the gem summary article, displays in
  // the existing report-panel slide-out (right side of screen).
  const wrap = document.getElementById("report-panel");
  const body = document.getElementById("report-panel-body");
  if (!wrap || !body) {
    // fallback: just select the node
    const n = cy && cy.getElementById(pid);
    if (n && n.length) selectNode(n);
    return;
  }
  body.innerHTML = `<div class="hint" style="padding:18px">opus is writing the gem summary…<br><span style="opacity:0.6">~30-60 sec on first call, instant after that</span></div>`;
  wrap.removeAttribute("hidden");
  requestAnimationFrame(() => wrap.classList.add("open"));
  try {
    const r = await fetch(`/api/gems/${encodeURIComponent(pid)}/summary`);
    if (!r.ok) {
      body.innerHTML = `<div class="hint" style="color:#ff6c6c;padding:18px">summary failed (${r.status})</div>`;
      return;
    }
    const data = await r.json();
    const tier = data.tier || 1;
    const tg = GEM_TIER_GLYPH[tier] || "●";
    const tc = GEM_TIER_COLOR[tier] || "#cd7f32";
    const tname = ["", "bronze", "silver", "gold", "diamond"][tier] || "bronze";
    const scoreLine = (typeof data.score === "number")
      ? `<span style="color:${tc};margin-left:10px;font-variant-numeric:tabular-nums" title="auto-gem score: baseline 30 + type weight + critic-spawn +15 + min(deps×6, 24). 90+ ✦ · 70+ ★ · 40+ ◆ · 1+ ●">${data.score}/100${data.dependents != null ? ` · ${data.dependents}↓` : ""}</span>`
      : "";
    body.innerHTML = `
      <div style="padding:14px 18px 4px">
        <div style="opacity:0.6;font-size:11px;letter-spacing:0.6px">GEM · <span style="color:${tc}">${tg} ${tname}</span>${scoreLine}</div>
        <h2 style="margin:6px 0 12px;font-size:14px">${escapeHtml(data.title)}</h2>
        <div style="display:flex;gap:8px;margin-bottom:10px">
          <button class="ghost-btn" id="gem-open-packet" data-pid="${escapeHtml(pid)}" type="button">open packet</button>
          <button class="ghost-btn" id="gem-regen" data-pid="${escapeHtml(pid)}" type="button">regenerate</button>
        </div>
      </div>
      <div class="finding-html" style="padding:0 18px 18px">${data.summary_html}</div>`;
    document.getElementById("gem-open-packet").addEventListener("click", () => {
      const n = cy && cy.getElementById(pid);
      if (n && n.length) selectNode(n);
    });
    document.getElementById("gem-regen").addEventListener("click", async () => {
      body.innerHTML = `<div class="hint" style="padding:18px">regenerating…</div>`;
      const r2 = await fetch(`/api/gems/${encodeURIComponent(pid)}/summary?regenerate=true`);
      if (r2.ok) openGemSummary(pid);   // re-render
    });
    if (typeof renderMathInElement === "function") {
      renderMathInElement(body, {delimiters: [
        {left:"$$",right:"$$",display:true}, {left:"$",right:"$",display:false},
        {left:"\\[",right:"\\]",display:true}, {left:"\\(",right:"\\)",display:false},
      ], throwOnError: false});
    }
  } catch (e) {
    body.innerHTML = `<div class="hint" style="color:#ff6c6c;padding:18px">${escapeHtml(e.message || "failed")}</div>`;
  }
}

function fmtCost(x) { return "$" + x.toFixed(2); }
function shortPriority(s, n = 60) {
  if (!s) return "—";
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}
function renderActivityBar(a) {
  const $ = id => document.getElementById(id);
  const r = a.last_30min || {};
  $("ab-runs").textContent = `${r.runs || 0} runs`;
  // v3.6.1: cost shows 24h total (was 30min). Alperen wants the $ but
  // over the daily window, not the rolling 30-min slice.
  const day_cost = (a.last_24h && a.last_24h.cost_usd) || 0;
  $("ab-cost").textContent = fmtCost(day_cost);
  $("ab-cost").title = `API-equivalent cost in last 24h: ${fmtCost(day_cost)}. `
                     + `You're on subscriptions (Claude/OpenAI/Gemini = $0 `
                     + `marginal). Only DeepSeek actually charges.`;
  const now = a.now || {};
  const running = now.running || 0;
  const dot = running > 0 ? '<span class="dot-running"></span>' : '';
  $("ab-now").innerHTML = `${dot}${running} running · ${now.pending || 0} pending`;
  const prio = (a.master && a.master.priority) || "";
  if (prio) document.getElementById("activity-bar").title = "master priority: " + prio;
  // Usage chip — only visible when one provider is in warn/throttle/halt
  // gems chip — color by highest-tier currently pinned
  // v3.9.2 (6 May, Alperen "5 yan yana"): gems chip ALWAYS visible.
  const gemsCount = (a.now && a.now.gems) || 0;
  const topTier = (a.now && a.now.gems_top_tier) || 1;
  const gemsChip = $("ab-gems");
  gemsChip.hidden = false;
  const glyph = GEM_TIER_GLYPH[topTier] || "●";
  gemsChip.textContent = `${glyph} ${gemsCount} gem${gemsCount === 1 ? '' : 's'}`;
  gemsChip.style.color = GEM_TIER_COLOR[topTier] || "rgba(255,209,102,0.7)";

  const u = a.usage || {};
  const choked = Object.entries(u).filter(([_, v]) => v.state !== "ok");
  const chip = $("ab-usage");
  // v3.9.2: usage chip ALWAYS visible — shows worst provider state, or "ok"
  chip.hidden = false;
  if (choked.length) {
    const worst = choked.reduce((acc, x) => {
      const rank = {warn:1, throttle:2, halt:3};
      return (rank[x[1].state] || 0) > (rank[acc[1].state] || 0) ? x : acc;
    });
    const [prov, info] = worst;
    chip.textContent = `⚠ ${prov} ${(info.utilization*100).toFixed(0)}%`;
    chip.title = Object.entries(u)
      .map(([p,v]) => {
        const r = v.next_drop_seconds;
        let resetTxt = "";
        if (r != null && v.window_hours) {
          const h = Math.floor(r/3600), m = Math.floor((r%3600)/60);
          resetTxt = `, oldest run drops in ${h}h${m}m (window=${v.window_hours}h)`;
        }
        return `${p}: ${(v.utilization*100).toFixed(0)}% [${v.state}]${resetTxt}`;
      }).join("\n");
    chip.style.color = info.state === "halt"     ? "rgba(255,108,108,0.95)" :
                       info.state === "throttle" ? "rgba(245,175,120,0.95)" :
                                                   "rgba(240,200,100,0.85)";
  } else {
    // All providers ok — show neutral "all ok" indicator
    chip.textContent = "✓ ok";
    chip.title = Object.entries(u)
      .map(([p,v]) => `${p}: ${(v.utilization*100).toFixed(0)}%`)
      .join("\n");
    chip.style.color = "rgba(140,230,180,0.85)";
  }
}
async function fetchHealth()  { return (await fetch("/api/health")).json(); }
async function fetchReports() { return (await fetch("/api/reports")).json(); }
async function fetchReport(id) { return (await fetch(`/api/reports/${id}`)).json(); }
async function fetchChat(scope) { return (await fetch(`/api/chat/${encodeURIComponent(scope)}`)).json(); }
async function postPower(profile) {
  return (await fetch("/api/power", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({profile}),
  })).json();
}
async function postDispatchNow() { return (await fetch("/api/dispatch/now", {method: "POST"})).json(); }
async function postHalt()        { return (await fetch("/api/control/halt", {method: "POST"})).json(); }
async function postGenerateReport() { return (await fetch("/api/reports/generate", {method: "POST"})).json(); }
async function postChat(scope, content) {
  return (await fetch(`/api/chat/${encodeURIComponent(scope)}`, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({content}),
  })).json();
}

// sections — chip filters
async function renderSections() {
  let data = await fetchPapers();
  // v3.9.2: filter by active project
  if (_activeProjectKey) {
    const filtered = {};
    Object.entries(data).forEach(([paper, info]) => {
      if (_paperProject(paper) === _activeProjectKey) filtered[paper] = info;
    });
    data = filtered;
  }
  const wrap = document.getElementById("section-chips");
  const allActive = !currentFilter.paper && !currentFilter.phase;
  let html = `<button class="chip ${allActive ? 'active' : ''}" data-paper="" data-phase="" type="button">all<span class="chip-count">${
    Object.values(data).reduce((s, p) => s + p.total, 0)
  }</span></button>`;
  Object.entries(data).forEach(([paper, info]) => {
    // single chip per paper (no phase split — phases dropped from visual)
    const isActive = currentFilter.paper === paper && !currentFilter.phase;
    html += `<button class="chip ${isActive ? 'active' : ''}" data-paper="${escapeHtml(paper)}" data-phase="" type="button">${escapeHtml(paper)}<span class="chip-count">${info.total}</span></button>`;
  });
  wrap.innerHTML = html;

  document.querySelectorAll("#status-chips .chip").forEach(c => {
    c.classList.toggle("active", (c.dataset.status || "") === currentFilter.status);
  });

  const parts = [];
  if (currentFilter.status) parts.push(`status: ${currentFilter.status}`);
  if (currentFilter.paper)  parts.push(`section: ${currentFilter.paper}.${currentFilter.phase || "_"}`);
  document.getElementById("filter-summary").textContent =
    parts.length ? parts.join("  ·  ") : "showing all packets";
}

// usage rings
function ringSvg(pct, color) {
  const fill = Math.min(100, Math.max(0, pct));
  return `
    <svg class="ring" viewBox="0 0 36 36">
      <circle class="track" cx="18" cy="18" r="15.5"/>
      <circle class="fill" cx="18" cy="18" r="15.5"
              stroke="${color}"
              stroke-dasharray="${fill.toFixed(2)} ${(100 - fill).toFixed(2)}"
              pathLength="100"/>
    </svg>
  `;
}
function ringCard(provKey, prov) {
  const color = PROVIDER_COLOR[provKey];
  const logo = logoOf(provKey);
  if (provKey === "deepseek") {
    const bal = prov.balance_usd != null ? `$${prov.balance_usd.toFixed(2)}` : "—";
    const days = prov.days_left != null ? `~${prov.days_left}d` : "no spend yet";
    const spent = prov.spend_24h ? `$${prov.spend_24h.toFixed(4)} 24h` : "$0 24h";
    return `
      <div class="ring-card balance">
        <div class="balance-row">
          <span class="balance-logo" style="background:${color}">${logo}</span>
          <span class="balance-amount">${bal}</span>
        </div>
        <div class="ring-label">${prov.label || "balance"}</div>
        <div class="ring-reset">${spent} · ${days}</div>
      </div>
    `;
  }
  // v3.9.2: openrouter balance card (deepseek style — pay-per-use).
  // v3.9.2-b (Alperen "direkt kalan bakiyeyi göster"): no /$8 suffix.
  if (provKey === "openrouter") {
    const bal = prov.balance_usd != null ? `$${prov.balance_usd.toFixed(2)}` : "—";
    const spent = prov.spend_24h ? `$${prov.spend_24h.toFixed(4)} 24h` : "$0 24h";
    const calls = prov.calls_24h != null ? `${prov.calls_24h} calls` : "";
    return `
      <div class="ring-card balance">
        <div class="balance-row">
          <span class="balance-logo" style="background:${color}">${logo}</span>
          <span class="balance-amount">${bal}</span>
        </div>
        <div class="ring-label">qwen3-max · openrouter</div>
        <div class="ring-reset">${spent} · ${calls}</div>
      </div>
    `;
  }
  const used = prov.used || 0;
  const limit = prov.limit || 0;
  const pct = limit > 0 ? (used / limit * 100) : 0;
  const cls = pct >= 90 ? "crit" : pct >= 75 ? "warn" : "";
  const reset = prov.reset_in_seconds || 0;
  const resetText = reset > 0 ? `↻ ${formatDuration(reset)}` : "no usage in window";
  // Token-counted providers display in K/M form, plus call count subtitle.
  const isTokens = prov.unit === "tokens";
  const fmt = (n) =>
    n >= 1_000_000 ? (n / 1_000_000).toFixed(2) + "M"
    : n >= 1_000   ? Math.round(n / 1_000)      + "K"
    :                String(n);
  const numHtml = isTokens
    ? `${fmt(used)}<small>/ ${fmt(limit)} tk</small>`
    : `${used}<small>/ ${limit}</small>`;
  const subLabel = isTokens && prov.calls != null
    ? `${prov.label || ""} · ${prov.calls} calls`
    : (prov.label || "");
  return `
    <div class="ring-card ${cls}" style="color:${color}">
      <div class="ring-wrap">
        ${ringSvg(pct, color)}
        <div class="ring-logo" style="color:${color}">${logo}</div>
      </div>
      <div class="ring-num">${numHtml}</div>
      <div class="ring-label">${subLabel}</div>
      <div class="ring-reset">${resetText}</div>
    </div>
  `;
}
function renderRings(usage) {
  document.getElementById("ring-grid").innerHTML = PROVIDER_ORDER
    .filter(k => usage.providers[k])
    .map(k => ringCard(k, usage.providers[k])).join("");
}

// sparkline
function sparkSvg(buckets, color) {
  const max = Math.max(1, ...buckets);
  const barW = 4, gap = 1, h = 22;
  return `<svg class="bars" viewBox="0 0 ${(barW + gap) * buckets.length - gap} ${h}" preserveAspectRatio="none">${
    buckets.map((v, i) => {
      const bh = Math.max(1, (v / max) * (h - 1));
      const y = h - bh;
      return `<rect x="${i * (barW + gap)}" y="${y}" width="${barW}" height="${bh}" fill="${color}" rx="0.5"/>`;
    }).join("")
  }</svg>`;
}
function renderSparklines(usage) {
  document.getElementById("sparkline-row").innerHTML = PROVIDER_ORDER
    .filter(k => usage.providers[k])
    .map(k => {
      const prov = usage.providers[k];
      const buckets = prov.sparkline || [];
      const total = buckets.reduce((a,b) => a+b, 0);
      return `
        <div class="sparkline">
          <div class="head">
            <span class="badge" style="background:${PROVIDER_COLOR[k]}">${logoOf(k)}</span>
            <span>${PROVIDER_NAME[k] || k}</span>
            <span class="count">${total}</span>
          </div>
          ${sparkSvg(buckets, PROVIDER_COLOR[k])}
        </div>
      `;
    }).join("");
}

// power — green for shared, moon SVG for night, red for paused
function applyPowerToTopbar(profile) {
  currentPower = profile;
  const dot = document.getElementById("power-dot");
  dot.className = "power-dot " + profile;
  dot.innerHTML = profile === "night" ? MOON_SVG : "";
  document.body.classList.toggle("mode-night", profile === "night");
  document.body.classList.toggle("mode-shared", profile === "shared");
}
function renderPowerTiles(profile) {
  document.querySelectorAll("#profile-tiles .tile").forEach(t => {
    t.classList.toggle("active", t.dataset.value === profile);
  });
}
async function setPower(profile) {
  const r = await postPower(profile);
  applyPowerToTopbar(r.profile);
  renderPowerTiles(r.profile);
}

// health
async function renderHealth() {
  const h = await fetchHealth();
  const parts = [];
  if (h.running)   parts.push(`${h.running} running`);
  if (h.verifying) parts.push(`${h.verifying} verifying`);
  if (h.zombie)    parts.push(`${h.zombie} zombie >5m`);
  if (!parts.length) parts.push("idle");
  parts.push(`service ${h.service_state}`);
  document.getElementById("health-line").textContent = parts.join("  ·  ");
}

// reports list — filtered by scope prefix; each row has a mail icon
async function renderReportsList() {
  const list = await fetchReports();
  let filtered = reportsScopeFilter
    ? list.filter(r => r.scope.startsWith(reportsScopeFilter))
    : list;
  // v3.9.2: filter by active project (scope is "<paper>:..." or "<paper>")
  if (_activeProjectKey) {
    filtered = filtered.filter(r => {
      const paperKey = (r.scope || "").split(":")[0].split("/")[0].trim();
      return _paperProject(paperKey) === _activeProjectKey;
    });
  }
  const wrap = document.getElementById("reports-list");
  if (!filtered.length) {
    const tail = reportsScopeFilter ? ` for "${reportsScopeFilter}"` : "";
    wrap.innerHTML = `<div class="empty">no reports${tail} — click "generate" below</div>`;
    return;
  }
  wrap.innerHTML = filtered.map(r => `
    <div class="report-item" data-id="${r.id}">
      <div class="report-head">
        <span class="report-date">${r.generated_at.replace("T", " ").slice(0, 16)}</span>
        <span class="report-scope">${escapeHtml(r.scope)}</span>
        <button class="report-mail" data-id="${r.id}" data-scope="${escapeHtml(r.scope)}" type="button" title="send by email">✉</button>
      </div>
    </div>
  `).join("");
}

// report panel — paper-style scrollable, with KaTeX math rendering
const reportPanel    = () => document.getElementById("report-panel");
const reportPanelBody = () => document.getElementById("report-panel-body");
function renderMathIn(el) {
  if (typeof window.renderMathInElement === "function") {
    try {
      window.renderMathInElement(el, {
        delimiters: [
          { left: "$$",  right: "$$",  display: true  },
          { left: "\\[", right: "\\]", display: true  },
          { left: "$",   right: "$",   display: false },
          { left: "\\(", right: "\\)", display: false },
        ],
        throwOnError: false,
        ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code"],
      });
    } catch (e) { /* katex render error - leave raw */ }
  }
}
function openReportPanel(html, title, _rawText) {
  reportPanelBody().innerHTML = html;
  renderMathIn(reportPanelBody());
  reportPanelBody().scrollTop = 0;
  reportPanel().classList.add("open");
  reportPanel().setAttribute("aria-hidden", "false");
  document.body.classList.add("right-panel-open");
}

// User's preferred recipient (bilkent address). To send to a different
// address, edit this constant.
const REPORT_EMAIL_TO = "<corresponding-author-email>";

async function emailReport(scope, content, rid) {
  // Try server-side SMTP send first; fall back to gmail compose only if
  // SMTP is not configured.
  if (rid) {
    try {
      const r = await fetch(`/api/reports/${rid}/send-email`, {method: "POST"});
      if (r.ok) {
        const d = await r.json();
        alert(`✓ sent to ${d.to}`);
        return;
      }
      const err = await r.json().catch(() => ({}));
      if (r.status !== 503) {
        alert(`send failed: ${err.detail || r.statusText}`);
        return;
      }
      // 503 = SMTP not configured → fall through to mailto
      console.warn("SMTP not configured, falling back to gmail compose");
    } catch (e) {
      // network error → fall through
    }
  }
  // Fallback: Gmail compose URL with truncated body to dodge 400-too-long
  const subject = encodeURIComponent(`papers-net report — ${scope}`);
  const body = encodeURIComponent((content || "").slice(0, 2500));
  const to = encodeURIComponent(REPORT_EMAIL_TO);
  const url = `https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${subject}&body=${body}`;
  window.open(url, "_blank");
}
function closeReportPanel() {
  reportPanel().classList.remove("open");
  reportPanel().setAttribute("aria-hidden", "true");
  // only clear right-panel-open if packet panel also closed
  if (!document.getElementById("panel").classList.contains("open")) {
    document.body.classList.remove("right-panel-open");
  }
}
async function showReport(rid) {
  const r = await fetchReport(rid);
  openReportPanel(r.html, r.scope, r.content);
  closeAllPopovers();
}

// popovers
const hideTimers = {};
function setPopover(id, open) {
  const el = document.getElementById(id);
  const trig = document.getElementById(id.replace("-popover", "-btn"));
  if (open) {
    if (hideTimers[id]) { clearTimeout(hideTimers[id]); delete hideTimers[id]; }
    el.removeAttribute("hidden");
    requestAnimationFrame(() => el.classList.add("open"));
    if (trig) trig.setAttribute("aria-expanded", "true");
  } else {
    if (!el.classList.contains("open") && el.hasAttribute("hidden")) return;
    el.classList.remove("open");
    if (trig) trig.setAttribute("aria-expanded", "false");
    if (hideTimers[id]) clearTimeout(hideTimers[id]);
    hideTimers[id] = setTimeout(() => {
      el.setAttribute("hidden", "");
      delete hideTimers[id];
    }, 220);
  }
}
function closeAllPopovers() {
  setPopover("projects-popover", false);
  setPopover("sections-popover", false);
  setPopover("usage-popover", false);
  setPopover("modes-popover", false);
  setPopover("reports-popover", false);
  setPopover("legend-popover", false);
  setPopover("gems-popover", false);
}

// chat — floating popover, list ↔ thread mode (Messenger-style)
function renderChatMsg(m) {
  const safe = escapeHtml(m.content).replace(/\n/g, "<br>");
  return `<div class="chat-msg ${m.role}">${safe}</div>`;
}

// chat rail — Messenger-style bubble stack of recent conversations
async function renderChatRail() {
  try {
    const list = await fetch("/api/conversations").then(r => r.json());
    const recent = list.slice(0, 4);
    const rail = document.getElementById("chat-rail");
    rail.innerHTML = recent.map(c => {
      if (c.scope === "global") {
        return `<button class="chat-bubble global" data-scope="global" type="button" title="project director · ${c.n_msgs} msgs"><span class="bubble-tag">PD</span></button>`;
      }
      if (c.scope.startsWith("packet:")) {
        const pid = c.scope.slice("packet:".length);
        const last = pid.split("-").slice(-1)[0];
        const tag = (last || pid).slice(0, 3).toLowerCase();
        return `<button class="chat-bubble packet" data-scope="${escapeHtml(c.scope)}" type="button" title="${escapeHtml(pid)} · ${c.n_msgs} msgs"><span class="bubble-tag">${escapeHtml(tag)}</span></button>`;
      }
      return "";
    }).join("");
  } catch {}
}

async function loadConversationsList() {
  const wrap = document.getElementById("chat-list");
  let html = `<button class="chat-list-item new" data-action="new" type="button">+ new conversation (project director)</button>`;
  try {
    const list = await fetch("/api/conversations").then(r => r.json());
    if (!list.length) {
      html += `<div class="chat-list-empty">no past conversations · start a new one above</div>`;
    } else {
      list.forEach(c => {
        const date = c.updated_at.replace("T", " ").slice(0, 16);
        const label = c.scope === "global" ? "project director" : c.scope;
        html += `
          <button class="chat-list-item" data-scope="${escapeHtml(c.scope)}" type="button">
            <div class="cli-scope">${escapeHtml(label)}</div>
            <div class="cli-meta">${c.n_msgs} msgs · ${date}</div>
          </button>
        `;
      });
    }
    wrap.innerHTML = html;
  } catch (e) {
    wrap.innerHTML = html + `<div class="chat-list-empty">error loading list</div>`;
  }
}

function showChatList() {
  chatMode = "list";
  document.getElementById("chat-list").hidden = false;
  document.getElementById("chat-thread").hidden = true;
  document.getElementById("chat-back").hidden = true;
  document.getElementById("chat-scope-label").textContent = "conversations";
  loadConversationsList();
}

async function showChatThread(scope) {
  chatMode = "thread";
  currentChatScope = scope;
  document.getElementById("chat-list").hidden = true;
  document.getElementById("chat-thread").hidden = false;
  document.getElementById("chat-back").hidden = false;
  document.getElementById("chat-scope-label").textContent =
    scope === "global" ? "project director" : scope;
  await loadChatHistory(scope);
}

async function loadChatHistory(scope) {
  const data = await fetchChat(scope);
  const wrap = document.getElementById("chat-history");
  if (!data.messages || !data.messages.length) {
    const hint = scope === "global"
      ? "ask anything about the project"
      : `ask anything about <code>${escapeHtml(scope)}</code>`;
    wrap.innerHTML = `<div class="chat-empty">${hint}</div>`;
    return;
  }
  wrap.innerHTML = data.messages.map(renderChatMsg).join("");
  scrollChatToBottom(true);
}

// Instagram-style scroll: jump to bottom, then re-pin after KaTeX/markdown
// finishes rendering its async pieces (math blocks shift content height).
function scrollChatToBottom(instant) {
  const wrap = document.getElementById("chat-history");
  if (!wrap) return;
  const doScroll = (smooth) => {
    wrap.scrollTo({
      top: wrap.scrollHeight,
      behavior: smooth ? "smooth" : "auto",
    });
  };
  doScroll(false);
  // re-pin after layout settles (markdown img / katex math / fenced code)
  requestAnimationFrame(() => doScroll(!instant));
  setTimeout(() => doScroll(!instant), 80);
  setTimeout(() => doScroll(!instant), 240);
  setTimeout(() => doScroll(!instant), 600);
}

function openChat(scope) {
  const wrap = document.getElementById("chat-popover");
  if (hideTimers["chat-popover"]) { clearTimeout(hideTimers["chat-popover"]); delete hideTimers["chat-popover"]; }
  wrap.removeAttribute("hidden");
  requestAnimationFrame(() => wrap.classList.add("open"));
  if (scope) {
    showChatThread(scope);
  } else {
    showChatList();
  }
  document.getElementById("chat-badge").setAttribute("hidden", "");
}
function closeChat() {
  const wrap = document.getElementById("chat-popover");
  wrap.classList.remove("open");
  hideTimers["chat-popover"] = setTimeout(() => wrap.setAttribute("hidden", ""), 220);
}

async function sendChatMessage() {
  const input = document.getElementById("chat-input");
  const content = input.value.trim();
  if (!content) return;
  input.value = "";
  input.style.height = "auto";

  const wrap = document.getElementById("chat-history");
  if (wrap.querySelector(".chat-empty")) wrap.innerHTML = "";
  wrap.insertAdjacentHTML("beforeend", renderChatMsg({role: "user", content}));
  wrap.insertAdjacentHTML("beforeend",
    '<div class="chat-msg assistant thinking" id="chat-thinking">thinking…</div>');
  scrollChatToBottom(true);

  const sendBtn = document.getElementById("chat-send");
  sendBtn.disabled = true;
  try {
    const r = await postChat(currentChatScope, content);
    document.getElementById("chat-thinking").remove();
    wrap.insertAdjacentHTML("beforeend",
      renderChatMsg({role: "assistant", content: r.assistant}));
    scrollChatToBottom(false);   // smooth slide to the new reply, then re-pin
    renderChatRail();  // refresh rail (new conversation may have been created)
  } catch (e) {
    document.getElementById("chat-thinking").remove();
    wrap.insertAdjacentHTML("beforeend",
      `<div class="chat-msg assistant" style="color: var(--st-failed)">error: ${escapeHtml(e.message || "failed")}</div>`);
  } finally {
    sendBtn.disabled = false;
    input.focus();
  }
}

// cytoscape graph
function styleSheet() {
  return [
    { selector: "node", style: {
        "background-color": ele => STATUS_COLOR[ele.data("status")] || "#444",
        "background-opacity": 0.92,
        "background-image": ele => ele.data("logoUri") || "none",
        // v3.6.1 (4 May): contain + fixed pixels. fit:none misbehaves
        // because our SVGs use width=100%/height=100% relative to
        // background-width — undefined intrinsic size. contain inside
        // a 28×28 box gives stable rendering. Zoom handler shrinks/grows
        // this box inversely with cy.zoom() so screen pixels stay constant.
        "background-image-opacity": 1.0,
        "background-fit": "contain",
        "background-image-smoothing": "yes",
        "background-clip": "node",
        "background-width": "28px",
        "background-height": "28px",
        "background-position-x": "50%",
        "background-position-y": "50%",
        "shape": ele => TYPE_SHAPE[ele.data("type")] || "ellipse",
        "label": ele => {
          const t = TASK_GLYPH[ele.data("status")] || "";
          const title = shortTitle(ele.data("label"), 28);
          const ph = ele.data("phase") || "";
          const phLabel = (ph && ph !== "_") ? ph : "";
          // line 1: title    line 2: phase · status-glyph
          const second = [phLabel, t].filter(Boolean).join("  ·  ");
          return second ? `${title}\n${second}` : title;
        },
        "color": "rgba(255,255,255,0.92)",
        "font-family": '-apple-system, "SF Pro Text", system-ui, sans-serif',
        "font-size": "10px", "font-weight": 500,
        "text-valign": "bottom", "text-halign": "center", "text-margin-y": 6,
        "border-width": 3,
        // Border = phase / topic colour (was provider — provider is now
        // only inside the node as the logo, so border can carry topic info)
        "border-color": ele => phaseColor(ele.data("phase") || "_"),
        "border-opacity": 0.95,
        // size from data(size) — set by applyCentralitySizing per node degree
        "width": ele => ele.data("size") || 42,
        "height": ele => ele.data("size") || 42,
        "text-wrap": "wrap", "text-max-width": 170,
        "overlay-opacity": 0,
      } },
    { selector: "node[kind = 'paper']", style: {
        "background-opacity": 0.04,
        "background-color": "rgba(120, 140, 180, 1)",
        "border-color": "rgba(110, 130, 165, 0.42)",
        "border-width": 1, "shape": "round-rectangle",
        "label": "data(label)",
        "color": "rgba(175, 190, 220, 0.72)",
        "font-size": "13px", "font-weight": 600, "letter-spacing": 0.6,
        "text-valign": "top", "text-halign": "center", "text-margin-y": -8, "padding": 32,
        "background-image": "none",
      } },
    // BSC = umbrella theorem; carries PE/A/B/C as nested sub-compounds.
    { selector: "node[id = 'paper::bsc']", style: {
        "background-opacity": 0.025,
        "background-color": "rgba(150, 170, 215, 1)",
        "border-color": "rgba(170, 195, 235, 0.7)",
        "border-width": 2.5,
        "color": "rgba(210, 225, 245, 0.92)",
        "font-size": "18px", "font-weight": 700, "letter-spacing": 1.2,
        "padding": 56,
      } },
    // v3.9.1 (6 May): PROJECT compounds — outermost grouping. Each project
    // is visually separated with thick distinctive border + heavier padding
    // so two projects don't blend into "hafif beyazlık" (Alperen 6 May).
    { selector: "node[kind = 'project']", style: {
        "background-opacity": 0.10,
        "background-color": "rgba(140, 165, 220, 1)",
        "border-color": "rgba(180, 205, 245, 0.85)",
        "border-width": 4.5,
        "border-style": "solid",
        "shape": "round-rectangle",
        "label": "data(label)",
        "color": "rgba(220, 230, 250, 0.95)",
        "font-size": "22px", "font-weight": 800, "letter-spacing": 1.8,
        "text-transform": "uppercase",
        "text-valign": "top", "text-halign": "center", "text-margin-y": -16,
        "padding": 80,
        "background-image": "none",
        "corner-radius": 16,
      } },
    // BSC project — soft blue (legacy umbrella)
    { selector: "node[id = 'project::bsc']", style: {
        "background-color": "rgba(120, 150, 215, 1)",
        "border-color": "rgba(165, 195, 245, 0.85)",
      } },
    // Paused project — desaturate + dashed border so the visual contrast is clear
    { selector: "node[kind = 'project'][status = 'paused']", style: {
        "background-opacity": 0.05,
        "border-style": "dashed",
        "border-color": "rgba(180, 180, 180, 0.5)",
        "color": "rgba(220, 220, 220, 0.55)",
      } },
    // Mass-gap-1d (and other non-bsc) projects — warm amber palette, distinct from bsc blue
    { selector: "node[id = 'project::mass-gap-1d']", style: {
        "background-color": "rgba(220, 170, 110, 1)",
        "border-color": "rgba(245, 200, 130, 0.95)",
      } },
    { selector: "node[kind = 'phase']", style: {
        "background-opacity": 0.02,
        "background-color": "rgba(140, 160, 130, 1)",
        "border-color": "rgba(140, 160, 130, 0.22)",
        "border-width": 1, "border-style": "dashed",
        "shape": "round-rectangle", "label": "data(label)",
        "color": "rgba(170, 195, 160, 0.55)",
        "font-size": "10px", "font-weight": 500,
        "text-valign": "top", "text-halign": "left",
        "text-margin-y": -3, "text-margin-x": 6, "padding": 10,
        "background-image": "none",
      } },
    // MASTER — central brain. Big circle, claude logo, lavender border.
    { selector: "node[kind = 'master']", style: {
        "shape": "ellipse",
        "background-color": "rgba(180, 160, 220, 0.95)",
        "background-opacity": 1,
        "background-image": "data(logoUri)",
        "background-fit": "contain",
        "background-image-smoothing": "yes",
        "background-clip": "node",
        "background-width": "20px", "background-height": "20px",
        "background-position-x": "50%", "background-position-y": "50%",
        "background-image-opacity": 0.98,
        "border-color": "rgba(220, 200, 240, 0.98)",
        "border-width": 3,
        "width": 96, "height": 96,
        "label": "data(label)",
        "color": "rgba(220, 200, 240, 0.95)",
        "font-size": "11px", "font-weight": 700, "letter-spacing": 1.2,
        "text-valign": "bottom", "text-halign": "center", "text-margin-y": 8,
      } },
    // DIRECTOR — paper anchor brain. Same logo as master, smaller. Status colour.
    { selector: "node[kind = 'director']", style: {
        "shape": "ellipse",
        "background-color": "rgba(120, 180, 220, 0.95)",
        "background-opacity": 1,
        "background-image": "data(logoUri)",
        "background-fit": "contain",
        "background-image-smoothing": "yes",
        "background-clip": "node",
        "background-width": "20px", "background-height": "20px",
        "background-position-x": "50%", "background-position-y": "50%",
        "background-image-opacity": 0.98,
        "border-color": "rgba(160, 200, 240, 0.95)",
        "border-width": 3,
        "width": 72, "height": 72,
        "label": "data(label)",
        "color": "rgba(200, 220, 245, 0.92)",
        "font-size": "13px", "font-weight": 700, "letter-spacing": 0.8,
        "text-valign": "bottom", "text-halign": "center", "text-margin-y": 6,
      } },
    { selector: "node[kind = 'director'][status = 'sleep']", style: {
        "background-color": "rgba(110, 130, 150, 0.55)",
        "border-color": "rgba(140, 160, 180, 0.5)",
        "background-image-opacity": 0.4,
        "color": "rgba(150, 170, 190, 0.55)",
      } },
    // CRITIC — small satellite of its director. Same claude logo.
    { selector: "node[kind = 'critic']", style: {
        "shape": "ellipse",
        "background-color": "rgba(160, 140, 200, 0.85)",
        "background-opacity": 1,
        "background-image": "data(logoUri)",
        "background-fit": "contain",
        "background-image-smoothing": "yes",
        "background-clip": "node",
        "background-width": "20px", "background-height": "20px",
        "background-position-x": "50%", "background-position-y": "50%",
        "border-color": "rgba(190, 165, 220, 0.85)",
        "border-width": 2,
        "width": 38, "height": 38,
        "label": "",
      } },
    { selector: "node[kind = 'critic'][status = 'sleep']", style: {
        "background-color": "rgba(110, 100, 130, 0.45)",
        "border-color": "rgba(140, 130, 160, 0.5)",
        "background-image-opacity": 0.4,
      } },
    // REFEREE — small dot, claude logo, teal/cyan tone (peer-review)
    { selector: "node[kind = 'referee']", style: {
        "shape": "ellipse",
        "background-color": "rgba(110, 200, 200, 0.85)",
        "background-opacity": 1,
        "background-image": "data(logoUri)",
        "background-fit": "contain",
        "background-image-smoothing": "yes",
        "background-clip": "node",
        "background-width": "20px", "background-height": "20px",
        "background-position-x": "50%", "background-position-y": "50%",
        "background-image-opacity": 0.98,
        "border-color": "rgba(140, 220, 220, 0.85)",
        "border-width": 2,
        "width": 32, "height": 32,
        "label": "",
      } },
    { selector: "node[kind = 'referee'][status = 'sleep']", style: {
        "background-color": "rgba(100, 130, 130, 0.45)",
        "border-color": "rgba(140, 160, 160, 0.5)",
        "background-image-opacity": 0.4,
      } },
    // Edge styling by kind
    // Federation arrows (master → sub-paper directors) — strong dashed flow.
    { selector: "edge[kind = 'federation']", style: {
        // v3.6.1: same unified style. Differentiator = animation when fresh.
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "bezier",
      } },
    { selector: "edge[kind = 'directive']", style: {
        "line-style": "dashed", "line-dash-pattern": [6, 6],
        "line-color": "rgba(180, 160, 220, 0.50)",
        "target-arrow-color": "rgba(180, 160, 220, 0.65)",
        "target-arrow-shape": "triangle-backcurve",
        "width": 1.4, "curve-style": "bezier",
      } },
    // v3.6.1 (4 May, "kesikli çizgilerin bazıları gereksiz küçük bazıları
    // ideal, bir ayar tutturur musun"): unified dash pattern [7,5] across
    // all structural edges. Owned stays dotted (different visual = different
    // semantic: ownership, not flow). Message [10,5] slightly bigger for
    // prominence. Related [6,8] for cross-paper distinction.

    // v3.6.1 (4 May, "tüm birleştirme çizgilerinde aynı şekli kullan aynı
    // kalınlığı kullan"): UNIFIED edge style for ALL connection types.
    // Same dash pattern [12, 6], same width 2.0, same color family
    // (cool-grey-blue with type-specific tint). The ONLY differentiator is
    // animation: dashes flow only when there's recent traffic on that pair.
    { selector: "edge[kind = 'spawned']", style: {
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "bezier",
      } },
    { selector: "edge[kind = 'owned']", style: {
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "bezier",
      } },
    { selector: "edge[kind = 'legacy']", style: {
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "bezier",
      } },
    { selector: "edge[kind = 'satellite']", style: {
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "bezier",
      } },
    // PEER MESSAGES (mailbox). Curved offset bezier so they don't overlap
    // structural edges. Color + width decided live in animation loop.
    { selector: "edge[kind = 'message']", style: {
        // v3.6.1: same unified base style as all others. Animation makes
        // it stand out when fresh.
        "line-style": "dashed", "line-dash-pattern": [12, 6],
        "line-color": "rgba(170, 200, 200, 0.45)",
        "target-arrow-color": "rgba(170, 200, 200, 0.65)",
        "source-arrow-color": "rgba(170, 200, 200, 0.65)",
        "target-arrow-shape": "triangle", "arrow-scale": 1.1,
        "width": 2.0, "curve-style": "unbundled-bezier",
        "control-point-distances": [40], "control-point-weights": [0.5],
        "z-index": 8,
      } },
    // CROSS-PAPER RELATED — master flagged synergy between two packets.
    // Subtle teal dashed line; no arrows (it's a symmetric link).
    { selector: "edge[kind = 'related']", style: {
        "line-style": "dashed", "line-dash-pattern": [6, 8],
        "line-color": "rgba(110, 220, 220, 0.55)",
        "target-arrow-color": "rgba(110, 220, 220, 0.0)",
        "source-arrow-color": "rgba(110, 220, 220, 0.0)",
        "target-arrow-shape": "none", "source-arrow-shape": "none",
        "width": 1.4, "curve-style": "unbundled-bezier",
        "control-point-distances": [40], "control-point-weights": [0.5],
        "z-index": 4, "opacity": 0.85,
      } },
    { selector: "node:selected", style: { "border-color": "#0a84ff", "border-width": 4, "background-opacity": 1 } },
    // v3.6.2 perf: static packet opacity by status. rAF only animates
    // running/verifying/primary_done + recently_touched; pending/settled
    // get their opacity here so cytoscape style cache handles them.
    { selector: "node[kind = 'packet'][status = 'pending']", style: {
        "opacity": 0.92, "background-image-opacity": 0.88, "border-opacity": 0.75,
      } },
    { selector: "node[kind = 'packet'][status = 'verified']", style: {
        "opacity": 0.72, "background-image-opacity": 0.78, "border-opacity": 0.65,
      } },
    { selector: "node[kind = 'packet'][status = 'conflict']", style: {
        "opacity": 0.72, "background-image-opacity": 0.78, "border-opacity": 0.65,
      } },
    { selector: "node[kind = 'packet'][status = 'failed']", style: {
        "opacity": 0.72, "background-image-opacity": 0.78, "border-opacity": 0.65,
      } },
    { selector: "edge", style: {
        "width": 2.0,
        "line-color": "rgba(255,255,255,0.50)",
        "target-arrow-color": "rgba(255,255,255,0.72)",
        "target-arrow-shape": "triangle", "curve-style": "bezier", "arrow-scale": 1.3,
      } },
    { selector: ".dimmed", style: { "opacity": 0.22 } },
    { selector: ".highlighted", style: { "opacity": 1, "z-index": 10 } },
    { selector: "edge.highlighted", style: {
        "line-color": "rgba(10,132,255,0.85)", "target-arrow-color": "rgba(10,132,255,0.95)", "width": 2.6,
      } },
    // legend filter: status not in checked set → fade (still visible)
    { selector: "node.filtered-out", style: {
        "opacity": 0.18,
        "background-image-opacity": 0.20,
        "border-opacity": 0.30,
        "text-opacity": 0.30,
      } },
    { selector: "edge.filtered-out", style: { "opacity": 0.10 } },
  ];
}

function initCy() {
  cy = cytoscape({
    container: document.getElementById("cy"),
    elements: [], style: styleSheet(), layout: { name: "preset" },
    wheelSensitivity: 0.2, minZoom: 0.04, maxZoom: 3.5,
    // Ctrl-drag = box-select group; bare drag = pan canvas
    boxSelectionEnabled: true,
    selectionType: "additive",
  });
  // Default cytoscape behaviour: shift+drag = box-select. Map ctrl too.
  document.getElementById("cy").addEventListener("mousedown", e => {
    if (e.ctrlKey || e.metaKey) cy.userPanningEnabled(false);
  });
  document.getElementById("cy").addEventListener("mouseup", () => {
    cy.userPanningEnabled(true);
  });
  // Cytoscape uses Shift for box; intercept Ctrl and translate to Shift
  // by setting a "modifier override" on the renderer. Easier: just listen
  // for ctrl+drag and emulate selection programmatically.
  let _ctrlBoxStart = null;
  cy.on("mousedown", (e) => {
    const orig = e.originalEvent;
    if (orig && (orig.ctrlKey || orig.metaKey) && e.target === cy) {
      _ctrlBoxStart = { x: e.position.x, y: e.position.y };
    }
  });
  cy.on("mouseup", (e) => {
    if (!_ctrlBoxStart) return;
    const x1 = Math.min(_ctrlBoxStart.x, e.position.x);
    const x2 = Math.max(_ctrlBoxStart.x, e.position.x);
    const y1 = Math.min(_ctrlBoxStart.y, e.position.y);
    const y2 = Math.max(_ctrlBoxStart.y, e.position.y);
    if (x2 - x1 > 6 && y2 - y1 > 6) {
      cy.nodes().forEach(n => {
        const k = n.data("kind");
        if (k && k !== "packet") return;
        const p = n.position();
        if (p.x >= x1 && p.x <= x2 && p.y >= y1 && p.y <= y2) n.select();
      });
    }
    _ctrlBoxStart = null;
  });
  // single-click → select; double-click → open scoped chat
  let _lastTapAt = 0, _lastTapId = null;
  cy.on("tap", "node", e => {
    const n = e.target;
    const k = n.data("kind");
    if (k && k !== "packet" && k !== "director" && k !== "critic" && k !== "master" && k !== "referee") return;
    const now = Date.now();
    const id = n.id();
    if (now - _lastTapAt < 360 && _lastTapId === id) {
      // double-tap → open chat scoped to this node
      const scope = (k === "packet" || !k) ? `packet:${id}` : `brain:${id}`;
      openChat(scope);
      _lastTapAt = 0; _lastTapId = null;
      return;
    }
    _lastTapAt = now; _lastTapId = id;
    if (!k || k === "packet") selectNode(n);
    else if (k === "master" || k === "director" || k === "critic" || k === "referee") {
      selectBrain(n);
    }
  });
  cy.on("tap", e => {
    if (e.target === cy) {
      closePanel();
    }
  });
  // v3 (3 May ikindi): right-click on a paper compound or any of its
  // child packets/directors → open the paper PDF in a side panel iframe.
  cy.on("cxttap", "node", e => {
    e.preventDefault && e.preventDefault();
    if (e.originalEvent) {
      // Critical: prevent NATIVE context menu — without this the second
      // right-click after an intervening left-click sometimes lets the
      // browser's right-click menu eat focus before we open the panel.
      e.originalEvent.preventDefault && e.originalEvent.preventDefault();
      e.originalEvent.stopPropagation && e.originalEvent.stopPropagation();
    }
    const n = e.target;
    const id = n.id();
    const kind = n.data("kind");
    // v3.9.2 (6 May, Alperen "sadece master ve director"): right-click PDF
    // panel ONLY for master + director. Critic, packet, paper-compound,
    // project-compound, referee → no-op (right-click does nothing).
    if (kind === "master") {
      const projKey = (id === "master::root") ? "bsc" : id.replace("master::", "");
      openProjectSnapshotPanel(projKey);
      return;
    }
    if (kind === "director") {
      const paperKey = n.data("paper") || (id.startsWith("director::") ? id.slice(10) : "");
      if (paperKey) openPaperPdfPanel(paperKey);
      return;
    }
    // critic / packet / paper / project / referee → no PDF
    return;
  });
  // v3.6.3 (4 May): cy.on("cxttap") was unreliable AFTER the first PDF panel
  // opened — once the iframe was in the DOM it occasionally swallowed
  // subsequent contextmenu events before cytoscape could see them. Solve by
  // bypassing cytoscape's event system: do raw DOM contextmenu in capture
  // phase on #cy, then hit-test nodes using cytoscape's renderedBoundingBox.
  // This is invariant to focus state and iframe presence.
  const _cyCanvas = document.getElementById("cy");
  if (_cyCanvas) {
    _cyCanvas.addEventListener("contextmenu", ev => {
      ev.preventDefault();
      ev.stopPropagation();
      if (!cy) return;
      const rect = _cyCanvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      // Hit-test: walk nodes, last match wins (drawn-on-top).
      let target = null;
      cy.nodes().forEach(n => {
        const k = n.data("kind");
        if (k && k !== "packet" && k !== "director" && k !== "critic"
            && k !== "master" && k !== "referee") return;
        const bb = n.renderedBoundingBox();
        if (x >= bb.x1 && x <= bb.x2 && y >= bb.y1 && y <= bb.y2) target = n;
      });
      if (!target) return;
      // v3.9.2 (6 May, Alperen "sadece master ve director"): same filter
      // as the cy.cxttap path above — only master + director get a PDF.
      const k = target.data("kind");
      const id = target.id();
      if (k === "master") {
        const projKey = (id === "master::root") ? "bsc" : id.replace("master::", "");
        openProjectSnapshotPanel(projKey);
        return;
      }
      if (k === "director") {
        const paperKey = target.data("paper") || (id.startsWith("director::") ? id.slice(10) : "");
        if (paperKey) openPaperPdfPanel(paperKey);
        return;
      }
      // critic / packet / paper / project / referee → no PDF
      return;
    }, true);  // capture phase — beats anything bubbling up
  }
  cy.on("dragfree", "node", () => savePositions());
}

// ====================================================================
// Lock button (Alperen 3 May ikindi: "sadece ekranında kilit olsa yeter").
// Dashboard-only overlay; OS unaffected. Caydırıcı amaçlı şifre.
// ====================================================================
const LOCK_PASSWORD = "CHANGE_ME";

function showLockOverlay() {
  const ov = document.getElementById("lock-overlay");
  if (!ov) { console.warn("lock-overlay not in DOM"); return; }
  ov.hidden = false;
  ov.style.display = "flex";  // override any css conflicts
  const pw = document.getElementById("lock-pw");
  if (pw) { pw.value = ""; setTimeout(() => pw.focus(), 50); }
}

function hideLockOverlay() {
  const ov = document.getElementById("lock-overlay");
  if (ov) { ov.hidden = true; ov.style.display = "none"; }
  const err = document.getElementById("lock-err");
  if (err) err.textContent = "";
  const pw = document.getElementById("lock-pw");
  if (pw) pw.value = "";
}

function wireLockButton() {
  const btn = document.getElementById("lock-btn");
  const form = document.getElementById("lock-form");
  const pwInput = document.getElementById("lock-pw");
  if (btn && !btn._lockWired) {
    btn._lockWired = true;
    btn.addEventListener("click", async () => {
      // Show overlay first (instant visual)
      showLockOverlay();
      // Then trigger OS-level screen lock — kimse kurcalamasın
      try { await fetch("/api/lock", {method: "POST"}); } catch (e) {}
    });
  }
  // Use a single explicit submit handler — no dependency on form 'submit'
  // bubbling (some browsers + autofocus combos eat it).
  function checkPw() {
    const pw = (pwInput && pwInput.value) || "";
    const err = document.getElementById("lock-err");
    if (pw === LOCK_PASSWORD) {
      hideLockOverlay();
    } else {
      if (err) err.textContent = "yanlış şifre";
      if (pwInput) { pwInput.value = ""; pwInput.focus(); }
    }
  }
  if (form && !form._lockWired) {
    form._lockWired = true;
    form.addEventListener("submit", (e) => { e.preventDefault(); checkPw(); });
  }
  if (pwInput && !pwInput._lockWired) {
    pwInput._lockWired = true;
    pwInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); checkPw(); }
    });
  }
  // unlock button (in case form submit is suppressed)
  const submitBtn = form ? form.querySelector("button[type='submit']") : null;
  if (submitBtn && !submitBtn._lockWired) {
    submitBtn._lockWired = true;
    submitBtn.addEventListener("click", (e) => { e.preventDefault(); checkPw(); });
  }
}

// Run wiring NOW if DOM is already parsed, else wait for DOMContentLoaded.
if (document.readyState !== "loading") {
  wireLockButton();
} else {
  document.addEventListener("DOMContentLoaded", wireLockButton);
}

// v3.9.2 (6 May, Alperen): right-click on a master node opens a SNAPSHOT
// PDF — what the project knows so far (prompt + master plan synth +
// verified findings + open questions). Built on the fly from db rows.
function openProjectSnapshotPanel(projKey) {
  const existing = document.getElementById("paper-pdf-panel");
  if (existing) existing.remove();
  const panel = document.createElement("div");
  panel.id = "paper-pdf-panel";
  panel.style.cssText = (
    "position:fixed; top:0; right:0; width:42vw; height:100vh; " +
    "background:#1a1a1f; border-left:1px solid #444; z-index:99999; " +
    "display:flex; flex-direction:column; box-shadow:-4px 0 16px rgba(0,0,0,0.6);"
  );
  panel.innerHTML = (
    '<div style="padding:8px 12px; background:#222; color:#eee; ' +
    'display:flex; justify-content:space-between; align-items:center; ' +
    'font-family:system-ui; font-size:14px;">' +
    '  <span id="paper-pdf-title">project snapshot</span>' +
    '  <span>' +
    '    <button id="paper-pdf-refresh" style="background:#444; color:#eee; ' +
    '       border:1px solid #666; padding:2px 8px; cursor:pointer; margin-right:6px;">↻ refresh</button>' +
    '    <button id="paper-pdf-close" style="background:#444; color:#eee; ' +
    '       border:1px solid #666; padding:2px 8px; cursor:pointer;">close</button>' +
    '  </span>' +
    '</div>' +
    '<iframe id="paper-pdf-iframe" tabindex="-1" style="flex:1; border:0; background:#fff;"></iframe>'
  );
  document.body.appendChild(panel);
  document.getElementById("paper-pdf-close").onclick = () => panel.remove();
  document.getElementById("paper-pdf-title").textContent = "snapshot: " + projKey;
  const ifr = document.getElementById("paper-pdf-iframe");
  const reload = () => {
    ifr.src = "/api/project/" + projKey + "/snapshot.pdf?t=" + Date.now();
  };
  reload();
  document.getElementById("paper-pdf-refresh").onclick = reload;
  ifr.addEventListener("load", () => {
    try { ifr.blur(); } catch (e) {}
    const cyc = document.getElementById("cy");
    if (cyc && cyc.focus) { try { cyc.focus({preventScroll: true}); } catch (e) {} }
  }, { once: true });
}

function openPaperPdfPanel(paperKey) {
  // v3.6.2 (4 May): always destroy + recreate so the second right-click after
  // some intervening click reliably shows a fresh panel. Reusing the existing
  // node was leaving Chrome's PDF iframe in a hung state on rapid src swaps.
  const existing = document.getElementById("paper-pdf-panel");
  if (existing) existing.remove();

  const panel = document.createElement("div");
  panel.id = "paper-pdf-panel";
  panel.style.cssText = (
    "position:fixed; top:0; right:0; width:42vw; height:100vh; " +
    "background:#1a1a1f; border-left:1px solid #444; z-index:99999; " +
    "display:flex; flex-direction:column; visibility:visible; " +
    "opacity:1; pointer-events:auto; transform:none; " +
    "box-shadow:-4px 0 16px rgba(0,0,0,0.6);"
  );
  panel.innerHTML = (
    '<div style="padding:8px 12px; background:#222; color:#eee; ' +
    'display:flex; justify-content:space-between; align-items:center; ' +
    'font-family:system-ui; font-size:14px;">' +
    '  <span id="paper-pdf-title">paper</span>' +
    '  <span>' +
    '    <a id="paper-pdf-tex" href="#" style="color:#9af; margin-right:12px;" ' +
    '       target="_blank">view .tex</a>' +
    '    <button id="paper-pdf-close" style="background:#444; color:#eee; ' +
    '       border:1px solid #666; padding:2px 8px; cursor:pointer;">close</button>' +
    '  </span>' +
    '</div>' +
    '<iframe id="paper-pdf-iframe" tabindex="-1" style="flex:1; border:0; background:#fff;"></iframe>'
  );
  document.body.appendChild(panel);
  document.getElementById("paper-pdf-close").onclick = () => panel.remove();
  document.getElementById("paper-pdf-title").textContent = "paper: " + paperKey;
  const _ifr = document.getElementById("paper-pdf-iframe");
  _ifr.src = "/api/paper/" + paperKey + "/pdf?t=" + Date.now();
  // After the PDF loads, blur the iframe so subsequent right-clicks on the
  // cytoscape canvas aren't intercepted by the PDF.js viewer's focus chain.
  _ifr.addEventListener("load", () => {
    try { _ifr.blur(); } catch (e) {}
    const cyc = document.getElementById("cy");
    if (cyc && cyc.focus) { try { cyc.focus({preventScroll: true}); } catch (e) {} }
  }, { once: true });
  document.getElementById("paper-pdf-tex").href = "/api/paper/" + paperKey + "/tex";
}

// v3.6.1 (4 May): just pull directors NEAR the compound centroid; the
// rest of the children stay mixed exactly as cose-bilkent placed them.
// Earlier draft enforced strict concentric rings, but Alperen preferred
// the natural mixed layout — only the director needs to sit central so
// you can see at a glance which paper a packet belongs to.
// v3.6.1 (4 May, "üst üste gelme durumu var tüm dotlar için geçerli bir
// uzaklık komutu yazsana"): O(n²) collision-resolution pass that
// iteratively pushes any pair of overlapping nodes apart until everyone
// has at least MIN_GAP px of clear space around them. Compound (paper)
// nodes ignored — they auto-fit their children. Locked nodes stay put.
function spreadNoOverlap(opts) {
  if (!cy) return;
  const cfg = Object.assign({minGap: 14, maxIter: 8, step: 0.5}, opts || {});
  const realNodes = cy.nodes().filter(n => {
    const k = n.data("kind");
    return !k || k === "packet" || k === "master" || k === "director"
        || k === "critic" || k === "referee";
  }).toArray();
  if (realNodes.length > 200) return;   // skip huge graphs — too slow

  // Snapshot positions + radii ONCE per iter, mutate cheap arrays in-loop.
  const N = realNodes.length;
  const px = new Float64Array(N), py = new Float64Array(N);
  const r  = new Float64Array(N);
  const locked = new Uint8Array(N);
  for (let i = 0; i < N; i++) {
    const n = realNodes[i];
    const bb = n.boundingBox({includeLabels: false});
    r[i] = Math.max(bb.w, bb.h) / 2;
    locked[i] = n.locked() ? 1 : 0;
  }

  for (let iter = 0; iter < cfg.maxIter; iter++) {
    // refresh positions each iter
    for (let i = 0; i < N; i++) {
      const p = realNodes[i].position();
      px[i] = p.x; py[i] = p.y;
    }
    let moved = false;
    for (let i = 0; i < N; i++) {
      for (let j = i + 1; j < N; j++) {
        const dx = px[j] - px[i], dy = py[j] - py[i];
        const distSq = dx * dx + dy * dy;
        const minDist = r[i] + r[j] + cfg.minGap;
        if (distSq < minDist * minDist) {
          const dist = Math.sqrt(distSq) || 0.01;
          const overlap = minDist - dist;
          const ux = dx / dist, uy = dy / dist;
          const push = overlap * cfg.step * 0.5;
          if (!locked[i]) { px[i] -= ux * push; py[i] -= uy * push; }
          if (!locked[j]) { px[j] += ux * push; py[j] += uy * push; }
          moved = true;
        }
      }
    }
    if (!moved) break;
    cy.batch(() => {
      for (let i = 0; i < N; i++) {
        if (!locked[i]) realNodes[i].position({x: px[i], y: py[i]});
      }
    });
  }
}


function recenterDirectors() {
  if (!cy) return;
  cy.batch(() => {
    cy.nodes('node[id ^= "paper::"]').forEach(paperCompound => {
      const children = paperCompound.children();
      if (children.length === 0) return;
      const director = children.filter(c => c.data("kind") === "director")[0];
      if (!director) return;

      // v3.7 (5 May, Alperen "hücre şeması"): director → paper compound
      // CENTROID (nucleus); critics → ring around director (organelles);
      // packets stay as scattered cytoplasm via cose-bilkent.
      // Compute centroid over packets only (not critics, not director —
      // they're the cell core, packets define the cytoplasm extent).
      const packets = children.filter(c => c.data("kind") === "packet");
      const critics = children.filter(c => c.data("kind") === "critic"
                                         || c.data("kind") === "referee");
      let cx, cy_;
      if (packets.length) {
        let sx = 0, sy = 0;
        packets.forEach(p => { const pp = p.position(); sx += pp.x; sy += pp.y; });
        cx = sx / packets.length; cy_ = sy / packets.length;
      } else {
        const cb = paperCompound.position();
        cx = cb.x; cy_ = cb.y;
      }

      // Director → centroid (nucleus). Skip if user has dragged it (locked).
      if (!director.locked()) {
        const cur = director.position();
        director.position({
          x: cur.x + (cx - cur.x) * 0.85,   // strong pull, near full center
          y: cur.y + (cy_ - cur.y) * 0.85,
        });
      }
      const dpos = director.position();

      // Critics → equiangular ring at fixed radius. Mu/dimensions:
      // radius = 55 px (snug — Alperen "yakın olsun").
      const radius = 55;
      const m = critics.length;
      if (m === 0) return;
      // Sort by id for stable angular order across reflows
      critics.sort((a, b) => a.id().localeCompare(b.id()));
      // Start from top (-π/2) so first critic is at 12 o'clock
      const start = -Math.PI / 2;
      critics.forEach((c, i) => {
        if (c.locked()) return;
        const angle = start + (2 * Math.PI * i) / m;
        c.position({
          x: dpos.x + radius * Math.cos(angle),
          y: dpos.y + radius * Math.sin(angle),
        });
      });
    });
  });
}


// v3.6.2 perf: apply bright-color override when an edge becomes fresh
// (msg_recent=true), or clear inline overrides when it becomes stale so
// the stylesheet defaults at line 1042+ paint the dim look. Called once
// on transition (in applyGraph) — NOT every rAF.
function _applyEdgeMsgRecentStyle(el) {
  const k = el.data("kind");
  if (k === "depends" || k === "related") {
    if (el.data("msg_recent")) {
      el.style("line-color", "rgba(220, 230, 230, 0.90)");
    } else {
      el.removeStyle("line-color line-dash-offset");
    }
    return;
  }
  if (k !== "message" && k !== "spawned" && k !== "owned"
      && k !== "legacy" && k !== "satellite" && k !== "federation") return;
  if (el.data("msg_recent")) {
    el.style("line-color", "rgba(225, 232, 232, 0.92)");
    el.style("target-arrow-color", "rgba(225, 232, 232, 0.95)");
    if (k === "message") el.style("source-arrow-color", "rgba(225,232,232,0.95)");
    el.style("width", 2.4);
  } else {
    el.removeStyle("line-color target-arrow-color source-arrow-color width line-dash-offset");
  }
  if (k === "message") {
    const bidir = !!el.data("bidir");
    el.style("source-arrow-shape", "none");
    el.style("target-arrow-shape", bidir ? "none" : "triangle");
  }
}

function applyGraph(g) {
  if (!cy) initCy();
  // v3.9.2: keep paper → project_id map fresh from graph data
  for (const n of (g.nodes || [])) {
    const d = n.data || {};
    if (d.paper && d.project_id) _PAPER_PROJECT[d.paper] = d.project_id;
    if (d.kind === "paper" && d.id && d.id.startsWith("paper::") && d.project_id) {
      _PAPER_PROJECT[d.id.slice(7)] = d.project_id;
    }
  }
  // Augment node data with provider logo + task icon data URIs so the
  // cytoscape style can layer them as background images.
  g.nodes.forEach(n => {
    const k = n.data.kind;
    if (n.data.assigned_to && (!k || k === "packet")) {
      n.data.logoUri = logoBgUri(providerOf(n.data.assigned_to));
      n.data.taskUri = taskIconUri(n.data.status);
    } else if (k === "master" || k === "director" || k === "critic" || k === "referee") {
      // v3.6 (4 May): brain nodes carry `assigned_to` = their model
      // (e.g. claude_sub:fresh_opus, claude_sub:haiku). Use the actual
      // provider for the logo so the user can see at a glance which
      // family runs each dot. Falls back to claude_sub if unset.
      const prov = providerOf(n.data.assigned_to || "claude_sub:fresh_opus");
      n.data.logoUri = logoBgUri(prov);
    }
  });
  // STICKY DIFF: never wipe-and-readd. Only add/remove the changed elements,
  // update data on existing ones. Existing positions stay rock-solid.
  const fp = topologyFingerprint(g);
  // Update only the fields that actually change frame-to-frame. Touching
  // logoUri/taskUri triggers cytoscape style recomputation → icon flicker.
  const MUTABLE_NODE_FIELDS = ["status", "active", "msg_count", "msg_priority",
                                "msg_kind", "tick_count", "spawn_count",
                                "verified_count", "cost_usd_24h", "current_priority",
                                "dream_mode", "spawned_by", "recently_touched"];
  const MUTABLE_EDGE_FIELDS = ["active", "msg_recent", "msg_count", "msg_priority",
                                "msg_kind", "bidir", "reason"];
  g.nodes.forEach(n => {
    const el = cy.getElementById(n.data.id);
    if (!el.length) return;
    let cleanupAnim = false;
    MUTABLE_NODE_FIELDS.forEach(k => {
      if (n.data[k] !== undefined && el.data(k) !== n.data[k]) {
        if (k === "status" || k === "recently_touched") cleanupAnim = true;
        el.data(k, n.data[k]);
      }
    });
    // v3.6.2 perf: when an animated state ends, clear inline opacity
    // overrides so the stylesheet selector (pending/verified/...) controls
    // the static look.
    if (cleanupAnim && el.data("kind") === "packet") {
      const s = el.data("status");
      const isAnim = el.data("recently_touched")
        || s === "running" || s === "verifying" || s === "primary_done";
      if (!isAnim) el.removeStyle("opacity background-image-opacity border-opacity");
    }
  });
  g.edges.forEach(e => {
    const el = cy.getElementById(e.data.id);
    if (!el.length) return;
    let recentTransition = false;
    MUTABLE_EDGE_FIELDS.forEach(k => {
      if (e.data[k] !== undefined && el.data(k) !== e.data[k]) {
        if (k === "msg_recent") recentTransition = true;
        el.data(k, e.data[k]);
      }
    });
    if (recentTransition) _applyEdgeMsgRecentStyle(el);
  });
  if (fp === topologyFP) {
    return;     // pure data refresh, no structural change → no layout
  }
  // Topology changed: compute diff
  const newNodeIds = new Set(g.nodes.map(n => n.data.id));
  const newEdgeIds = new Set(g.edges.map(e => e.data.id));
  const toRemove = [];
  cy.nodes().forEach(n => { if (!newNodeIds.has(n.id())) toRemove.push(n); });
  cy.edges().forEach(e => { if (!newEdgeIds.has(e.id())) toRemove.push(e); });
  toRemove.forEach(el => el.remove());

  const existingNodeIds = new Set(cy.nodes().map(n => n.id()));
  const existingEdgeIds = new Set(cy.edges().map(e => e.id()));
  const newNodeData = g.nodes.filter(n => !existingNodeIds.has(n.data.id));
  const newEdgeData = g.edges.filter(e => !existingEdgeIds.has(e.data.id));
  if (newNodeData.length || newEdgeData.length) {
    cy.add([...newNodeData, ...newEdgeData]);
    // Newly-added fresh edges need their bright-color override applied
    // once. Stylesheet defaults handle the dim case automatically.
    newEdgeData.forEach(e => {
      if (e.data && e.data.msg_recent) {
        _applyEdgeMsgRecentStyle(cy.getElementById(e.data.id));
      }
    });
  }
  topologyFP = fp;

  const saved = loadPositions();
  const newNodes = [];
  newNodeData.forEach(n => {
    const el = cy.getElementById(n.data.id);
    if (saved[n.data.id]) el.position(saved[n.data.id]);
    else newNodes.push(el);
  });

  if (newNodes.length > 0) {
    const totalNodes = cy.nodes().length;
    const isFullCold = totalNodes === newNodes.length;
    // SAFETY NET: when many existing nodes have valid positions but the new
    // batch is huge (e.g. 5+ at once), parent compound positions are
    // unreliable for smart-placement (compounds derive position from
    // children, chicken-and-egg). Force a localised cose-bilkent so the new
    // batch finds proper positions and doesn't pile at origin.
    const forceLayout = isFullCold || newNodes.length >= 5;

    // STICKY ALWAYS: once the graph has positions, never auto-relayout.
    // Smart placement for new nodes: scan existing siblings (same parent),
    // pick the angular slot whose nearest-neighbor distance is largest.
    // Avoids the "everything stacked at radius 70" pile.
    if (!forceLayout) {
      newNodes.forEach(n => {
        const parentId = n.data("parent");
        const parent = parentId ? cy.getElementById(parentId) : null;
        // v3.6.1 (4 May): centroid from POSITIONED siblings only.
        // parent.position() pulls toward (0,0) when sibling new-nodes
        // are still unpositioned, sending the placement off into the
        // upper-left void. Computing from non-(0,0) siblings fixes it.
        const placedSiblings = parent && parent.length
          ? parent.children().filter(s => {
              if (s.id() === n.id()) return false;
              const p = s.position();
              return Math.abs(p.x) > 0.5 || Math.abs(p.y) > 0.5;  // not at origin
            })
          : cy.collection();
        let center = { x: 0, y: 0 };
        if (placedSiblings.length > 0) {
          let sx = 0, sy = 0;
          placedSiblings.forEach(s => { const p = s.position(); sx += p.x; sy += p.y; });
          center = { x: sx / placedSiblings.length, y: sy / placedSiblings.length };
        } else if (parent && parent.length) {
          // fallback: parent's reported position
          center = parent.position();
        }
        const siblings = placedSiblings
          .map(s => { const p = s.position(); return {
            x: p.x - center.x, y: p.y - center.y,
            d: Math.hypot(p.x - center.x, p.y - center.y),
          }; });
        // try 24 candidate slots at varying radii; keep the one with the
        // biggest distance to the closest sibling (greedy max-min).
        // v3.6.1 (4 May, "yeni dotlar biraz uzakta"): tighten radii.
        const SLOTS = 24, R_MIN = 55, R_MAX = 140, NODE_BUFFER = 50;
        let bestPos = null, bestMin = -1;
        for (let i = 0; i < SLOTS; i++) {
          const a = (i / SLOTS) * 2 * Math.PI + (Math.random() - 0.5) * 0.05;
          const r = R_MIN + (R_MAX - R_MIN) * ((i % 3) / 2);  // 3 radius bands
          const cx = r * Math.cos(a), cy = r * Math.sin(a);
          const minDist = siblings.length === 0 ? 1000 :
            Math.min(...siblings.map(s => Math.hypot(cx - s.x, cy - s.y)));
          if (minDist > bestMin) { bestMin = minDist; bestPos = { cx, cy }; }
          if (bestMin > NODE_BUFFER) break;  // good enough
        }
        if (!bestPos) {
          const a = Math.random() * 2 * Math.PI;
          bestPos = { cx: 85 * Math.cos(a), cy: 85 * Math.sin(a) };
        }
        n.position({ x: center.x + bestPos.cx, y: center.y + bestPos.cy });
      });
      startAnimLoop();
      return;
    }

    // Lock existing nodes only when not full cold (preserve manual layout).
    const existingPlaced = isFullCold ? [] : cy.nodes().difference(cy.collection(newNodes));
    existingPlaced.forEach(n => n.lock());
    const baseOpts = {
      name: "cose-bilkent",
      animate: "end", animationDuration: 360, animationEasing: "ease-out",
      nodeDimensionsIncludeLabels: true,
      // v3.6.1 (4 May, Alperen "araları biraz olsun abartmadan"):
      // moderate spacing bump — idealEdgeLength 90→115, nodeRepulsion
      // 9500→13000, tilingPadding 22→30. Enough breathing room around
      // director without making the canvas feel sparse.
      idealEdgeLength: 115,
      edgeElasticity: 0.50,
      // v3.9.2 (6 May): nodeRepulsion 13000→18000 + numIter 2400→3500
      // — Alperen "üst üste geliyor" — packets in mass-gap-1d compound
      // overlap when only 1 paper exists. Stronger repulsion + more iters
      // = clean spread. nestingFactor stays 1.5 for cross-project distance.
      nestingFactor: 1.5,
      nodeRepulsion: 18000,
      gravity: 0.50,
      gravityRange: 2.0,
      gravityCompound: 5.0,
      gravityRangeCompound: 1.8,
      tilingPaddingVertical: 30,
      tilingPaddingHorizontal: 30,
      // v3.7 (5 May): tile=false. Cose-bilkent default: edge'siz compound
      // child'ları (depends_on chain'i olmayan packet'ler) grid'e sıralanır.
      // tile=false → force-directed kalır, randomize=true initial pozisyon
      // ile gerçek karma karışık dağılım. nodeRepulsion (13000) overlap'i
      // önler. Önceki "düzenli sıralandı" şikayeti idealEdgeLength tweak'iyle
      // birlikte gelmişti — bu sefer sadece tile değiştir.
      tile: false,
      numIter: 3500,
      fit: false,
    };
    try {
      cy.layout({
        ...baseOpts,
        randomize: isFullCold,
        // Cold-start MUST fit so nodes don't end up off-screen.
        fit: isFullCold,
        padding: 40,
      }).run();
      if (isFullCold) {
        setTimeout(() => {
          try {
            cy.layout({ ...baseOpts, randomize: false, animate: false,
                        numIter: 800, fit: true, padding: 40 }).run();
            recenterDirectors();   // v3.6.1: director → paper compound center
            // POST-LAYOUT: pull communicating brain pairs closer. cose-bilkent
            // doesn't honour per-edge length, so we manually move source &
            // target of every message edge 25% toward each other midpoint.
            // Compound parents auto-resize to track child positions.
            cy.batch(() => {
              cy.edges('[kind = "message"]').forEach(e => {
                const s = e.source(), t = e.target();
                const sp = s.position(), tp = t.position();
                const mx = (sp.x + tp.x) / 2, my = (sp.y + tp.y) / 2;
                const cnt = e.data("msg_count") || 1;
                const pull = Math.min(0.18 + cnt * 0.04, 0.40);  // 18-40%
                if (!s.locked()) s.position({x: sp.x + (mx-sp.x)*pull, y: sp.y + (my-sp.y)*pull});
                if (!t.locked()) t.position({x: tp.x + (mx-tp.x)*pull, y: tp.y + (my-tp.y)*pull});
              });
            });
            const real = cy.nodes().filter(n => {
              const k = n.data("kind");
              return !k || k === "packet" || k === "master"
                  || k === "director" || k === "critic" || k === "referee";
            });
            if (real.length) cy.fit(real, 50);
          } catch (e) { /* ignore */ }
        }, 600);
      }
    } catch (err) {
      cy.layout({
        name: "cose", animate: false, nodeDimensionsIncludeLabels: true,
        idealEdgeLength: 90, nodeRepulsion: 7000, padding: 22,
        componentSpacing: 32, gravity: 0.5, fit: false,
      }).run();
    } finally {
      // unlock for user dragging once layout settles
      setTimeout(() => existingPlaced.forEach(n => n.unlock()), 600);
    }
  }
  startAnimLoop();   // ensure canlılık ticker runs (idempotent)
  // Fit only on actual packet nodes — including paper/phase compound nodes
  // expands the bounding box too far and makes everything look tiny.
  const realNodes = cy.nodes().filter(n => !n.data("kind"));
  if (realNodes.length > 0) {
    cy.fit(realNodes, 60);
    requestAnimationFrame(() => {
      const r = cy.nodes().filter(n => !n.data("kind"));
      if (r.length > 0) cy.fit(r, 60);
    });
  }
  applyStatusFade();
  applyCentralitySizing();
  // v3.9.1 (6 May): re-apply project filter so refresh / auto-refresh
  // doesn't unhide elements from the inactive project.
  applyProjectFilter();
  // v3.6.1 (4 May): re-center director once after layout settles. Spread
  // is heavy (O(n²)) — only run on layoutstop, never on the multi-delay
  // chain. Recenter is light, runs a few times to beat animation race.
  const reCenter = () => {
    try { recenterDirectors(); }
    catch (err) { console.warn("recenter failed:", err); }
  };
  cy.one("layoutstop", () => {
    reCenter();
    try { spreadNoOverlap({minGap: 14, maxIter: 8}); reCenter(); }
    catch (err) { console.warn("spread failed:", err); }
  });
  setTimeout(reCenter, 200);
  setTimeout(reCenter, 800);
}

// Centrality sizing: more-connected nodes = visually bigger so the user
// can spot the "central mind" of each cluster at a glance.
function applyCentralitySizing() {
  if (!cy) return;
  const real = cy.nodes().filter(n => {
    const k = n.data("kind");
    return !k || k === "packet";
  });
  if (real.length === 0) return;
  let maxDeg = 1;
  real.forEach(n => { const d = n.degree(false); if (d > maxDeg) maxDeg = d; });
  const BASE = 50, EXTRA = 30;  // base 50px, up to 80px for most-connected
  real.forEach(n => {
    const d = n.degree(false);
    const ratio = maxDeg > 0 ? d / maxDeg : 0;
    const size = Math.round(BASE + EXTRA * ratio);
    n.data("size", size);
  });
}

// packet panel
const panel = () => document.getElementById("panel");
const panelBody = () => panel().querySelector(".panel-body");
function openPanel() {
  panel().classList.add("open");
  panel().setAttribute("aria-hidden", "false");
  document.body.classList.add("right-panel-open");
}
function closePanel() {
  panel().classList.remove("open");
  panel().setAttribute("aria-hidden", "true");
  selected = null;
  if (cy) cy.elements().removeClass("highlighted");
  if (!document.getElementById("report-panel").classList.contains("open")) {
    document.body.classList.remove("right-panel-open");
  }
}
function fitGraph(opts) {
  if (!cy) return;
  // shift+click on fit-btn = full re-layout (resets all positions to physics)
  const reLayout = opts && opts.reLayout;
  if (reLayout) {
    try {
      cy.layout({
        name: "cose-bilkent",
        animate: "end", animationDuration: 480,
        randomize: true,
        nodeDimensionsIncludeLabels: true,
        idealEdgeLength: 95,
        edgeElasticity: 0.40,
        nestingFactor: 0.30,
        nodeRepulsion: 8500,
        gravity: 0.45,
        gravityRange: 2.8,
        gravityCompound: 1.4,
        gravityRangeCompound: 1.6,
        tilingPaddingVertical: 18,
        tilingPaddingHorizontal: 18,
        tile: false,
        numIter: 2200,
        fit: true,
      }).run();
      // wipe saved positions so the fresh layout sticks
      try { localStorage.removeItem(POS_KEY); } catch (e) {}
      return;
    } catch (e) { /* fall through to plain fit */ }
  }
  const real = cy.nodes().filter(n => {
    const k = n.data("kind");
    return !k || k === "packet";
  });
  const eles = real.length > 0 ? real : cy.elements();
  if (eles.length === 0) return;
  cy.animate({ fit: { eles, padding: 50 } }, { duration: 280, easing: "ease-out" });
}

async function selectNode(n) {
  selected = n.id();
  // Just highlight selected + neighbours; don't dim the rest
  // (dim was making nodes invisible after navigating away).
  cy.elements().removeClass("highlighted");
  n.addClass("highlighted");
  n.neighborhood().addClass("highlighted");
  await showPacket(selected);
  openPanel();
}


// v3.6 (4 May): brain detail panel — single-click on master/director/critic.
async function selectBrain(n) {
  selected = n.id();
  cy.elements().removeClass("highlighted");
  n.addClass("highlighted");
  n.neighborhood().addClass("highlighted");
  await showBrain(selected);
  openPanel();
}

async function showBrain(nodeId) {
  const res = await fetch(`/api/brain?node_id=${encodeURIComponent(nodeId)}`);
  if (!res.ok) {
    panelBody().innerHTML = `<div class="empty">error loading ${escapeHtml(nodeId)}</div>`;
    return;
  }
  const b = await res.json();
  const provider = providerOf(b.model || "claude_sub:fresh_opus");
  const logoSrc = logoBgUri(provider) || logoBgUri("claude_sub");
  const focusBadge = b.focus
    ? `<span style="color:#f0a500"> [focus: ${escapeHtml(b.focus)}]</span>` : "";
  const meta = `
    <div class="meta">
      <span>id</span><b>${escapeHtml(b.id)}</b>
      <span>role</span><b>${escapeHtml(b.role)}${focusBadge}</b>
      <span>paper</span><b>${escapeHtml(b.paper || "(all)")}</b>
      <span>model</span><b style="color:#7fd1ff">${escapeHtml(b.model || "(none)")}</b>
      <span>status</span><b style="color:${b.status === "active" ? "#7fff8a" : "#999"}">${escapeHtml(b.status || "")}</b>
      <span>last tick</span><b>${escapeHtml(b.last_tick_at || "(never)")}</b>
      <span>tick count</span><b>${b.tick_count ?? 0}</b>
      <span>spawn count</span><b>${b.spawn_count ?? 0}</b>
      <span>open packets</span><b>${b.packets_open ?? 0}</b>
      <span>cost (24h)</span><b>$${(b.cost_usd_24h || 0).toFixed(3)}</b>
    </div>
  `;
  const goalHtml = b.goal
    ? `<details open><summary>goal</summary><pre class="prompt">${escapeHtml(b.goal)}</pre></details>` : "";
  const refl = (b.reflections || []).map(r =>
    `<li><code>${escapeHtml((r.ts || "").slice(0,16))}</code> [${escapeHtml(r.outcome || "")}] ${escapeHtml(r.body || "")}</li>`
  ).join("");
  const reflHtml = refl
    ? `<details open><summary>recent reflections (${b.reflections.length})</summary><ul class="brain-list">${refl}</ul></details>`
    : `<div class="hint">no reflections yet</div>`;
  const inbox = (b.inbox || []).map(m =>
    `<li><code>${escapeHtml((m.ts || "").slice(11,16))}</code> from <b>${escapeHtml(m.from_agent)}</b> [${escapeHtml(m.kind)}/${escapeHtml(m.priority)}]: ${escapeHtml(m.subject || "(no subj)")}</li>`
  ).join("");
  const inboxHtml = inbox
    ? `<details><summary>open inbox (${b.inbox.length})</summary><ul class="brain-list">${inbox}</ul></details>` : "";
  const emits = (b.recent_emits || []).map(m =>
    `<li><code>${escapeHtml((m.ts || "").slice(11,16))}</code> → <b>${escapeHtml(m.to_agent)}</b> [${escapeHtml(m.kind)}]: ${escapeHtml(m.subject || "")}</li>`
  ).join("");
  const emitsHtml = emits
    ? `<details><summary>recent sent (${b.recent_emits.length})</summary><ul class="brain-list">${emits}</ul></details>` : "";
  const askBtn = `<button class="ghost-btn" id="ask-brain" data-id="${escapeHtml(b.id)}" type="button" style="margin-top:10px">open chat scoped to this brain</button>`;
  panelBody().innerHTML = `
    <h2 style="display:flex;align-items:center;gap:10px">
      <img src="${logoSrc}" style="width:24px;height:24px" alt="">
      ${escapeHtml(b.id)}
    </h2>
    ${meta}
    ${askBtn}
    ${goalHtml}
    ${reflHtml}
    ${inboxHtml}
    ${emitsHtml}
  `;
  document.getElementById("ask-brain").addEventListener("click", e => {
    openChat(`brain:${e.currentTarget.dataset.id}`);
  });
}

// v3.6.2: hash of just the fields that justify a re-render. Re-rendering
// destroys open <details> + open .run blocks, so we skip the innerHTML
// rewrite when nothing the user can see has changed.
let _lastPacketRender = {pid: null, sig: null};
function _packetRenderSig(p, runs) {
  return [
    p.status, p.attempts, p.assigned_to, p.verify_by, p.is_gem, p.gem_tier,
    runs.length, runs.map(r => `${r.id}:${r.status}:${r.duration_sec || 0}`).join("|"),
  ].join("#");
}

async function showPacket(pid) {
  const res = await fetch(`/api/packet/${pid}`);
  if (!res.ok) {
    panelBody().innerHTML = `<div class="empty">error loading ${pid}</div>`;
    _lastPacketRender = {pid: null, sig: null};
    return;
  }
  const data = await res.json();
  const p = data.packet;
  const runs = data.runs || [];

  // Skip re-render if nothing visible changed since the last paint for this
  // packet. Preserves <details>open and .run.open state across the 5s tick.
  const sig = _packetRenderSig(p, runs);
  if (_lastPacketRender.pid === pid && _lastPacketRender.sig === sig) {
    return;
  }

  // Snapshot what's open NOW so we can restore after innerHTML wipe.
  const _body = panelBody();
  const _openRuns = new Set(
    Array.from(_body.querySelectorAll(".run.open")).map(el => el.dataset.runId)
  );
  const _openDetails = new Set(
    Array.from(_body.querySelectorAll("details[open] > summary")).map(el =>
      (el.textContent || "").trim()
    )
  );
  const _scrollTop = _body.scrollTop;
  const meta = `
    <div class="meta">
      <span>id</span><b>${escapeHtml(p.id)}</b>
      <span>paper</span><b>${escapeHtml(p.paper)}</b>
      <span>phase</span><b>${escapeHtml(p.phase || "_")}</b>
      <span>type</span><b>${escapeHtml(p.type)}</b>
      <span>status</span><b style="color:${STATUS_COLOR[p.status] || "#fff"}">${escapeHtml(p.status)}</b>
      <span>primary</span><b>${escapeHtml(p.assigned_to)}</b>
      <span>verify</span><b>${escapeHtml(p.verify_by || "(none)")}</b>
      <span>depends</span><b>${escapeHtml(p.depends_on || "(none)")}</b>
      <span>attempts</span><b>${p.attempts}</b>
    </div>
  `;
  const promptHtml = data.prompt_text
    ? `<details><summary>prompt</summary><pre class="prompt">${escapeHtml(data.prompt_text)}</pre></details>` : "";
  const runsHtml = runs.length
    ? `<div class="runs">${runs.map(renderRun).join("")}</div>`
    : `<div class="empty">no runs yet</div>`;
  const askBtn = `<button class="ghost-btn" id="ask-about-packet" data-pid="${escapeHtml(p.id)}" type="button" style="margin-top:10px">ask director about this packet</button>`;
  const isGem = !!p.is_gem;
  const tier = p.gem_tier || 1;
  const tierGlyph = GEM_TIER_GLYPH[tier] || "●";
  const tierColor = GEM_TIER_COLOR[tier] || "#cd7f32";
  const tierLabel = ["", "bronze", "silver", "gold", "diamond"][tier] || "bronze";
  const gemBtn = `<button class="ghost-btn" id="gem-toggle" data-pid="${escapeHtml(p.id)}" data-gem="${isGem ? 1 : 0}" type="button" style="margin-top:10px;margin-left:8px">${isGem ? `${tierGlyph} unpin (${tierLabel})` : "◆ pin as gem"}</button>`;
  const gemNote = isGem && p.gem_note ? `<div class="hint" style="margin-top:6px">gem note: <i>${escapeHtml(p.gem_note)}</i></div>` : "";
  panelBody().innerHTML = `<h2>${escapeHtml(p.title)}${isGem ? ` <span style="color:${tierColor}">${tierGlyph}</span>` : ''}</h2>${meta}${askBtn}${gemBtn}${gemNote}${promptHtml}${runsHtml}`;
  document.getElementById("ask-about-packet").addEventListener("click", e => {
    openChat(`packet:${e.currentTarget.dataset.pid}`);
  });
  document.getElementById("gem-toggle").addEventListener("click", async e => {
    const btn = e.currentTarget;
    const pid = btn.dataset.pid;
    const isCurrentlyGem = btn.dataset.gem === "1";
    if (isCurrentlyGem) {
      await unpinGem(pid);
    } else {
      const tierStr = prompt(
        "gem tier?\n  1 = ● bronze (notable)\n  2 = ◆ silver (important)\n  3 = ★ gold (breakthrough, 70-89)\n  4 = ✦ diamond (landmark, 90+)",
        "1");
      if (tierStr === null) return;
      const tier = Math.max(1, Math.min(4, parseInt(tierStr) || 1));
      const note = prompt("gem note (optional — what makes this important?)", "") || "";
      await pinGem(pid, note, tier);
    }
    showPacket(pid);
  });
  panelBody().querySelectorAll(".run").forEach(el => {
    // Restore open state from pre-render snapshot.
    if (_openRuns.has(el.dataset.runId)) {
      el.classList.add("open");
      // Preload body so user doesn't see flicker.
      const body = el.querySelector(".body");
      if (!body.dataset.loaded) {
        const rid = el.dataset.runId;
        fetch(`/api/finding/${rid}`).then(r => r.ok ? r.json() : null).then(d => {
          if (d) { body.innerHTML = d.html; body.dataset.loaded = "1"; }
        }).catch(() => {});
      }
    }
    el.querySelector(".head").addEventListener("click", async () => {
      el.classList.toggle("open");
      const body = el.querySelector(".body");
      if (el.classList.contains("open") && !body.dataset.loaded) {
        const rid = el.dataset.runId;
        const r = await fetch(`/api/finding/${rid}`);
        if (r.ok) { const d = await r.json(); body.innerHTML = d.html; }
        else body.innerHTML = "<i>finding not available</i>";
        body.dataset.loaded = "1";
      }
    });
  });
  // Restore <details> open state (prompt block, etc.) by matching summary text.
  panelBody().querySelectorAll("details > summary").forEach(s => {
    if (_openDetails.has((s.textContent || "").trim())) {
      s.parentElement.setAttribute("open", "");
    }
  });
  // Restore scroll position so the user doesn't lose their place.
  if (_scrollTop > 0) panelBody().scrollTop = _scrollTop;
  _lastPacketRender = {pid, sig};
}

function renderRun(r) {
  const prov = r.provider || "unknown";
  const color = PROVIDER_COLOR[prov] || "#444";
  const dur = r.duration_sec ? `${r.duration_sec}s` : "?";
  const statusColor = r.status === "success" ? "#7fb96b" : "#d76c80";
  return `
    <div class="run" data-run-id="${r.id}">
      <div class="head">
        <span class="badge" style="background:${color}">${logoOf(prov) || "?"}</span>
        <span class="role">${escapeHtml(r.role)}</span>
        <span class="target">${escapeHtml(prov)}:${escapeHtml(r.model)}</span>
        <span class="status" style="color:${statusColor}">${escapeHtml(r.status)}</span>
        <span class="dur">${dur}</span>
      </div>
      <div class="body"></div>
    </div>
  `;
}

// legend — single status-colored box per status (filled = checked)
function buildLegend() {
  const items = [
    { label: "pending",      status: "pending" },
    { label: "running",      status: "running" },
    { label: "primary done", status: "primary_done" },
    { label: "verifying",    status: "verifying" },
    { label: "verified",     status: "verified" },
    { label: "conflict",     status: "conflict" },
    { label: "failed",       status: "failed" },
  ];
  document.getElementById("legend").innerHTML = items.map(i => {
    const checked = currentFilter.statuses.has(i.status);
    const color = STATUS_COLOR[i.status];
    return `<button class="legend-btn ${checked ? 'checked' : ''}" data-status="${i.status}" type="button">
      <span class="status-box" style="border-color:${color}; background:${checked ? color : 'transparent'}"></span>${i.label}
    </button>`;
  }).join("");
}

function applyStatusFade() {
  if (!cy) return;
  cy.nodes().forEach(n => {
    if (n.data("kind")) return;
    const s = n.data("status");
    n.toggleClass("filtered-out", !currentFilter.statuses.has(s));
  });
  cy.edges().forEach(e => {
    const src = e.source(); const tgt = e.target();
    const sOk = !src.data("kind") ? currentFilter.statuses.has(src.data("status")) : true;
    const tOk = !tgt.data("kind") ? currentFilter.statuses.has(tgt.data("status")) : true;
    e.toggleClass("filtered-out", !(sOk && tOk));
  });
}

// canlılık layer: gentle pulse on thinking packets + dash flow on active edges.
// Both run on requestAnimationFrame, low-cost and easy on the eyes.
let _animFrame = null;
function startAnimLoop() {
  if (_animFrame) return;
  let t0 = performance.now();
  function tick(now) {
    if (!cy) { _animFrame = null; return; }
    const t = (now - t0) / 1000;
    // v3.6.1 (4 May, "packet bittiğinde sönsün, çalışanlar görünsün"):
    // running/verifying = strong pulse + bright. settled (verified/
    // conflict/failed) = dimmed (50% opacity) so attention naturally
    // flows to what's actively happening. Brain nodes always full.
    const pulseOp = 0.62 + 0.38 * (0.5 + 0.5 * Math.sin(t * 2.4));
    // v3.6.1 fast ping pulse for "just touched by worker" packets
    const pingOp = 0.55 + 0.45 * (0.5 + 0.5 * Math.sin(t * 6.0));
    // v3.6.2 perf: only iterate ACTIVELY animating nodes/edges. Static
    // states (pending/settled, idle edges) get their styles applied once
    // in applyGraph via _applyStaticPacketStyle / _applyStaticEdgeStyle.
    // Was: every frame walked all ~286 nodes + all edges with 3 style
    // writes each → ~50k writes/s causing visible UI lag.
    cy.batch(() => {
      // Selector union: only packets that pulse THIS frame. Settled/pending
      // get their static opacity from stylesheet selectors below.
      const animSel =
        '[kind = "packet"][?recently_touched],' +
        '[kind = "packet"][status = "running"],' +
        '[kind = "packet"][status = "verifying"],' +
        '[kind = "packet"][status = "primary_done"]';
      cy.nodes(animSel).forEach(n => {
        // v3.9.2 (6 May, Alperen "logolarda az titreşim"): keep
        // background-image-opacity STATIC (logo doesn't flicker). Only
        // border-opacity + node-opacity pulse. Eye still gets the
        // "running" cue via the border ring without logo jitter.
        if (n.data("recently_touched")) {
          n.style("border-opacity", pingOp);
          n.style("opacity", 1.0);
        } else {
          n.style("border-opacity", pulseOp);
          n.style("opacity", 1.0);
        }
      });
      // Edges: animate dash on fresh edges only. Bright-color override and
      // arrow shape are applied once on the msg_recent transition (see
      // _applyEdgeMsgRecentStyle in applyGraph). Stylesheet defaults at
      // line 1042+ provide the dim look for non-fresh edges.
      const off = (-t * 32) % 16;
      cy.edges('[?msg_recent]').forEach(e => {
        e.style("line-dash-offset", off);
      });
    });
    _animFrame = requestAnimationFrame(tick);
  }
  _animFrame = requestAnimationFrame(tick);
}

// refresh
async function refresh() {
  const tasks = [
    fetchGraph().then(applyGraph),
    fetchActivity().then(renderActivityBar).catch(() => {}),
  ];
  if (!document.getElementById("usage-popover").hidden) {
    tasks.push(fetchUsage().then(u => {
      renderRings(u); renderSparklines(u);
      applyPowerToTopbar(u.power); renderPowerTiles(u.power);
    }));
  }
  if (!document.getElementById("modes-popover").hidden) {
    tasks.push(renderHealth());
  }
  if (!document.getElementById("sections-popover").hidden) {
    tasks.push(renderSections());
  }
  await Promise.all(tasks);
  // v3.6.2: only auto-refresh PACKET panels (status flips matter). Brain
  // panel re-render destroys <details> open state ("open inbox" snaps shut
  // on every 5s tick). Brain data changes slowly — refetch happens on
  // explicit re-click via selectBrain instead.
  if (selected
      && !/^(?:master|director|critic|referee)(?:-[a-z]+)?::/.test(selected)) {
    showPacket(selected);
  }
}

// ============================================================================
// v3.9 (6 May): Multi-project tabs + new-project modal
// ============================================================================

let _activeProjectKey = null;   // null = all projects shown (default first load)

async function fetchProjects() {
  try {
    const r = await fetch("/api/projects");
    if (!r.ok) return [];
    const data = await r.json();
    return data.projects || [];
  } catch (e) {
    console.warn("[projects] fetch failed", e);
    return [];
  }
}

// v3.9.2 (6 May): project logo helper — short uppercase string per project
function _projectLogo(key) {
  if (key === "bsc") return "BSC";
  if (key === "mass-gap-1d") return "1+1";
  // generic: first 3 alphanumeric chars uppercased
  return (key || "?").replace(/[^a-zA-Z0-9]/g, "").slice(0, 3).toUpperCase();
}

function renderProjectsLanding(projects) {
  const root = document.getElementById("np-landing-cards");
  if (!root) return;
  root.innerHTML = "";
  for (const p of projects) {
    const card = document.createElement("div");
    card.className = "np-landing-card" + (p.status === "paused" ? " paused" : "");
    card.dataset.key = p.key;
    const logo = document.createElement("div");
    logo.className = "np-card-logo";
    logo.textContent = _projectLogo(p.key);
    const name = document.createElement("div");
    name.className = "np-card-name";
    name.textContent = p.name;
    const meta = document.createElement("div");
    meta.className = "np-card-meta";
    meta.textContent = `${p.n_directors} brain · ${p.n_active_packets} active · ${p.status}`;
    card.appendChild(logo);
    card.appendChild(name);
    card.appendChild(meta);
    card.addEventListener("click", () => {
      _activeProjectKey = p.key;
      hideLandingOverlay();
      applyProjectFilter();
      renderProjectTabs(projects);
    });
    root.appendChild(card);
  }
}

function showLandingOverlay() {
  const ov = document.getElementById("no-project-overlay");
  if (ov) ov.hidden = false;
  // hide everything in cytoscape so nothing renders behind
  if (cy) cy.batch(() => cy.elements().style("display", "none"));
}

function hideLandingOverlay() {
  const ov = document.getElementById("no-project-overlay");
  if (ov) ov.hidden = true;
}

function renderProjectTabs(projects) {
  // v3.9.1: render into projects-list popover (the old tab bar removed)
  const list = document.getElementById("projects-list");
  if (!list) return;
  list.innerHTML = "";
  // v3.9.2: NO auto-select first project — leave _activeProjectKey null until
  // user picks from landing overlay or projects popover.
  // (Old behavior auto-selected bsc on cold load; user wants explicit pick.)
  for (const p of projects) {
    const row = document.createElement("div");
    row.className = "project-row" + (p.key === _activeProjectKey ? " active" : "")
                    + (p.status === "paused" ? " paused" : "");
    row.dataset.key = p.key;
    row.title = p.prompt ? p.prompt.slice(0, 240) : "";
    const name = document.createElement("div");
    name.className = "pr-name";
    name.textContent = p.name;
    const meta = document.createElement("div");
    meta.className = "pr-meta";
    meta.textContent = `${p.n_directors}d · ${p.n_active_packets}p`;
    const toggle = document.createElement("button");
    toggle.className = "pr-toggle";
    toggle.type = "button";
    toggle.title = p.status === "active" ? "duraklat" : "başlat";
    toggle.textContent = p.status === "active" ? "⏸" : "▶";
    toggle.addEventListener("click", async (e) => {
      e.stopPropagation();
      const newStatus = p.status === "active" ? "paused" : "active";
      try {
        const r = await fetch(`/api/projects/${encodeURIComponent(p.key)}/toggle`,
          { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status: newStatus }) });
        if (r.ok) refreshProjectTabs();
      } catch (err) { console.warn("toggle failed", err); }
    });
    row.appendChild(name);
    row.appendChild(meta);
    row.appendChild(toggle);
    row.addEventListener("click", () => {
      _activeProjectKey = p.key;
      renderProjectTabs(projects);  // immediate visual highlight
      applyProjectFilter();
    });
    list.appendChild(row);
  }
}

async function refreshProjectTabs() {
  const projects = await fetchProjects();
  renderProjectTabs(projects);
  renderProjectsLanding(projects);
  if (_activeProjectKey) {
    hideLandingOverlay();
    applyProjectFilter();
  } else {
    showLandingOverlay();
  }
}

// v3.9.1 (6 May, Alperen "BSC seçersem sadece BSC"): hide all elements
// not in the active project. Workers + state.db stay shared in the
// background — this is purely a visual filter.
function applyProjectFilter() {
  if (!cy) return;
  // v3.9.2: no project selected → hide everything, show landing overlay
  if (!_activeProjectKey) {
    cy.batch(() => cy.elements().style("display", "none"));
    return;
  }
  const active = _activeProjectKey;
  cy.batch(() => {
    cy.nodes().forEach(n => {
      const proj = n.data("project_id");
      const k = n.data("kind");
      const id = n.data("id");
      let show = true;
      if (k === "project") {
        show = (id === `project::${active}`);
      } else if (proj) {
        show = (proj === active);
      } else {
        // node without project_id (legacy / unknown) — show under bsc
        show = (active === "bsc");
      }
      n.style("display", show ? "element" : "none");
    });
    cy.edges().forEach(e => {
      const sVis = e.source().style("display") !== "none";
      const tVis = e.target().style("display") !== "none";
      e.style("display", (sVis && tVis) ? "element" : "none");
    });
  });
  // v3.9.2 (6 May, Alperen "tam ekrana basmışım gibi"): aggressive fit.
  // Uses the same code path as the topbar fit-btn — fit visible packets
  // (not compound boxes) with tight padding + double-rAF for layout
  // settling, so the picked project fills the canvas like fullscreen.
  try {
    const visible = cy.elements(":visible");
    if (!visible.length) return;
    // First fit on visible elements (broad)
    cy.fit(visible, 60);
    // Then tighten to the actual brain/packet content of the active project
    const realNodes = cy.nodes().filter(n => {
      if (n.style("display") === "none") return false;
      const k = n.data("kind");
      return k === "packet" || k === "master" || k === "director" ||
             k === "critic" || k === "referee";
    });
    if (realNodes.length) {
      requestAnimationFrame(() => {
        try { cy.fit(realNodes, 50); }
        catch (e) {}
        requestAnimationFrame(() => {
          try { cy.fit(realNodes, 50); }
          catch (e) {}
        });
      });
    }
  } catch (e) { /* swallow */ }
}

function wireProjectsNewBtn() {
  // The "+ Yeni proje" button inside the projects popover. The popover
  // open/close itself is handled by the standard bindPopover() machinery
  // alongside sections / usage / modes — see DOMContentLoaded below.
  const newBtn = document.getElementById("np-new-btn");
  if (!newBtn) return;
  newBtn.addEventListener("click", () => {
    // close popover (uses existing helper)
    if (typeof closeAllPopovers === "function") closeAllPopovers();
    const modal = document.getElementById("new-project-modal");
    if (!modal) return;
    document.getElementById("np-key").value = "";
    document.getElementById("np-name").value = "";
    document.getElementById("np-prompt").value = "";
    const status = document.getElementById("np-status");
    status.textContent = ""; status.className = "np-status";
    modal.hidden = false;
    setTimeout(() => document.getElementById("np-key").focus(), 50);
  });
}

function wireNewProjectModal() {
  const modal = document.getElementById("new-project-modal");
  const closeBtn = document.getElementById("np-close");
  const cancelBtn = document.getElementById("np-cancel");
  const backdrop = document.getElementById("np-backdrop");
  const submitBtn = document.getElementById("np-submit");
  const keyInput = document.getElementById("np-key");
  const nameInput = document.getElementById("np-name");
  const promptInput = document.getElementById("np-prompt");
  const statusEl = document.getElementById("np-status");
  if (!modal) return;

  const close = () => { modal.hidden = true; };

  closeBtn.addEventListener("click", close);
  cancelBtn.addEventListener("click", close);
  backdrop.addEventListener("click", close);
  document.addEventListener("keydown", (e) => {
    if (!modal.hidden && e.key === "Escape") close();
  });

  // auto-fill name from key (until user manually types name)
  let nameTouched = false;
  nameInput.addEventListener("input", () => { nameTouched = true; });
  keyInput.addEventListener("input", () => {
    if (!nameTouched) {
      nameInput.value = keyInput.value
        .replace(/[-_]+/g, " ")
        .replace(/\b\w/g, c => c.toUpperCase());
    }
  });

  submitBtn.addEventListener("click", async () => {
    const key = keyInput.value.trim();
    const name = nameInput.value.trim() || key;
    const prompt = promptInput.value.trim();
    if (!key || !prompt) {
      statusEl.textContent = "key + prompt zorunlu";
      statusEl.className = "np-status error";
      return;
    }
    if (!/^[A-Za-z0-9_-]+$/.test(key)) {
      statusEl.textContent = "key sadece harf/sayı/-/_ olabilir";
      statusEl.className = "np-status error";
      return;
    }
    submitBtn.disabled = true;
    statusEl.textContent = "Project oluşturuluyor + master::" + key + " spawn'lanıyor…";
    statusEl.className = "np-status";
    try {
      const r = await fetch("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key, name, prompt }),
      });
      if (!r.ok) {
        const txt = await r.text();
        statusEl.textContent = "Hata: " + (txt || r.status);
        statusEl.className = "np-status error";
        submitBtn.disabled = false;
        return;
      }
      statusEl.textContent = "✓ '" + key + "' başlatıldı. Master plan packet pending — daemon birkaç dakika içinde işleyecek.";
      statusEl.className = "np-status success";
      _activeProjectKey = key;
      await refreshProjectTabs();
      setTimeout(() => { close(); submitBtn.disabled = false; }, 1400);
      // refresh graph after creating a new project so the new master node appears
      if (typeof refresh === "function") setTimeout(refresh, 800);
    } catch (e) {
      statusEl.textContent = "Network hatası: " + e.message;
      statusEl.className = "np-status error";
      submitBtn.disabled = false;
    }
  });
}

// ============================================================================
// wire-up
// ============================================================================
document.addEventListener("DOMContentLoaded", () => {
  // Refresh = clean slate. User explicitly asked for "refresh starts as
  // untangled". Drop saved positions so cose-bilkent runs on cold load.
  // Within-session drags still save (until next reload).
  try { localStorage.removeItem(POS_KEY); } catch (e) {}
  buildLegend();

  // v3.9.1: projects popover (open/close handled by bindPopover below)
  wireProjectsNewBtn();
  wireNewProjectModal();
  // v3.9.2: landing overlay's "+ yeni" button → opens the modal too
  const landingNew = document.getElementById("np-landing-new");
  if (landingNew) {
    landingNew.addEventListener("click", () => {
      const modal = document.getElementById("new-project-modal");
      if (!modal) return;
      document.getElementById("np-key").value = "";
      document.getElementById("np-name").value = "";
      document.getElementById("np-prompt").value = "";
      const status = document.getElementById("np-status");
      status.textContent = ""; status.className = "np-status";
      modal.hidden = false;
      setTimeout(() => document.getElementById("np-key").focus(), 50);
    });
  }
  refreshProjectTabs();   // pre-populate so popover is instant on open

  fetchUsage().then(u => {
    applyPowerToTopbar(u.power || "night");
    renderPowerTiles(u.power || "night");
  });
  renderChatRail();
  setInterval(renderChatRail, 30000);  // refresh rail every 30s

  // chat rail bubble click → open conversation; drag-to-dismiss → delete
  let dragData = null;
  let suppressNextClick = false;
  const rail = document.getElementById("chat-rail");

  rail.addEventListener("mousedown", e => {
    const bubble = e.target.closest(".chat-bubble");
    if (!bubble) return;
    e.preventDefault();
    dragData = {
      bubble,
      startX: e.clientX, startY: e.clientY,
      moved: false,
      scope: bubble.dataset.scope,
    };
  });

  document.addEventListener("mousemove", e => {
    if (!dragData) return;
    const dx = e.clientX - dragData.startX;
    const dy = e.clientY - dragData.startY;
    if (Math.abs(dx) > 5 || Math.abs(dy) > 5) dragData.moved = true;
    dragData.bubble.style.transform = `translate(${dx}px, ${dy}px)`;
    dragData.bubble.style.opacity = String(Math.max(0.25, 1 - Math.abs(dx) / 220));
  });

  document.addEventListener("mouseup", async e => {
    if (!dragData) return;
    const dx = e.clientX - dragData.startX;
    const bubble = dragData.bubble;
    const scope = dragData.scope;
    if (dragData.moved) {
      suppressNextClick = true;
      setTimeout(() => { suppressNextClick = false; }, 100);
    }
    if (dragData.moved && Math.abs(dx) > 90) {
      // Dismiss: fade out + delete conversation from DB
      bubble.style.transition = "opacity 0.32s ease, transform 0.32s ease";
      bubble.style.opacity = "0";
      bubble.style.transform = `translate(${dx > 0 ? 220 : -220}px, 0)`;
      try {
        const list = await fetch("/api/conversations").then(r => r.json());
        const c = list.find(x => x.scope === scope);
        if (c) await fetch(`/api/conversations/${c.id}`, {method: "DELETE"});
      } catch {}
      setTimeout(() => renderChatRail(), 360);
    } else {
      // Snap back
      bubble.style.transition = "transform 0.22s var(--spring), opacity 0.18s ease";
      bubble.style.transform = "";
      bubble.style.opacity = "";
      setTimeout(() => { bubble.style.transition = ""; }, 240);
    }
    dragData = null;
  });

  rail.addEventListener("click", e => {
    if (suppressNextClick) { e.stopPropagation(); return; }
    const b = e.target.closest(".chat-bubble");
    if (!b) return;
    openChat(b.dataset.scope);
  });

  document.getElementById("refresh").addEventListener("click", refresh);

  function bindPopover(btnId, onOpen) {
    document.getElementById(btnId).addEventListener("click", async e => {
      e.stopPropagation();
      const popoverId = btnId.replace("-btn", "-popover");
      const isClosed = document.getElementById(popoverId).hidden;
      closeAllPopovers();
      if (isClosed) {
        setPopover(popoverId, true);
        if (onOpen) await onOpen();
      }
    });
  }
  bindPopover("projects-btn", refreshProjectTabs);
  bindPopover("sections-btn", renderSections);
  bindPopover("usage-btn", async () => {
    const u = await fetchUsage();
    renderRings(u); renderSparklines(u);
    applyPowerToTopbar(u.power); renderPowerTiles(u.power);
  });
  bindPopover("modes-btn", async () => {
    renderPowerTiles(currentPower);
    await renderHealth();
  });
  bindPopover("reports-btn", renderReportsList);
  bindPopover("gems-btn", renderGems);
  bindPopover("legend-btn", () => { /* static markup, no fetch */ });

  // legend at bottom-left = multi-checkbox status filter (fade, not hide)
  document.getElementById("legend").addEventListener("click", e => {
    const btn = e.target.closest(".legend-btn");
    if (!btn) return;
    const status = btn.dataset.status;
    if (currentFilter.statuses.has(status)) {
      currentFilter.statuses.delete(status);
    } else {
      currentFilter.statuses.add(status);
    }
    buildLegend();
    applyStatusFade();
  });
  document.getElementById("section-chips").addEventListener("click", e => {
    const c = e.target.closest(".chip");
    if (!c) return;
    currentFilter.paper = c.dataset.paper || "";
    currentFilter.phase = c.dataset.phase || "";
    topologyFP = null;
    renderSections();
    refresh();
  });

  document.getElementById("profile-tiles").addEventListener("click", e => {
    const btn = e.target.closest(".tile");
    if (!btn) return;
    setPower(btn.dataset.value);
  });

  document.getElementById("dispatch-now-btn").addEventListener("click", async () => {
    const btn = document.getElementById("dispatch-now-btn");
    const orig = btn.textContent;
    btn.textContent = "starting…"; btn.disabled = true;
    try {
      await postDispatchNow();
      btn.textContent = "✓ started";
      setTimeout(async () => {
        btn.textContent = orig; btn.disabled = false;
        await renderHealth();
      }, 1500);
    } catch {
      btn.textContent = "✗ failed";
      setTimeout(() => { btn.textContent = orig; btn.disabled = false; }, 2000);
    }
  });

  document.getElementById("halt-btn").addEventListener("click", async () => {
    const btn = document.getElementById("halt-btn");
    if (!confirm("Stop dispatch service and reset all running packets to pending?")) return;
    const orig = btn.textContent;
    btn.textContent = "halting…"; btn.disabled = true;
    try {
      const r = await postHalt();
      btn.textContent = `✓ reset ${r.reset_count}`;
      await renderHealth();
      topologyFP = null;
      await refresh();
    } catch {
      btn.textContent = "✗ failed";
    }
    setTimeout(() => { btn.textContent = orig; btn.disabled = false; }, 2200);
  });

  // reports — click row opens panel; click ✉ tries SMTP send, falls back to mailto
  document.getElementById("reports-list").addEventListener("click", async e => {
    const mailBtn = e.target.closest(".report-mail");
    if (mailBtn) {
      e.stopPropagation();
      const id = parseInt(mailBtn.dataset.id, 10);
      const orig = mailBtn.textContent;
      mailBtn.textContent = "…"; mailBtn.disabled = true;
      try {
        const r = await fetchReport(id);
        await emailReport(mailBtn.dataset.scope, r.content, id);
      } finally {
        mailBtn.textContent = orig; mailBtn.disabled = false;
      }
      return;
    }
    const item = e.target.closest(".report-item");
    if (!item) return;
    showReport(parseInt(item.dataset.id, 10));
  });
  document.getElementById("generate-report-btn").addEventListener("click", async () => {
    const btn = document.getElementById("generate-report-btn");
    const orig = btn.textContent;
    btn.textContent = "generating…"; btn.disabled = true;
    try {
      await postGenerateReport();
      await renderReportsList();
      btn.textContent = "✓ generated";
    } catch {
      btn.textContent = "✗ failed";
    }
    setTimeout(() => { btn.textContent = orig; btn.disabled = false; }, 1500);
  });

  document.getElementById("report-close").addEventListener("click", closeReportPanel);

  // chat
  document.getElementById("chat-fab").addEventListener("click", e => {
    e.stopPropagation();
    const wrap = document.getElementById("chat-popover");
    if (wrap.classList.contains("open")) closeChat();
    else openChat();  // no scope = list view
  });
  document.getElementById("chat-close").addEventListener("click", closeChat);
  document.getElementById("chat-min").addEventListener("click", closeChat);
  document.getElementById("chat-back").addEventListener("click", showChatList);
  document.getElementById("chat-list").addEventListener("click", e => {
    const item = e.target.closest(".chat-list-item");
    if (!item) return;
    if (item.dataset.action === "new") {
      showChatThread("global");
    } else if (item.dataset.scope) {
      showChatThread(item.dataset.scope);
    }
  });

  // reports scope filter
  document.getElementById("reports-scope-chips").addEventListener("click", e => {
    const c = e.target.closest(".chip");
    if (!c) return;
    reportsScopeFilter = c.dataset.scope || "";
    document.querySelectorAll("#reports-scope-chips .chip").forEach(x => x.classList.remove("active"));
    c.classList.add("active");
    renderReportsList();
  });

  const chatInput = document.getElementById("chat-input");
  chatInput.addEventListener("input", () => {
    chatInput.style.height = "auto";
    chatInput.style.height = Math.min(120, chatInput.scrollHeight) + "px";
  });
  chatInput.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatMessage();
    }
  });
  document.getElementById("chat-form").addEventListener("submit", e => {
    e.preventDefault();
    sendChatMessage();
  });

  // close popovers when clicking outside
  document.addEventListener("click", e => {
    const triggers = ["projects-btn", "sections-btn", "usage-btn", "modes-btn", "reports-btn", "gems-btn", "legend-btn"];
    const popovers = ["projects-popover", "sections-popover", "usage-popover", "modes-popover", "reports-popover", "gems-popover", "legend-popover"];
    const insideAny =
      triggers.some(id => document.getElementById(id).contains(e.target)) ||
      popovers.some(id => document.getElementById(id).contains(e.target));
    if (!insideAny) closeAllPopovers();
  });

  document.getElementById("panel-close").addEventListener("click", closePanel);
  document.getElementById("fit-btn").addEventListener("click", e => {
    fitGraph({ reLayout: e.shiftKey });
  });
  document.getElementById("untangle-btn").addEventListener("click", () => {
    if (!cy) return;
    // Aggressive: clear saved positions, run cose-bilkent FRESH with strong
    // compound gravity so children pile tightly inside their parent
    // compound — fixes the "compound box is huge / label stuck at corner"
    // problem when children spread.
    try { localStorage.removeItem(POS_KEY); } catch (e) {}
    try {
      cy.layout({
        name: "cose-bilkent",
        animate: "end", animationDuration: 600,
        randomize: true,
        nodeDimensionsIncludeLabels: true,
        // v3.6.1 (4 May, "untangle dediğimde kümeler çakışıyor"):
        // synced with main-layout repulsion + boosted compound separation.
        idealEdgeLength: 110,
        edgeElasticity: 0.50,
        nestingFactor: 1.6,                    // paper compounds repel each other harder
        nodeRepulsion: 14000,
        gravity: 0.45,                          // looser global gravity → compounds drift apart
        gravityRange: 1.4,
        gravityCompound: 6.0,                   // children glue tight INSIDE their paper
        gravityRangeCompound: 0.8,
        tilingPaddingVertical: 30,
        tilingPaddingHorizontal: 30,
        tile: true,
        numIter: 3500,
        fit: true,
        padding: 40,
      }).run();
      // 2nd pass: tighten same-compound clusters but keep compound separation.
      setTimeout(() => {
        try {
          cy.layout({
            name: "cose-bilkent", animate: "end", animationDuration: 360,
            randomize: false, nodeDimensionsIncludeLabels: true,
            idealEdgeLength: 110, nodeRepulsion: 12000,
            gravityCompound: 7.0, gravityRangeCompound: 0.8,
            nestingFactor: 1.6, numIter: 1500, fit: true, padding: 40,
            tilingPaddingVertical: 28, tilingPaddingHorizontal: 28,
          }).run();
          cy.batch(() => {
            cy.edges('[kind = "message"]').forEach(e => {
              const s = e.source(), t = e.target();
              const sp = s.position(), tp = t.position();
              const mx = (sp.x + tp.x) / 2, my = (sp.y + tp.y) / 2;
              const cnt = e.data("msg_count") || 1;
              const pull = Math.min(0.10 + cnt * 0.03, 0.25);  // gentler — let compounds breathe
              if (!s.locked()) s.position({x: sp.x + (mx-sp.x)*pull, y: sp.y + (my-sp.y)*pull});
              if (!t.locked()) t.position({x: tp.x + (mx-tp.x)*pull, y: tp.y + (my-tp.y)*pull});
            });
          });
          // Spread + recenter ONCE (untangle is the explicit "re-tidy"
          // path; user accepts the brief blocking moment).
          setTimeout(() => {
            try {
              spreadNoOverlap({minGap: 16, maxIter: 10});
              recenterDirectors();
            } catch (e) {}
          }, 250);
        } catch (e) {}
      }, 700);
    } catch (err) {
      cy.layout({ name: "cose", animate: false, randomize: true,
                  idealEdgeLength: 80, nodeRepulsion: 6000, fit: true }).run();
    }
  });

  document.addEventListener("keydown", e => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.key === "Escape") {
      closePanel();
      closeReportPanel();
      closeChat();
      closeAllPopovers();
      cy && cy.elements().removeClass("highlighted");
    }
    if (e.key === "0") { e.preventDefault(); fitGraph(); }
  });

  let timer = null;
  const startAuto = () => { stopAuto(); timer = setInterval(refresh, 5000); };
  const stopAuto = () => { if (timer) clearInterval(timer); timer = null; };
  document.getElementById("auto-refresh").addEventListener("change", e => {
    if (e.target.checked) startAuto(); else stopAuto();
  });

  refresh();
  startAuto();
});
