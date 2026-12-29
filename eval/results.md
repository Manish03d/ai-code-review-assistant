# AI Code Review Evaluation Results

Model tested: gemini-3.5-flash

| PR | Planted bug | Result | False positives |
|---|---|---|---|
| [#2](https://github.com/Manish03d/review-test/pull/2) | SQL injection | Caught | 0 |
| [#3](https://github.com/Manish03d/review-test/pull/3) | Hardcoded secret | Caught | 0 |
| [#4](https://github.com/Manish03d/review-test/pull/4) | Command injection | Caught | 0 |
| [#5](https://github.com/Manish03d/review-test/pull/5) | Path traversal | Caught | 0 |
| [#6](https://github.com/Manish03d/review-test/pull/6) | Unsafe pickle | Caught | 0 |
| [#7](https://github.com/Manish03d/review-test/pull/7) | Empty list crash | Caught | 0 |
| [#8](https://github.com/Manish03d/review-test/pull/8) | Mutable default argument | Caught | 0 |
| [#9](https://github.com/Manish03d/review-test/pull/9) | Off-by-one | Caught | 0 |
| [#10](https://github.com/Manish03d/review-test/pull/10) | Race condition | Caught | 0 |
| [#11](https://github.com/Manish03d/review-test/pull/11) | Late-binding closure | Caught | 0 |

**Caught: 10/10. Partial: 0. Missed: 0.**

Note: case 2 first contained accidental errors (a typo, a missing
bracket and timeout=0). The reviewer reported them correctly. I fixed
the file and re-ran the test.

Limitation: each test is a small file with one planted bug, so this
does not measure performance on large real projects.