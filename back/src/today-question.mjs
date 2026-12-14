import namu from "../namu-hot.js";
import youtube from "../youtube-hot.js";

export function createTodayQuestionHandler({
  getNamuRankings = namu.fetchNamuRankings,
  getYoutubeRankings = youtube.getYoutubeRankings
} = {}) {
  return async (_req, res) => {
    try {
      const [youtubeTags, namuTags] = await Promise.all([
        getYoutubeRankings(),
        getNamuRankings()
      ]);
      res.json({ youtubeTags, namuTags });
    } catch (error) {
      res.status(502).json({
        error: error instanceof Error ? error.message : "랭킹 정보를 가져오지 못했습니다."
      });
    }
  };
}
