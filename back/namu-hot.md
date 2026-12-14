# namu-hot.js

나무위키 실시간 검색어를 가져오는 Node.js 스크립트입니다.

## 실행

```sh
node back/namu-hot.js
```

출력 예시:

```
1. 실버 팰리스
2. 무타구치 렌야
...
10. 둠스데이
```

키워드 배열만 필요하면 모듈로 쓸 수 있습니다.

```js
const { fetchNamuRankings } = require('./namu-hot');

const keywords = await fetchNamuRankings(); // string[]
```

## 요청 경로

1. **앱 API (1순위)** — `GET https://namu.wiki/app-api/ranking`
   JSON `{ keywords: [{ keyword, image }] }`을 반환합니다.
2. **웹 API (폴백)** — `GET https://namu.wiki/i/<token>`
   앱 API가 실패하면 사용합니다. 응답은 암호화된 바이너리라서 아래 과정으로 복원합니다.
   - `NAMU_WEB_CIPHER_STATE` 기반 XOR 스트림 복호화
   - `zlib.inflateSync` 압축 해제
   - 길이 지정 필드에서 메시지 추출 (필드 번호 `20937816`, `32511857`)
   - 검색어 JSON 배열 파싱

두 경로가 모두 실패하면 `AggregateError`로 각 원인을 함께 던집니다.

## 브라우저처럼 요청하는 이유

나무위키 앞단의 Cloudflare가 Node 기본 `fetch`(HTTP/1.1) 요청을 **403**으로 막는 것을 확인했습니다.
브라우저 헤더만 붙여도 HTTP/1.1에서는 통과하지 못했고, 아래 조합으로 통과했습니다.

- Chrome 헤더: `user-agent`, `accept-language`, `referer`, `sec-fetch-*`, `sec-ch-ua*`
- HTTP/2 (`node:http2`) 사용
- HTTP/2 의사 헤더 `:authority`, `:scheme`을 직접 지정
- 헤더 이름은 소문자 (HTTP/2 규칙)

이 처리는 `requestWithBrowserHeaders()` 한 곳에 모아 두었습니다.
헤더 값은 `BROWSER_HEADERS`에서 수정합니다.

> 확인 결과, 같은 브라우저 헤더라도 `fetch`(HTTP/1.1)는 403이었고 HTTP/2는 200이었습니다.
> 의사 헤더 `:authority`, `:scheme`을 빼면 HTTP/2에서도 403이 났습니다. `fetch`로 되돌리면 다시 차단될 수 있습니다.

## 유지보수 메모

웹 API는 사이트 버전에 의존합니다. 아래 값이 바뀌면 웹 API 폴백이 깨집니다.

- 요청 URL과 `X-Chika` 헤더 값
- `NAMU_WEB_CIPHER_STATE` 배열
- 메시지 필드 번호 (`readWebRankingField` 호출부)

웹 API가 **400**을 반환하면 저장된 URL/토큰이 만료됐을 수 있습니다. 브라우저 개발자 도구의 네트워크 탭(HAR)에서
최신 요청을 확인해 값을 갱신하세요. 앱 API가 1순위라서 웹 API가 만료되어도 실검 수집은 계속 동작합니다.

타임아웃은 `REQUEST_TIMEOUT_MS`(15초)로 고정되어 있습니다.

## 내보내는 함수

| 함수 | 설명 |
| --- | --- |
| `fetchNamuRankings()` | 앱 API → 웹 API 순서로 시도해 검색어 배열을 반환 |
| `fetchAppRankings()` | 앱 API만 호출 |
| `fetchWebRankings()` | 웹 API만 호출해 복호화까지 수행 |
| `decodeWebRankings(buffer)` | 암호화된 웹 API 응답을 검색어 배열로 변환 |
