import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import namu from "../namu-hot.js";
import youtube from "../youtube-hot.js";
import { BACK_DIR } from "./config.mjs";

const SCRIPT_PATH = path.join(BACK_DIR, "analytics", "today_question.py");
const PYTHON_CANDIDATES = [
  path.join(BACK_DIR, ".venv", "Scripts", "python.exe"),
  path.join(BACK_DIR, ".venv", "bin", "python")
];

function runPython(payload) {
  const python = process.env.PYTHON || PYTHON_CANDIDATES.find(fs.existsSync) || "python";
  return new Promise((resolve, reject) => {
    const child = spawn(python, [SCRIPT_PATH], { cwd: BACK_DIR, windowsHide: true });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8").on("data", chunk => { stdout += chunk; });
    child.stderr.setEncoding("utf8").on("data", chunk => { stderr += chunk; });
    child.once("error", reject);
    child.once("close", code => {
      if (code !== 0) return reject(new Error(stderr.trim() || `Python exited with code ${code}`));
      try { resolve(JSON.parse(stdout)); }
      catch (error) { reject(new Error(`Python returned invalid JSON: ${error.message}`)); }
    });
    child.stdin.end(JSON.stringify(payload));
  });
}

export function createTodayQuestionHandler({
  getNamuRankings = namu.fetchNamuRankings,
  getYoutubeRankings = youtube.getYoutubeRankings
} = {}) {
  return async (req, res) => {
    try {
      const [youtubeTags, namuTags] = await Promise.all([
        getYoutubeRankings(),
        getNamuRankings()
      ]);
      const response = { youtubeTags, namuTags };
      if (req.query?.grouped === "1") {
        response.keywordGroups = await runPython({ youtubeTags, namuTags });
      }
      res.json(response);
    } catch (error) {
      res.status(502).json({
        error: error instanceof Error ? error.message : "랭킹 정보를 가져오지 못했습니다."
      });
    }
  };
}
