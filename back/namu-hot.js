'use strict';

const http2 = require('node:http2');
const zlib = require('node:zlib');

const REQUEST_TIMEOUT_MS = 15000;

// 실검 API 요청을 브라우저(Chrome) 요청처럼 보이게 하는 공통 헤더.
// HTTP/2 헤더 이름은 소문자여야 한다.
const BROWSER_HEADERS = {
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36',
    'accept-language': 'ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7',
    referer: 'https://namu.wiki/',
    'sec-fetch-site': 'same-origin',
    'sec-fetch-mode': 'cors',
    'sec-fetch-dest': 'empty',
    'sec-ch-ua': '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
};

// Cloudflare가 Node 기본 HTTP/1.1(fetch) 요청을 403으로 막아서
// 브라우저처럼 HTTP/2로 요청한다. :authority/:scheme도 직접 넣어야 통과한다.
function requestWithBrowserHeaders(url, extraHeaders) {
    return new Promise((resolve, reject) => {
        const target = new URL(url);
        const client = http2.connect(target.origin);
        let settled = false;
        let timer;

        function finish(callback, value) {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            client.close();
            callback(value);
        }

        timer = setTimeout(() => {
            finish(reject, new Error(`실검 요청 시간 초과: ${url}`));
        }, REQUEST_TIMEOUT_MS);
        client.on('error', error => finish(reject, error));

        const request = client.request({
            ':method': 'GET',
            ':path': target.pathname + target.search,
            ':authority': target.host,
            ':scheme': 'https',
            ...BROWSER_HEADERS,
            ...extraHeaders,
        });
        let status = 0;
        const chunks = [];
        request.on('response', headers => {
            status = headers[':status'];
        });
        request.on('data', chunk => chunks.push(chunk));
        request.on('error', error => finish(reject, error));
        request.on('end', () => finish(resolve, { status, body: Buffer.concat(chunks) }));
        request.end();
    });
}

// 웹 실검 응답 복원용 초기 상태.
// URL, X-Chika, 상태 배열, 메시지 필드 번호는 해당 웹 버전에 의존한다.
const NAMU_WEB_CIPHER_STATE = [
    118, 197, 62, 97, 106, 207, 230, 10, 19, 69, 212, 144, 109, 2, 55, 213,
    131, 68, 141, 30, 61, 18, 200, 9, 195, 23, 67, 96, 36, 45, 127, 6,
    77, 34, 203, 110, 13, 56, 86, 28, 226, 89, 42, 78, 235, 73, 5, 188,
    163, 161, 236, 85, 204, 167, 171, 123, 233, 101, 139, 255, 98, 205, 52, 196,
    58, 44, 227, 51, 70, 79, 214, 242, 138, 49, 125, 143, 41, 72, 159, 116,
    179, 25, 254, 100, 224, 111, 137, 249, 128, 158, 32, 130, 112, 154, 252, 64,
    29, 75, 136, 16, 80, 1, 208, 105, 180, 102, 156, 245, 201, 12, 59, 48,
    217, 31, 152, 122, 27, 43, 22, 174, 186, 199, 121, 47, 74, 151, 133, 175,
    82, 237, 120, 250, 60, 169, 168, 129, 63, 187, 26, 46, 185, 240, 107, 91,
    206, 40, 87, 7, 103, 53, 104, 225, 132, 11, 50, 92, 38, 37, 147, 176,
    126, 8, 165, 238, 142, 190, 164, 216, 244, 183, 234, 194, 119, 17, 191, 198,
    88, 15, 209, 76, 149, 193, 4, 223, 148, 124, 231, 108, 33, 162, 251, 221,
    215, 90, 21, 157, 39, 210, 246, 232, 99, 192, 115, 113, 65, 153, 222, 248,
    95, 0, 219, 114, 189, 146, 181, 211, 218, 71, 172, 84, 177, 93, 253, 66,
    241, 134, 20, 166, 173, 239, 57, 83, 24, 117, 94, 54, 150, 3, 145, 81,
    35, 170, 135, 155, 247, 178, 243, 182, 160, 228, 14, 202, 229, 184, 220, 140,
];

function decryptWebRankingBytes(encrypted) {
    const bytes = new Uint8Array(encrypted).slice();
    const state = Uint8Array.from(NAMU_WEB_CIPHER_STATE);
    let i = 0;
    let j = 0;
    for (let offset = 0; offset < bytes.length; offset++) {
        i = (i + 1) & 255;
        j = (j + state[i]) & 255;
        [state[i], state[j]] = [state[j], state[i]];
        bytes[offset] ^= state[(state[i] + state[j]) & 255];
    }
    return bytes;
}

