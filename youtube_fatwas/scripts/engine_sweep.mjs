// Engine v5 profiles against the reviewed ground truth of the 100 fatwas (review/out). A finding counts as a hit when
// it overlaps a ground-truth quote's excerpt in the transcript; a finding overlapping no ground-truth quote is a false
// positive (the reviewers listed every quote, so this is a fair proxy). Also prints the words before each missed
// hadith, to check the cue lists.
//   node --max-old-space-size=3584 youtube_fatwas/scripts/engine_sweep.mjs [profile ...]
import { readFileSync, readdirSync } from "node:fs";
import { WahyEngineV5 } from "../../engine/src/v5.js";
import { tokenizeText, QuotationMatcherJS } from "../../engine/src/v3.js";

// Experiment switches (env CUEFIX): "a" = look for the cue past honorific words the span starts with;
// "b" = also accept spoken hadith cues missing from the lists. Monkeypatched here, the engine files are unchanged.
const CUEFIX = process.env.CUEFIX || "";
const HONORIFIC = new Set(["صلي", "الله", "عليه", "وسلم", "الصلاه", "والسلام"]);
const EXTRA_CUES = [["قول", "الرسول"], ["قول", "النبي"], ["بقول", "النبي"], ["بقول", "الرسول"], ["الرسول", "يقول"],
  ["النبي", "يقول"], ["في", "الحديث"], ["جاء", "في", "الحديث"], ["بحديث"], ["حديث"], ["الحديث"], ["ورد", "في", "الحديث"]];
const orig = QuotationMatcherJS.prototype._hasCitationCue;
QuotationMatcherJS.prototype._hasCitationCue = function (tN, tStart, type, tEnd = null) {
  if (orig.call(this, tN, tStart, type, tEnd)) return true;
  if (type !== "HADITH") return false;
  let s = tStart;
  if (CUEFIX.includes("a")) { while (s < tN.length && HONORIFIC.has(tN[s])) s++; if (s > tStart && orig.call(this, tN, s, type, tEnd)) return true; }
  if (CUEFIX.includes("b")) {
    for (let p = Math.max(0, tStart - 8); p < s; p++) for (const c of EXTRA_CUES) if (c.every((w, k) => tN[p + k] === w)) return true;
  }
  return false;
};
import { BUILTIN_ADHKAR_DATA } from "../../engine/src/shared.js";
// "c": an explicit attribution to the Prophet before the span is a STRONG cue, and a strongly cued hadith needs only
// 3 matched words / a run of 2 (the normal guard is 4 / 3)
const PROPHET = [["قول", "الرسول"], ["قول", "النبي"], ["بقول", "النبي"], ["بقول", "الرسول"], ["الرسول", "يقول"], ["النبي", "يقول"],
  ["رسول", "الله", "يقول"], ["قوله", "صلي"], ["النبي", "صلي"], ["الرسول", "صلي"], ["رسول", "الله", "صلي"]];
if (CUEFIX.includes("c")) {
  const P = WahyEngineV5.prototype;
  const origStrength = P._hadithCueStrength, origGuards = P._passesGuards;
  P._hadithCueStrength = function (tN, tStart, tEnd) {
    const r = origStrength.call(this, tN, tStart, tEnd);
    if (r) return r;
    let s = tStart; while (s < tN.length && HONORIFIC.has(tN[s])) s++;
    for (let p = Math.max(0, tStart - 8); p < s; p++) for (const c of PROPHET) if (c.every((w, k) => tN[p + k] === w)) return 2;
    return 0;
  };
  P._passesGuards = function (g, t, S, tokens, tN) {
    if (t.type === "HADITH" && g.cue === 2 && !t.unit.isOutsideCorpus) return t.matched >= 3 && t.exactRun >= 2 && t.content >= 2;
    return origGuards.call(this, g, t, S, tokens, tN);
  };
}

