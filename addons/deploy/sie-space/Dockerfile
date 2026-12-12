# SIE (Superlinked Inference Engine) on a free Hugging Face CPU Space, for ClaimSense search.
# Image and "serve -m" come from SIE's docs: https://superlinked.com/docs/deployment/
FROM ghcr.io/superlinked/sie-server:latest-cpu-default

# Hugging Face runs Spaces as user 1000, so model downloads go to a folder that user can write to.
ENV HF_HOME=/tmp/hf-cache \
    SIE_TELEMETRY_DISABLED=1

# Only the two small models ClaimSense uses (faster start, less memory).
# Stronger option (slower on a free CPU): BAAI/bge-m3,BAAI/bge-reranker-v2-m3 - then set the same names in
# ClaimSense's SIE_EMBED_MODEL and SIE_RERANK_MODEL.
CMD ["serve", "-m", "sentence-transformers/all-MiniLM-L6-v2,cross-encoder/ms-marco-MiniLM-L-6-v2"]
