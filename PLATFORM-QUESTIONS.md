# Fatwa Farm platform: questions for you (2026-12-01)

Start the app with `youtube_fatwas/platform/run.sh`, then open http://127.0.0.1:7870. Help is in
`youtube_fatwas/platform/README.md`. **Copy settings cell** works now with no decision from you: paste the cell into
your existing Kaggle notebook, which already has the `HF_TOKEN` secret.

You need to re-import the notebook into Kaggle **once**, because it changed to 2 cells (settings + runner). The
runner pulls the newest pipeline from GitHub every time, so after this you only ever paste a new first cell.

## 1. How should "Launch on Kaggle" get the Hugging Face token? (only matters for the Launch button)

Tested on your account: an API push runs on GPU T4 ×2 with internet. A GPU run waited ≈50 min in Kaggle's queue
before starting. **Kaggle's API cannot attach secrets.** It is also not verified whether a secret you attach once in
the UI stays attached when the platform pushes the next version.

- **A, recommended to try first.** Launch once from the app: it creates the kernel `tadqeeq-fatwa-farm`. That first
  run stops at once with "no token". Open the kernel on Kaggle → Edit → Add-ons → Secrets → tick `HF_TOKEN` → Save
  Version. Launch again from the app. If that run doesn't stop at once with "no token", the secret persists and
  Launch is one click from then on.
- **B, fully automatic, but your call.** The app stores your HF write token as `hf_token.txt` in a **private Kaggle
  dataset**, attached to every launch (the notebook already reads it). Downside: the token then sits in your Kaggle
  storage, not only in Kaggle's secret store. I have **not** built the button that creates that dataset. Tell me if
  you want it.

## 2. Two test notebooks on your Kaggle account

`tadqeeq-api-test` and `tadqeeq-api-test-cpu` are tiny private notebooks the research made. They used about 1 minute
of GPU. Delete them on Kaggle if you like; I didn't delete anything on your account.

## Not questions, just know

- Your laptop's HF login is **read-only**. For the app's write actions (create dataset, public/private, delete run,
  exclude a fatwa), paste a write token in **Settings**. It is saved to `~/.config/tadqeeq-platform/settings.json`
  (mode 600), never in the repo.
- al-Albani titles carry mid-title credits ("| الشيخ الألباني | الشريط 2"). Use the TITLE_STRIP box. The preview shows
  the result live.
- Slice length: 3 min fits every model, even for fast speakers. At 4 min, the fastest speakers' passages get cut by the
  embedder (shown amber).
