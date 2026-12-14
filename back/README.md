
# News Trend Backend

SBS와 연합뉴스의 RSS를 수집해 SQLite에 저장하고, 형태소 분석·TF-IDF·급상승 탐지·토픽 군집화 결과를 API로 제공하는 백엔드입니다.

## 구성

```text
RSS 9개 (SBS 8개, 연합뉴스 최신기사 1개)
  → Node collector (15분)
  → SQLite (data/sbs-trend.db)
  → Python analytics worker (형태소/TF-IDF/일별 집계/급상승/군집화)
  → Node Express API (읽기 전용 조회)
```

- Node: RSS 수집, SQLite 쓰기, API
- Python: Kiwi 형태소 분석, TF-IDF, 급상승 점수, TF-IDF 군집화
- SQLite: 두 프로세스가 공유하는 단일 파일 (WAL)

## 요구 사항

- Node.js 24 이상 (`node:sqlite` 내장 사용)
- Python 3.11 이상
- 인터넷 연결

## 설치

```bash
cd back
npm install
python -m venv .venv
# Windows
.venv\Scripts\python.exe -m pip install -r analytics/requirements.txt
# macOS/Linux
# .venv/bin/python -m pip install -r analytics/requirements.txt
```

## 초기화 및 실행

```bash
cd back

# 1) SQLite 스키마와 RSS 소스 생성
npm run init-db

# 2) 서버 실행 (수집기 포함, 기본 포트 4000)
npm start
# 개발 중 자동 재시작: npm run dev

# 3) 별도 터미널에서 분석 워커 실행
.venv\Scripts\python.exe analytics/worker.py --loop
# 또는 한 번만 전체 분석
.venv\Scripts\python.exe analytics/worker.py --once

# 형태소/키워드 설정을 바꾼 뒤 전체 재분석
.venv\Scripts\python.exe analytics/worker.py --once --reanalyze
```

`PORT` 환경변수로 API 포트를 바꿀 수 있습니다. 기본값은 `4000`입니다. 그 외 환경변수:

- `SBS_REFRESH_MINUTES` (기본 15): 수집 주기
- `SBS_DB_PATH` (기본 `data/sbs-trend.db`)
- `REFRESH_TOKEN`: `/api/refresh` 보호 토큰 (설정 시 `Authorization: Bearer ...` 필요)
- `YOUTUBE_API_KEY`: `/todayQuestion`의 YouTube 랭킹 조회에 사용합니다. 실행 환경이나 `back/.env`에 설정할 수 있습니다.

수동 수집:

```bash
npm run collect
```

## 분석 파이프라인

1. **수집**: RSS 9개를 15분마다 순차 수집합니다. `news_id`로 중복을 제거하고, 같은 매체에서 같은 제목으로 48시간 이내에 재발행된 기사는 `duplicate_of`로 표시합니다. 연합뉴스 기사 ID는 `yna:AKR…` 형식을 사용합니다.
2. **형태소 분석**: Kiwi로 제목/요약에서 명사(`NNG`, `NNP`, `SL`)를 추출합니다. 사용자 사전과 불용어, 동의어 정규화를 적용합니다.
3. **TF-IDF**: 최근 30일 corpus 기준 IDF를 계산하고 기사별 상위 10개 키워드를 저장합니다.
4. **일별 집계**: `article_daily`, `term_daily`, `coverage_daily`를 생성합니다.
5. **급상승**: 단어 등장 기사 비율을 이전 7일 중앙값/MAD와 비교합니다. 기준선이 부족하거나 커버리지가 불완전하면 점수를 내지 않습니다.
6. **군집화**: 최근 72시간 기사를 제목에 가중치를 준 TF-IDF와 완전 연결 계층 군집화로 묶습니다. 같은 군집의 기사 쌍은 제목 핵심어를 두 개 이상 공유해야 합니다. 기존 토픽과는 상위 단어의 Jaccard 유사도로 연결합니다.

## API

