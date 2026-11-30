// Engine v5 regressions from the YouTube fatwa review (youtube_fatwas/ENGINE_REVIEW.md). They need the real corpus and
// the Open Hadith Data source (git-ignored; ./run.sh fetches the corpus, the Corpora screen prepares OHD), because a
// near miss depends on the whole corpus's word weights. Without them the test is skipped and says so.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { beforeAll, describe, expect, test } from "vitest";
import { detect } from "./index.ts";
import type { Corpus, Word } from "./index.ts";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const CORPUS = path.join(ROOT, "data/corpus.json");
const OHD = path.join(ROOT, "data/corpora/hadith_open_hadith_data.json");
const ready = fs.existsSync(CORPUS) && fs.existsSync(OHD);
if (!ready) console.warn(`v5 fatwa regressions skipped: needs ${CORPUS} and ${OHD}`);

const words = (text: string): Word[] => text.split(/\s+/).filter(Boolean).map((word, i) => ({ word, start: i, end: i + 1 }));

describe.skipIf(!ready)("v5 on fatwa clips", () => {
  let corpus: Corpus;
  beforeAll(() => {
    const c = JSON.parse(fs.readFileSync(CORPUS, "utf8"));
    corpus = { ayat: c.ayat, hadiths: JSON.parse(fs.readFileSync(OHD, "utf8")).hadiths };
  });

  // 37klxebd1qI, Whisper's words. The hadith's text holds «صلى الله عليه وسلم», so the span started at «الله عليه وسلم»
  // and the cue window before it never held the whole «النبي صلى الله عليه وسلم»: no cue, 21.3 against a bar of 22.
  const clip = words("يقول فضيلة الشيخ وفقكم الله بقول النبي صلى الله عليه وسلم لا يحافظ على الوضوء إلا مؤمن " +
    "فلو أن هناك شخصا يتوضأ كل ساعة هل يدخل في هذا الحديث");
  const hadith = (fs: ReturnType<typeof detect>) => fs.filter((f) => f.sourceType === "HADITH");

  test("a cue that ends in an honorific counts although the span starts inside that honorific (cueAfterFree)", () => {
    const found = hadith(detect(clip, { corpus, engine: "v5" }));
    expect(found).toHaveLength(1);
    expect(found[0].displayRef).toBe("سنن ابن ماجه (277)");
    // the finding starts at «لا», after the honorific, as _trimParenthetical leaves it
    expect(clip[found[0].wordStartIdx as number].word).toBe("لا");
  }, 60_000);

  test("with the fix switched off, the hadith is missed (what the fix changes)", () => {
    expect(hadith(detect(clip, { corpus, engine: "v5", v5: { fix: { cueAfterFree: false } } }))).toEqual([]);
  }, 60_000);
});
