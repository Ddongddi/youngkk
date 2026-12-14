import test from "node:test";
import assert from "node:assert/strict";
import { cleanText, extractNewsId, kstDateKey, normalizeTitle } from "../src/util.mjs";

test("cleanText strips tags and decodes entities", () => {
  assert.equal(cleanText("<b>속보</b> &#9650; &amp; &#x27;인용&#x27;"), "속보 ▲ & '인용'");
});

test("extractNewsId prefers news_id query", () => {
  assert.equal(
    extractNewsId(
      "https://news.sbs.co.kr/news/endPage.do?news_id=N1008892018",
      "https://news.sbs.co.kr/news/endPage.do?news_id=N1008892018&plink=RSSLINK"
    ),
    "N1008892018"
  );
  assert.match(extractNewsId("", "https://example.com/a"), /^H[0-9a-f]{16}$/);
});

test("kstDateKey crosses the UTC day boundary", () => {
  assert.equal(kstDateKey(new Date("2026-12-13T15:30:00Z")), "2026-12-14");
  assert.equal(kstDateKey(new Date("2026-12-13T14:30:00Z")), "2026-12-13");
});

test("normalizeTitle keeps letters and numbers only", () => {
  assert.equal(normalizeTitle("[속보] '테스트' 1위!"), "속보 테스트 1위");
});
