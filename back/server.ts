import express from 'express';
import getNamuRankings from './namu-hot.js';
import { getYoutubeRankings } from './youtube-hot.js';

const app = express();
const PORT = process.env.PORT || 3000;


app.get('/todayQuestion', async (req, res) => {
  try {
    const [youtubeTags, namuTags] = await Promise.all([
      getYoutubeRankings(),
      getNamuRankings(),
    ]);

    console.log('YouTube Tags:', youtubeTags);
    console.log('Namu Wiki Words:', namuTags);

    res.json({
      youtubeTags,
      namuTags,
    });
  } catch (error) {
    console.error(error);
    res.status(502).json({
      error: error instanceof Error ? error.message : '랭킹 정보를 가져오지 못했습니다.',
    });
  }
});

app.listen(PORT, () => {
  console.log(`Server is running on port ${PORT}`);
});