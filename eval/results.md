| Rung | Accuracy | ₹ / conversation (total) | ₹ / conversation (variable) | Index (variable) | Cache hit | Strong model |
|---|---|---|---|---|---|---|
| Basic RAG | 90.6% | 0.0564 | 0.0383 | 100 | 0% | 91% |
| + Cache | 90.6% | 0.0353 | 0.0172 | 45 | 50% | 41% |
| + Routing | 90.6% | 0.0326 | 0.0145 | 38 | 50% | 32% |
| + Retrieval | 100.0% | 0.0221 | 0.0040 | 10 | 50% | 5% |
| + Trimming | 100.0% | 0.0207 | 0.0026 | 7 | 50% | 5% |
| + Rules | 100.0% | 0.0199 | 0.0019 | 5 | 50% | 2% |

LLM: mock. Variable = LLM + embeddings + vector DB + retrieval/rerank CPU. Total adds amortised ingestion and infra.