const ROOT = new URL("../../", import.meta.url).pathname;
const corpus = JSON.parse(readFileSync(ROOT + "data/corpus.json", "utf8"));
const ohd = JSON.parse(readFileSync(ROOT + "data/corpora/hadith_open_hadith_data.json", "utf8")).hadiths;
const fatwas = readFileSync(ROOT + "youtube_fatwas/data/fatwas.jsonl", "utf8").trim().split("\n").map((l) => JSON.parse(l));
const reviews = {};
for (const f of readdirSync(ROOT + "youtube_fatwas/review/out")) {
  for (const r of JSON.parse(readFileSync(ROOT + "youtube_fatwas/review/out/" + f, "utf8"))) reviews[r.video_id] = r;
}
const norm = (s) => tokenizeText(s).map((t) => t.norm);
const locate = (words, excerpt) => {               // best window of the excerpt's length, by shared words
  const ex = norm(excerpt);
  if (!ex.length) return null;
  let best = null;
  for (let i = 0; i + ex.length <= words.length; i++) {
    let hit = 0; for (let j = 0; j < ex.length; j++) if (words[i + j] === ex[j]) hit++;
    if (!best || hit > best.hit) best = { s: i, e: i + ex.length - 1, hit };
  }
  return best && best.hit / ex.length >= 0.5 ? best : null;
};
const kind = (t) => (t === "QURAN" ? "QURAN" : "HADITH");   // DHIKR/ADHKAR scored with hadith
const profiles = process.argv.slice(2).length ? process.argv.slice(2) : ["normal", "loose"];
const showCtx = profiles.length === 2 && profiles[0] === "normal";

for (const profile of profiles) {
  // BASELINE=1: the engine as it was before the cueAfterFree fix
  const params = { v5Profile: profile, ...(process.env.BASELINE ? { v5: { fix: { cueAfterFree: false } } } : {}) };
  const eng = new WahyEngineV5(corpus.ayat, ohd, params, BUILTIN_ADHKAR_DATA, []);
  const c = { QURAN: { tp: 0, fp: 0, fn: 0 }, HADITH: { tp: 0, fp: 0, fn: 0 } };
  const fps = [], misses = [];
  for (const fw of fatwas) {
    const rv = reviews[fw.video_id];
    if (!rv) continue;
    const words = norm(fw.transcript);
    const gts = rv.gt_quotes.map((q) => ({ q, at: locate(words, q.excerpt) })).filter((x) => x.at);
    const dets = eng.detect(fw.transcript).map((d) => {
      const tokS = d.tokenStart ?? d.tStart, tokE = d.tokenEnd ?? d.tEnd;
      return { d, s: tokS, e: tokE, type: kind(d.sourceType) };
    });
    const used = new Set();
    for (const g of gts) {
      const hit = dets.find((x) => x.s <= g.at.e + 1 && x.e >= g.at.s - 1);
      const k = kind(g.q.type);
      if (hit) { c[k].tp++; used.add(hit); } else { c[k].fn++; misses.push({ fw, g, words }); }
    }
    for (const x of dets) if (!used.has(x)) { c[x.type].fp++; fps.push(`${fw.video_id} ${x.type} ${x.d.displayRef}: ${words.slice(x.s, x.e + 1).join(" ")}`); }
  }
  const f = (k) => `${k}: tp ${c[k].tp} fp ${c[k].fp} fn ${c[k].fn}  P ${(c[k].tp / Math.max(1, c[k].tp + c[k].fp)).toFixed(2)} R ${(c[k].tp / Math.max(1, c[k].tp + c[k].fn)).toFixed(2)}`;
  console.log(`\n### profile ${profile} CUEFIX=${CUEFIX || "-"} ${process.env.BASELINE ? "BASELINE" : "with cueAfterFree"}\n${f("QURAN")}\n${f("HADITH")}`);
  console.log("false positives:\n  " + fps.join("\n  "));
  if (showCtx && profile === "normal") {
    console.log("missed hadith/dhikr, with the 6 words before:");
    for (const m of misses.filter((m) => kind(m.g.q.type) === "HADITH")) {
      console.log(`  ${m.fw.video_id}: [${m.words.slice(Math.max(0, m.g.at.s - 6), m.g.at.s).join(" ")}] ${m.words.slice(m.g.at.s, m.g.at.e + 1).join(" ")}`);
    }
  }
}
