import express from 'express';
import { createTodayQuestionHandler } from './src/today-question.mjs';

const app = express();
const PORT = process.env.PORT || 3000;

app.get('/todayQuestion', createTodayQuestionHandler());

app.listen(PORT, () => {
  console.log(`Server is running on port ${PORT}`);
});