// HAR에서 확인한 바이너리 메시지의 길이 지정 필드를 읽는다.
function readWebRankingField(bytes, wantedField) {
    let offset = 0;
    function readVarint() {
        let value = 0;
        for (let shift = 0; shift < 70; shift += 7) {
            if (offset >= bytes.length) {
                throw new Error('웹 실검 메시지가 잘렸습니다.');
            }
            const byte = bytes[offset++];
            value += (byte & 127) * 2 ** shift;
            if (!Number.isSafeInteger(value)) {
                throw new Error('웹 실검 메시지 정수 범위 오류');
            }
            if (!(byte & 128)) return value;
        }
        throw new Error('웹 실검 메시지 varint 형식 오류');
    }

    while (offset < bytes.length) {
        const tag = readVarint();
        const field = Math.floor(tag / 8);
        const wire = tag & 7;
        if (field === 0) throw new Error('웹 실검 메시지 필드 번호 오류');
        if (wire === 0) {
            readVarint();
        } else if (wire === 1 || wire === 5) {
            offset += wire === 1 ? 8 : 4;
        } else if (wire === 2) {
            const size = readVarint();
            if (size > bytes.length - offset) {
                throw new Error('웹 실검 메시지 필드가 잘렸습니다.');
            }
            const value = bytes.subarray(offset, offset + size);
            offset += size;
            if (field === wantedField) return value;
        } else {
            throw new Error(`지원하지 않는 웹 실검 wire 형식: ${wire}`);
        }
        if (offset > bytes.length) throw new Error('웹 실검 메시지가 잘렸습니다.');
    }
    throw new Error(`웹 실검 메시지 필드를 찾을 수 없습니다: ${wantedField}`);
}

function decodeWebRankings(encrypted) {
    const decrypted = decryptWebRankingBytes(encrypted);
    const message = new Uint8Array(zlib.inflateSync(decrypted));
    const envelope = readWebRankingField(message, 20937816);
    const jsonBytes = readWebRankingField(envelope, 32511857);
    const keywords = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(jsonBytes));
    if (!Array.isArray(keywords) ||
        !keywords.every(word => typeof word === 'string' && word.trim())) {
        throw new Error('웹 실검 검색어 배열 형식 오류');
    }
    return keywords.map(word => word.trim());
}

async function fetchAppRankings() {
    const { status, body } = await requestWithBrowserHeaders(
        'https://namu.wiki/app-api/ranking',
        { accept: 'application/json' }
    );
    if (status < 200 || status >= 300) {
        throw new Error(`실시간 검색어 앱 API 응답 오류: HTTP ${status}`);
    }
    const data = JSON.parse(body.toString('utf8'));
    if (!data || !Array.isArray(data.keywords) ||
        !data.keywords.every(item => item && typeof item.keyword === 'string' && item.keyword.trim())) {
        throw new Error('실시간 검색어 앱 API 응답의 keywords 형식이 올바르지 않습니다.');
    }
    return data.keywords.map(item => item.keyword.trim());
}

async function fetchWebRankings() {
    const { status, body } = await requestWithBrowserHeaders(
        'https://namu.wiki/i/pMrAS_dc6i2PS3rfE7OrSiONeJcanGgSP2u4ccIQ',
        { accept: '*/*', 'x-chika': 'cae232def3d5d1fd0' }
    );
    if (status < 200 || status >= 300) {
        throw new Error(`실시간 검색어 웹 API 응답 오류: HTTP ${status}`);
    }
    return decodeWebRankings(body);
}

async function fetchNamuRankings() {
    try {
        return await fetchAppRankings();
    } catch (appError) {
        console.warn('실검 앱 API 실패, 웹 API로 재시도:', appError.message);
        try {
            return await fetchWebRankings();
        } catch (webError) {
            throw new AggregateError(
                [appError, webError],
                `실검 요청 실패 — 앱: ${appError.message}; 웹: ${webError.message}`
            );
        }
    }
}

if (require.main === module) {
    fetchNamuRankings()
        .then(keywords => {
            keywords.forEach((keyword, index) => {
                console.log(`${index + 1}. ${keyword}`);
            });
        })
        .catch(error => {
            console.error(error);
            process.exitCode = 1;
        });
}

module.exports = {
    fetchNamuRankings,
    fetchAppRankings,
    fetchWebRankings,
    decodeWebRankings,
};
