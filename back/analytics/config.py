"""Shared analytics constants. Keep model parameters here, not in ad-hoc scripts."""
from __future__ import annotations

# Storage / windows
TFIDF_WINDOW_DAYS = 30
DAILY_LOOKBACK_DAYS = 35
CLUSTER_WINDOW_HOURS = 72
CLUSTER_MIN_ARTICLES = 40

# Keyword terms
MIN_TERM_DOC_COUNT = 2       # store term_daily rows from this support
MIN_BURST_DOC_COUNT = 3      # do not call a term a burst below this
TFIDF_MIN_DF = 2          # corpus/vectorizer pruning for clustering
TFIDF_MAX_DF = 0.5
ARTICLE_KEYWORD_MIN_DF = 1  # keep singletons in per-article keywords
ARTICLE_KEYWORD_LIMIT = 10

# Burst detection
BASELINE_DAYS = 7
MIN_BASELINE_DAYS = 5
BURST_SMOOTHING = 1e-4
PERSISTENCE_THRESHOLD = 2.5

# Clustering
CLUSTER_DISTANCE_THRESHOLD = 0.65
CLUSTER_TITLE_WEIGHT = 4
CLUSTER_MIN_SHARED_TITLE_TERMS = 2
CLUSTER_GENERIC_TITLE_TERMS = frozenset({"역대", "최대", "최소"})
CLUSTER_MIN_SIZE = 3
TOPIC_MATCH_JACCARD = 0.45
TOPIC_TOP_TERMS = 8

# Korean morphology
NOUN_TAGS = frozenset({"NNG", "NNP", "SL"})
MIN_TERM_LENGTH = 2

STOPWORDS = frozenset({
    "관련", "대한", "통해", "위해", "이번", "오늘", "어제", "지난",
    "내년", "올해", "당시", "현재", "이날", "이후", "앞서", "때문",
    "가운데", "경우", "대해", "등등", "것으로", "밝혔다", "말했다",
    "했다", "한다", "있다", "없다", "된다", "됐다", "하는", "있는",
    "위한", "따른", "면서", "까지", "부터", "뉴스", "속보", "단독",
    "영상", "기자", "앵커", "종합", "인터뷰", "사진", "그래픽",
    "취재", "보도", "특파원", "연합뉴스", "앵커리포트", "자막뉴스",
    "오전", "오후", "오늘밤", "내일", "현지", "당국", "관계자",
    "기사", "내용", "사진", "화면", "자료", "제공", "출처",
    "저작권", "무단", "배포", "금지", "보도자료", "단신",
})

# Add domain words that Kiwi's default dictionary may split or miss.
USER_WORDS = [
    "국민의힘", "더불어민주당", "조국혁신당", "개혁신당", "진보당",
    "대통령실", "국무총리실", "금융위원회", "공정거래위원회",
    "한국은행", "금융감독원", "검찰청", "경찰청", "소방청",
    "행정안전부", "기획재정부", "외교부", "국방부", "통일부",
    "법무부", "산업통상자원부", "보건복지부", "교육부", "환경부",
    "국토교통부", "고용노동부", "여성가족부", "과학기술정보통신부",
    "코스피", "코스닥", "환율", "기준금리", "소비자물가",
    "총선", "대선", "탄핵", "국정감사", "예산안", "추경",
    "반도체", "인공지능", "플랫폼", "전세사기", "부동산",
]

# canonical -> variants. Applied after morphology, before counting.
SYNONYMS = {
    "미국": ["미합중국", "미"],
    "인공지능": ["AI", "에이아이"],
    "민주당": ["더불어민주당"],
    "국민의힘": [],
}

# SBS RSS category tags that are metadata, not topics.
BOILERPLATE_TAGS = frozenset({
    "SBS 뉴스", "SBS", "일반기사", "RSS", "속보", "단독",
})
