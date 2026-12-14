const path = require('node:path');

require('dotenv').config({ path: path.join(__dirname, '.env'), quiet: true });

async function getYoutubeRankings() {
    const API_KEY = process.env.YOUTUBE_API_KEY;
    if (!API_KEY) {
        throw new Error('YOUTUBE_API_KEY가 설정되지 않았습니다.');
    }

    const url = new URL('https://www.googleapis.com/youtube/v3/videos');
    url.search = new URLSearchParams({
        part: 'snippet', chart: 'mostPopular', regionCode: 'kr', maxResults: '10', key: API_KEY,
    });
    const response = await fetch(url, { method: 'GET' });
    if (!response.ok) {
        throw new Error(`YouTube API 응답 오류: HTTP ${response.status}`);
    }

    const data = await response.json();
    if (!Array.isArray(data.items)) {
        throw new Error('YouTube API 응답의 items 형식이 올바르지 않습니다.');
    }

    return data.items.flatMap(item => item?.snippet?.tags || []);
}

module.exports = { getYoutubeRankings };
