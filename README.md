# radeon-vii-llm-benchmarks

**A ¥49,000 (≈ $320) local AI agent server built around a 2019 Radeon VII — measured, not vibes.**

This repository contains the raw measurements, benchmark harnesses, and reproduction notes for a resident local-LLM inference server built from used parts in December 2026: a Radeon VII 16GB (Vega 20, gfx906) in a 2012-era PC, running llama.cpp (Vulkan/RADV) under a 150W power cap.

Full write-up: [docs/article-ja.md](docs/article-ja.md) (Japanese). Japanese summary: [README.ja.md](README.ja.md).

## Headline results (measured 2026-12-04)

| Metric | Value | Conditions |
|---|---:|---|
| Single-request generation | 106.2 t/s | MiniCPM5-15B-A2.5B Q4_K_M, ctx 16K |
| Two-slot parallel generation | ~136 t/s | Sum of output tokens over a 10-min sustained run |
| Context capacity | 64K × 2 slots | 131,072 total, VRAM 12.3 / 16.4 GB |
| Generation after 58.7K-token ingestion | 52.7 t/s | Needle extraction succeeded at every tested length |
| Cached prompt re-read (~31K tokens) | 75 s → 0.4 s | −99.47% prompt-processing time (longest-prefix slot cache) |
| Power cap | 150 W | Junction temperature steady at 79 °C with a temperature-linked fan curve |
| Agent task success (gpt-oss-20b) | 56.3% → 89.1% | Harness fixes only; same GPU, same model |

## The two findings that matter

1. **The harness, not the model.** gpt-oss-20b's agent-task failures were mostly infrastructure bugs: the harness dropped `reasoning_content` from tool-call history, and sampling ignored the model's recommended settings. Fixing only the harness (staged A/B/C conditions, 64 repeated trials in the final condition) moved observed success from 9/16 to 57/64 — statistically indistinguishable from MiniCPM5's 56/64.
2. **Prompt caching neutralizes slow ingestion.** A first read of a ~31K-token context costs 75 s on this GPU; a re-read with the same prefix costs 0.4 s. Agent workloads that keep a stable context per agent slot pay the ingestion cost once.

![Harness improvements](charts/harness-success.svg)
![Cache reuse](charts/cache-reuse.svg)
![Long-context generation speed](charts/longctx-speed.svg)

## Repository layout

- `docs/` — the full technical article (Japanese)
- `benchmarks/` — measurement harnesses (model bench, agent bench with staged conditions, long-context and load tests)
- `tasks/` — task definitions for the model bench and agent bench
- `graders/` — how scoring works (per-task mechanical verification)
- `results/` — anonymized primary measurement records (summaries, per-trial results, logs)
- `charts/` — figures generated from the recorded data
- `environment/` — hardware/software environment, llama.cpp build info, GGUF SHA256 manifest (all four model files verified identical to their distributor repositories)

## Hardware

| Part | Item |
|---|---|
| GPU | Radeon VII 16GB (used, Vega 20 rev c1, HBM2) |
| CPU / RAM | Core i7-3770 / DDR3-1600 16GB |
| Board | ASRock H77 Pro4-M |
| SSD | Crucial MX500 500GB |
| PSU | Antec EA-650-GREEN 650W |
| Total new-purchase cost | ¥49,000 (GPU ¥38,000 + used PC ¥11,000; SSD already on hand) |

## Limitations

Single machine, single GPU sample. Agent tasks are small-scale (8 task types); real-world agent workloads over tens of minutes are future work. Power figures are amdgpu-reported samples, not wall-socket measurements. See the article's "Limitations" section for the full list.

## License

Original code in this repository is MIT (see [LICENSE](LICENSE)). This does not cover third-party models, GGUF files, or third-party code, which remain under their respective licenses.

## Citation

See [CITATION.cff](CITATION.cff).
