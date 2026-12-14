require('dotenv').config();

const API_KEY = process.env.YOUTUBE_API_KEY;
const URL = `https://www.googleapis.com/youtube/v3/videos?part=snippet&chart=mostPopular&regionCode=kr&maxResults=10&key=${API_KEY}`;

export async function getYoutubeRankings() {
    if (!API_KEY) {
        throw new Error('YOUTUBE_API_KEY가 설정되지 않았습니다.');
    }

    const response = await fetch(URL, { method: 'GET' });
    if (!response.ok) {
        throw new Error(`YouTube API 응답 오류: HTTP ${response.status}`);
    }

    const data = await response.json();
    if (!Array.isArray(data.items)) {
        throw new Error('YouTube API 응답의 items 형식이 올바르지 않습니다.');
    }

    return data.items.flatMap(item => item.snippet.tags || []);
}

// async function Test() {
//     try {
//         console.log(await getYoutubeRankings());
//     } catch (error) {
//         console.error(error.message);
//         process.exitCode = 1;
//     }
// }
