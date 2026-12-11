// Why did engine v5 miss these hadiths? For each case: (1) is the phrase in the hadith corpus at all (normalised,
// contiguous), (2) which HADITH candidate groups v5 built around the spoken words, with score vs threshold.
//   node --max-old-space-size=3584 youtube_fatwas/scripts/engine_diag.mjs
import { readFileSync } from "node:fs";
import { WahyEngineV5 } from "../../engine/src/v5.js";
import { normalizeArabic, tokenizeText } from "../../engine/src/v3.js";
import { BUILTIN_ADHKAR_DATA } from "../../engine/src/shared.js";

const ROOT = new URL("../../", import.meta.url).pathname;
const corpus = JSON.parse(readFileSync(ROOT + "data/corpus.json", "utf8"));
const ohd = JSON.parse(readFileSync(ROOT + "data/corpora/hadith_open_hadith_data.json", "utf8")).hadiths;
const fatwas = Object.fromEntries(readFileSync(ROOT + "youtube_fatwas/data/fatwas.jsonl", "utf8").trim().split("\n")
  .map((l) => JSON.parse(l)).map((r) => [r.video_id, r]));

// [video, the words as spoken, a canonical key phrase to look for in the corpus]
const CASES = JSON.parse(readFileSync(new URL("./engine_diag_cases.json", import.meta.url), "utf8"));

const norm = (s) => tokenizeText(s).map((t) => t.norm);
const ohdNorm = ohd.map((h) => ({ h, n: " " + norm(h.matn || h.t).join(" ") + " " }));
const builtinNorm = corpus.hadiths.map((h) => ({ h, n: " " + norm(h.t).join(" ") + " " }));
const find = (list, phrase) => {
  const p = " " + norm(phrase).join(" ") + " ";
  return list.filter((x) => x.n.includes(p)).map((x) => x.h.ref || x.h.id);
};

const t0 = Date.now();
const eng = new WahyEngineV5(corpus.ayat, ohd, { v5Profile: "normal" }, BUILTIN_ADHKAR_DATA, []);
console.log(`engine built in ${((Date.now() - t0) / 1000).toFixed(1)}s; OHD hadiths ${ohd.length}, built-in ${corpus.hadiths.length}\n`);

for (const c of CASES) {
  const fw = fatwas[c.video];
  console.log(`=== ${c.video}  «${c.spoken}»`);
  for (const k of c.keys) {
    const inOhd = find(ohdNorm, k), inBuiltin = find(builtinNorm, k);
    console.log(`  corpus «${k}»: OHD ${inOhd.length ? inOhd.slice(0, 3).join(" | ") : "—"} ; built-in ${inBuiltin.length ? inBuiltin.slice(0, 2).join(" | ") : "—"}`);
  }
  const words = norm(fw.transcript);
  const sp = norm(c.spoken);
  let at = -1;
  for (let i = 0; i + sp.length <= words.length && at < 0; i++) if (sp.every((w, j) => words[i + j] === w)) at = i;
  eng.detect(fw.transcript);
  const groups = (eng.lastGroups || []).filter((g) => g.top.type === "HADITH" || g.top.type === "ADHKAR");
  const near = groups.filter((g) => at < 0 || (g.top.tEnd >= at - 3 && g.top.tStart <= at + sp.length + 3));
  if (!near.length) console.log(`  v5: no hadith candidate group near the quote (word ${at}) — never seeded or below seed mass`);
  for (const g of near.slice(0, 4)) {
    const e = g.ev, t = e.t0;
    console.log(`  v5 group: ${t.unit.displayRef} S=${e.S.toFixed(1)} cand=${e.th.cand} ver=${e.th.ver} pass=${e.pass} ` +
      `matched=${t.matched} cov=${(t.coverage ?? 0).toFixed(2)} run=${t.exactRun} cue=${g.cue} span=${t.tStart}-${t.tEnd}`);
  }
  console.log();
}
