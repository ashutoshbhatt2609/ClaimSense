# Load test (mock model)

1 worker process(es), 15 s per step, every user sends the next message as soon as the answer arrives (no pause). Mock model delayed 800 ms per call to imitate a real one.

| Users at once | Answers / s | Median ms | Slowest 5% ms | Slowest 1% ms | Errors | Error rate |
|---|---|---|---|---|---|---|
| 50 | 29.4 | 1272 | 1721 | 2217 | 0 | 0.00% |
| 100 | 25.5 | 1983 | 3176 | 3418 | 0 | 0.00% |
| 250 | 21.5 | 2067 | 3802 | 3873 | 0 | 0.00% |
| 500 | 53.1 | 2574 | 5097 | 5497 | 0 | 0.00% |
