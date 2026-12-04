# Environment

| Item | Value |
|---|---|
| Date of measurements | 2026-12-04 |
| GPU | Radeon VII, Vega 20 rev c1, 16GB HBM2, VBIOS 113-D3600200-106 |
| PCIe | Gen3 x16 |
| CPU / RAM | Core i7-3770 / DDR3-1600 16GB |
| OS | Ubuntu Server 24.04.5 LTS, kernel 6.8.0-151 |
| Graphics stack | Mesa 25.2.8 (RADV), Vulkan backend |
| llama.cpp | b12973, commit `59b716523f1ba73be12a9f0f51eb4c072b7fa523` (2026-12-03), built with GNU 13.3.0 — see `llama-build.txt` |
| Power / cooling during tests | Per-test; resident configuration is a 150W cap with a temperature-linked fan curve |
| Resident server settings | `-ngl 999 -fa on -c 131072 -np 2 --jinja`, temperature 0.6, KV cache default (f16), API served on a tailnet-only interface with key authentication |

## Model files

SHA256 for all four GGUF files is in `gguf-sha256.txt`. Each hash was verified
against the distributor repository's published hash on 2026-12-04:

| File | Distributor repository (revision at verification) |
|---|---|
| MiniCPM5-15B-A2.5B-Q4_K_M.gguf | openbmb/MiniCPM5-15B-A2.5B-GGUF (rev 9f0e57b2) |
| gpt-oss-20b-MXFP4.gguf | ggml-org/gpt-oss-20b-GGUF (rev 41e8a94d) |
| gemma-4-26B-A4B-it-UD-IQ4_XS.gguf | unsloth/gemma-4-26B-A4B-it-GGUF (rev c099eb48) |
| Ternary-Bonsai-2.5-27B-Q2_0.gguf | prism-ml/Ternary-Bonsai-2.5-27B-GGUF (rev 28a7093c) |

## Monitoring

`llm-box-monitor.py` samples amdgpu telemetry (junction/edge temperature, power
draw, fan RPM, VRAM) and llama-server state, and keeps a rolling history.
Energy figures (tokens/J, J per correct answer) are computed from these samples;
they are GPU-reported values, not wall-socket measurements. The benchmark code
samples `power1_average` (falling back to `power1_input`) roughly every 0.5 s
and integrates power over actual elapsed time measured with a monotonic clock.
