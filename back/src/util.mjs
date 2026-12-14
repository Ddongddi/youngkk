import crypto from "node:crypto";

const KST_OFFSET_MS = 9 * 60 * 60 * 1000;

const ENTITY_MAP = new Map([
  ["nbsp", " "],
  ["amp", "&"],
  ["quot", '"'],
  ["apos", "'"],
  ["lt", "<"],
  ["gt", ">"]
]);

export function decodeEntities(value) {
  return String(value)
    .replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCodePoint(Number.parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_, dec) => String.fromCodePoint(Number.parseInt(dec, 10)))
    .replace(/&([a-z]+);/gi, (match, name) => ENTITY_MAP.get(name.toLowerCase()) ?? match);
}

export function cleanText(value = "") {
  return decodeEntities(String(value))
    .replace(/<[^>]*>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function parseDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function kstDateKey(dateInput) {
  const date = dateInput instanceof Date ? dateInput : new Date(dateInput);
  if (Number.isNaN(date.getTime())) return null;
  return new Date(date.getTime() + KST_OFFSET_MS).toISOString().slice(0, 10);
}

export function nowIso() {
  return new Date().toISOString();
}

export function normalizeTitle(title = "") {
  return cleanText(title)
    .normalize("NFC")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function safeUrl(value, base = "https://news.sbs.co.kr") {
  try {
    return new URL(value, base).toString();
  } catch {
    return null;
  }
}

export function extractNewsId(guid, link) {
  for (const candidate of [guid, link]) {
    if (!candidate) continue;
    try {
      const url = new URL(candidate, "https://news.sbs.co.kr");
      const newsId = url.searchParams.get("news_id");
      if (newsId) return newsId;
      const match = url.pathname.match(/N\d{6,}/);
      if (match) return match[0];
    } catch {
      // fall through to hash
    }
  }
  return `H${hashNewsId(guid || link)}`;
}

export function extractYonhapNewsId(link) {
  const url = new URL(link);
  const match = url.pathname.match(/^\/view\/(AKR\d+)\/?$/i);
  const articleId = match ? match[1].toUpperCase() : `H${hashNewsId(url.origin + url.pathname)}`;
  return `yna:${articleId}`;
}

function hashNewsId(value) {
  return crypto.createHash("sha1").update(String(value || "")).digest("hex").slice(0, 16);
}

export function isUsefulTag(tag) {
  const value = cleanText(tag);
  if (!value || value.length < 2 || value.length > 40) return false;
  if (value.includes("@")) return false;
  if (/^[A-Z_]+$/.test(value)) return false;
  if (/기자$/.test(value)) return false;
  if (["SBS 뉴스", "일반기사", "SBS", "RSS"].includes(value)) return false;
  return true;
}
