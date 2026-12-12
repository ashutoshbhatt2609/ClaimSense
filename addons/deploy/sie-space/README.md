---
title: ClaimSense SIE
emoji: 🔎
colorFrom: indigo
colorTo: green
sdk: docker
app_port: 8080
pinned: false
---

# SIE for ClaimSense

Runs [SIE (Superlinked Inference Engine)](https://github.com/superlinked/sie) on a free CPU Space. ClaimSense
calls it for embeddings and reranking. Answers are still written by Gemini.

## Set up (about 10 minutes)

1. On huggingface.co: **New Space**, SDK **Docker**, template **Blank**, hardware **CPU basic (free)**,
   visibility **Private**.
2. Upload this folder's `Dockerfile` and `README.md` (Files → Add file → Upload files), or push them with git.
3. Wait for **Running**. The first start downloads the image and both models, which takes a few minutes.
4. Your Space's address is `https://<your-username>-<space-name>.hf.space`. Check `/readyz` with your token:
   ```
   curl -H "Authorization: Bearer <your HF token>" https://<your-username>-<space-name>.hf.space/readyz
   ```
   It should answer `ok`.
5. Create a **read** token at huggingface.co → Settings → Access Tokens.
6. In ClaimSense (`.env` on your computer, or Render's Environment tab), set:
   ```
   SIE_URL=https://<your-username>-<space-name>.hf.space
   SIE_API_KEY=<your HF read token>
   ```

## Good to know

- A free Space **sleeps after about 48 hours with no use** and takes a minute or two to wake. ClaimSense waits for
  it while indexing policies and uses its built-in search if SIE still doesn't answer, so the app never breaks.
- A **private** Space needs the token on every request; ClaimSense sends it. A public Space would let anyone use
  your SIE, because SIE itself has no login.
- SIE's docs list 4 cores and 8 GB as the minimum for production. A free Space is fine for a demo with these two
  small models; it is not sized for real company traffic.
