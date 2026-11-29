# Held-out benchmarks

| Model | SWE-smith test, base | fine-tuned | change | HumanEvalFix, base | fine-tuned | change |
| --- | --- | --- | --- | --- | --- | --- |
| seed-coder-8b | 12.7% | 37.3% | +24.7 pts | 79.3% | 70.1% | -9.2 pts |
| qwen2.5-coder-7b | 4.7% | 32.0% | +27.3 pts | 74.4% | 69.5% | -4.9 pts |
| granite-3.3-8b | 5.7% | 31.0% | +25.3 pts | 61.6% | 62.2% | +0.6 pts |
| llama-3.1-8b | 3.0% | 31.7% | +28.7 pts | 56.7% | 62.2% | +5.5 pts |
| deepseek-coder-6.7b | 1.3% | 28.3% | +27.0 pts | 14.6% | 65.9% | +51.3 pts |

Samples: [164, 300] examples. SWE-smith: the fixed function equals the reference (syntax tree). HumanEvalFix: the task's own tests pass after the repair.
