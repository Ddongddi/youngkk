import path from "node:path";
import { fileURLToPath } from "node:url";

export const BACK_DIR = path.resolve(fileURLToPath(new URL("..", import.meta.url)));
export const DATA_DIR = process.env.SBS_DATA_DIR
  ? path.resolve(process.env.SBS_DATA_DIR)
  : path.join(BACK_DIR, "data");
export const DB_PATH = process.env.SBS_DB_PATH
  ? path.resolve(process.env.SBS_DB_PATH)
  : path.join(DATA_DIR, "sbs-trend.db");

export const REFRESH_INTERVAL_MINUTES = Number(process.env.SBS_REFRESH_MINUTES) || 15;
export const REFRESH_INTERVAL_MS = REFRESH_INTERVAL_MINUTES * 60 * 1000;
export const EXPECTED_FETCHES_PER_DAY = Math.floor((24 * 60) / REFRESH_INTERVAL_MINUTES);
export const REQUEST_TIMEOUT_MS = 15_000;
export const PORT = Number(process.env.PORT) || 4000;
export const REFRESH_TOKEN = process.env.REFRESH_TOKEN || "";
export const MIN_BURST_SCORE = 2.5;

export const RSS_SOURCES = [
  {
    id: "latest",
    name: "최신",
    kind: "latest",
    url: "https://news.sbs.co.kr/news/newsflashRssFeed.do?plink=RSSREADER"
  },
  {
    id: "politics",
    name: "정치",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01&plink=RSSREADER"
  },
  {
    id: "economy",
    name: "경제",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02&plink=RSSREADER"
  },
  {
    id: "society",
    name: "사회",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=03&plink=RSSREADER"
  },
  {
    id: "international",
    name: "국제",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=07&plink=RSSREADER"
  },
  {
    id: "culture",
    name: "생활·문화",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=08&plink=RSSREADER"
  },
  {
    id: "entertainment",
    name: "연예",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=14&plink=RSSREADER"
  },
  {
    id: "sports",
    name: "스포츠",
    kind: "section",
    url: "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=09&plink=RSSREADER"
  },
  {
    id: "yna",
    name: "연합뉴스 최신",
    kind: "latest",
    publisher: "yna",
    url: "https://www.yna.co.kr/rss/news.xml"
  }
];

export const RSS_SOURCE_IDS = RSS_SOURCES.map((source) => source.id);
export const SECTION_IDS = RSS_SOURCES.filter((source) => source.kind === "section").map((source) => source.id);
export const USER_AGENT = "SBS-News-Trend-Collector/1.0";