| Method | Path | 설명 |
| --- | --- | --- |
| GET | `/api/health` | DB 건수, 마지막 수집/분석, 커버리지 |
| GET | `/api/categories` | RSS 소스/섹션과 기사 수 |
| GET | `/api/news?category=all&limit=50&offset=0&q=` | 기사 목록 |
| GET | `/api/news/:newsId` | 기사 상세, 키워드, 소속 토픽 |
| GET | `/api/coverage?days=14` | 일별 수집 커버리지 |
| GET | `/api/keywords?date=YYYY-MM-DD&section=all&limit=30` | 일별 키워드/TF-IDF/급상승 점수 |
| GET | `/api/bursts?date=YYYY-MM-DD&section=all&limit=20` | 급상승 점수가 2.5 이상인 키워드 |
| GET | `/api/trends?days=7&section=all` | 일별 기사량, 성장률, 상위 키워드/토픽, 커버리지 |
| GET | `/api/topics` | 최신 군집/토픽과 대표 기사 |
| GET | `/todayQuestion` | 유튜브 인기 영상 태그(`youtubeTags`)와 나무위키 실시간 검색어(`namuTags`) |
| POST | `/api/refresh` | 수동 수집. `REFRESH_TOKEN`이 설정된 경우 Bearer/x-refresh-token 필요 |

`/api/news?category=yna`로 연합뉴스 최신기사를 조회할 수 있습니다. 이 피드는 매체 단위이며, 전체 키워드·트렌드·토픽 분석에 포함됩니다. 섹션별 분석에는 SBS 섹션 피드를 사용합니다.

### 커버리지와 성장률

RSS는 과거 전체를 주지 않습니다. 수집을 시작한 뒤 2~4주가 지나야 추세를 신뢰할 수 있습니다.

- 전체 급상승 기준선과 성장률은 SBS 및 연합뉴스의 최신기사 피드가 각각 예정된 횟수의 약 85% 이상 성공한 지난 날짜를 사용합니다. 실패하거나 기사가 비어 있는 응답은 성공 횟수에서 제외됩니다.
- 비교 가능한 날짜가 5일 미만이면 `/api/trends`의 `growth.growthRate`는 `null`입니다. `coverage.comparableDays`가 실제 비교에 사용 가능한 날짜 수입니다. 급상승은 최근 7일 중 비교 가능한 날이 5일 이상 필요합니다.
- 오늘 데이터는 `partial = 1`로 표시됩니다.

## SQLite

- 파일: `data/sbs-trend.db` (gitignore)
- `PRAGMA journal_mode=WAL`, `busy_timeout=5000`
- 주요 테이블:
  - 원본: `articles`, `article_sections`, `article_tags`, `feed_fetches`
  - 분석: `article_terms`, `term_stats`, `article_keywords`, `article_daily`, `term_daily`
  - 군집: `cluster_runs`, `topics`, `clusters`, `cluster_members`, `topic_daily`
  - 운영: `coverage_daily`, `pipeline_runs`, `schema_migrations`

스키마 원본은 `src/schema.sql`입니다.

## 운영 메모

- SQLite 파일은 로컬 디스크에 두세요. 네트워크 드라이브/동기화 폴더는 WAL 잠금이 깨질 수 있습니다.
- Node와 Python이 동시에 쓸 수 있으므로 트랜잭션을 짧게 유지합니다.
- 서버 인스턴스를 2개 이상 띄울 계획이면 SQLite 대신 PostgreSQL을 사용하세요.
- 백업은 `npm run backup`(SQLite `VACUUM INTO`)을 사용하세요. `data/backups/`에 저장됩니다.
- RSS 약관상 본문 전체 저장/재배포는 피합니다. 현재는 제목, 링크, 발행일, 섹션/태그와 RSS가 제공하는 짧은 요약(`description`)만 저장하고, 요약은 내부 형태소 분석에만 사용하며 API로 노출하지 않습니다. 서비스로 배포하기 전에 SBS RSS 이용 범위를 확인하세요.
- 연합뉴스는 RSS 이용 범위를 개인 용도와 비상업적 블로그로 안내합니다. 피드에는 AI 학습·활용 금지 문구도 있으므로 배포나 활용 전에 이용 범위를 확인하세요. [연합뉴스 RSS 안내](https://www.yna.co.kr/rss/index?site=footer_rss) · [최신기사 RSS](https://www.yna.co.kr/rss/news.xml)

## 테스트

```bash
cd back
npm run test:node
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## 알려진 한계

- 분석 대상은 SBS와 연합뉴스입니다. 연합뉴스 피드 추가 전의 전체 집계는 SBS 기사만 포함합니다.
- 피드가 제공하는 최신 기사 수는 제한적입니다. 장기 추세는 수집 이력이 필요합니다.
- 형태소 분석은 Kiwi 사전에 의존합니다. 신조어/인명은 사용자 사전 보강이 필요합니다.
- TF-IDF 군집화는 의미 임베딩보다 품질이 낮을 수 있습니다. 데이터가 쌓이면 KoSimCSE/HDBSCAN으로 교체할 수 있습니다.
