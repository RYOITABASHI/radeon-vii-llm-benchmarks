# A ¥49,000 Local AI Agent Server: Benchmarking MiniCPM5-15B on a 2019 Radeon VII

> Verification date: December 4, 2026. Based on measurement records obtained on the actual machine at home. Numerical values are stated separately for each set of measurement conditions, and the limitations of this verification are collected at the end.

## Introduction

I built "llm-box," a resident local AI agent server, around a Radeon VII (16GB HBM2), a GPU released in 2019, for a new-purchase cost of ¥49,000. This article is the record of its measurements.

- Single-request generation 106.2 t/s; two-slot parallel total approx. 135 t/s
- Context capacity of 64K × 2 parallel slots; successful information extraction from a long document of 58,680 tokens
- By reusing the context cache, the input ingestion time for roughly 31K tokens was reduced from 75 seconds to 0.4 seconds
- Implemented: a 150W power cap, temperature-linked fan control, API authentication, remote monitoring, and automatic recovery after reboot

At this price point, I achieved a configuration that can serve as a practical candidate for agent work centred on short tool-use tasks. However, applying it to actual development work is the next verification task, and it has not been established as a replacement for cloud AI.

The subject of this article is not speed alone. The important findings this time are that **even with the same GPU and the same model, the design of the execution infrastructure (the harness) greatly affects an agent's success rate**, and that **the long-document ingestion cost of an older-generation GPU can be greatly reduced by reusing the context cache**.

A harness here means the mechanism that provides an AI model with tools, a working environment, history management, and so on, and has it carry out actual tasks.

## 1. Configuration and Cost

| Part | Item | Notes |
|---|---|---|
| GPU | Radeon VII 16GB (used) | Vega 20, HBM2, memory bandwidth approx. 1TB/s |
| CPU | Intel Core i7-3770 | 2012 Ivy Bridge |
| Motherboard | ASRock H77 Pro4-M | PCIe 3.0 x16 connection confirmed |
| Memory | DDR3-1600 16GB | No additional memory installed |
| SSD | Crucial MX500 500GB | Already on hand; recorded as 97% life remaining |
| Power supply | Antec EA-650-GREEN 650W | Existing power supply used |

| Purchase cost | Amount |
|---|---:|
| GPU (after coupon) | ¥38,000 |
| Used PC (complete unit) | ¥11,000 |
| SSD (already on hand) | ¥0 |
| Additional parts | ¥0 |
| **Total new-purchase cost** | **¥49,000** |

The ¥49,000 is the new-purchase cost for this build and does not include the acquisition cost of the SSD already on hand, electricity costs, or labor time. Used-item prices and availability fluctuate, so reproduction at the same amount is not guaranteed.

The OS is Ubuntu Server 24.04 LTS. For the inference infrastructure I used llama.cpp (Vulkan backend, llama-server built from source, b12973). Because gfx906 (Vega 20) is listed as unsupported for the Radeon VII in [AMD's ROCm 7.2.2 Linux support table](https://rocm.docs.amd.com/projects/install-on-linux/en/docs-7.2.2/reference/system-requirements.html), I adopted the Vulkan path this time rather than ROCm/HIP.

The inference API is restricted to within Tailscale, and API key authentication is mandatory.

## 2. Unit Verification of the Used GPU

With a used GPU, it is necessary to distinguish between merely booting and operating stably under high load. Before the return decision, I performed the following inspections.

| Test | Conditions | Result |
|---|---|---|
| Unit identification | Radeon VII, VRAM 15.98GiB, PCIe 3.0 x16 | Recognized normally |
| SSD SMART | Reallocated / pending / CRC | All 0 |
| VRAM test | memtest_vulkan, 2 processes × 35 minutes, approx. 94% of VRAM, 200W cap | 0 errors |
| Actual inference | Gemma 4 26B-A4B IQ4_XS, 2 parallel, 200W, 30 minutes | All 220 requests succeeded |
| Sustained load | Same model, 2 parallel, 150W, fan approx. 2,600rpm, 120 minutes | All 838 requests succeeded, 0 GPU resets |

Since it passed all acceptance inspections, I decided to adopt it without returning it. However, this verification does not guarantee future failures or long-term durability.

## 3. Power and Cooling Optimization

In the initial configuration of 200W with automatic fan control, the junction temperature (the temperature of the hot spot inside the GPU) reached 96–97°C. Simply lowering the power cap also lowered the fan speed under automatic fan control, so a sufficient temperature reduction could not be obtained.

### 3.1 Power sweep

Comparison with Gemma 4 26B-A4B IQ4_XS at 2 parallel. The total generation speed is a metric obtained by doubling the per-request median.

| Conditions | Total generation speed | Performance retention | Measured average GPU power | tokens/J | Steady-state junction | GPU fan |
|---|---:|---:|---:|---:|---:|---:|
| 200W, fan auto | 96.4 t/s | 100% | 169W | 0.559 | 96.5°C | 2,630rpm |
| 175W, fan auto | 95.0 t/s | 98.5% | 157W | 0.606 | 95.9°C | 2,261rpm |
| 150W, fan auto | 91.0 t/s | 94.4% | 139W | 0.648 | 97.4°C (rising trend) | 1,566rpm |
| 150W, fan fixed | 92.0 t/s | 95.4% | Approx. 140W | 0.643 | 81.3°C | 2,596rpm |

`tokens/J` is a metric obtained by dividing the number of generated tokens by the GPU energy consumed during the measurement period; larger is better in power efficiency. It is not the power consumption of the whole PC.

Note: the average power figures in this table come from the aggregation on the reporting side; the busy-sample averages recorded in the sweep log (151.1 W at 175 W, 137.5 W at 150 W) cover a different sample set. Generation speed (median × 2) and the temperature trend agree between the two aggregations.

At the 150W setting, generation speed was maintained at about 95% relative to the 200W setting. This result is consistent with the hypothesis that the generation processing this time is strongly influenced by memory bandwidth. However, the bottleneck was not determined by detailed profiling inside the GPU.

By maintaining the fan speed at about 2,600rpm, the steady-state junction temperature at the same 150W setting dropped from 97.4°C to 81.3°C. No additional cooling parts or GPU disassembly were necessary.

### 3.2 Sustained load and resident settings

| Conditions | Total generation / processing speed | Junction temperature | Test duration |
|---|---:|---|---:|
| Gemma 4, 150W, fan fixed | 92.2 t/s | Steady-state average 83.4°C, max 86°C | 120 minutes |
| MiniCPM5, 150W, temperature-linked fan curve | Approx. 135 t/s | Stable at 79°C | 10 minutes |

MiniCPM5's generation speed is 134.7 t/s: the total of 81,600 output tokens generated at 2 parallel (input tokens not included) divided by the actual elapsed time of 606 seconds; this article writes it as approx. 135 t/s. Dividing by the configured 600-second load duration gives 136.0 t/s. Its aggregation method differs from Gemma 4's per-request generation-speed median × 2, and the model and load duration also differ, so this is not a strict same-conditions comparison.

The resident settings were set to **150W + a temperature-linked fan curve**. The fan is controlled in stages according to temperature, and a fail-safe (a mechanism that returns to the safe side in the event of an abnormality) is provided so that if the control process terminates abnormally, control returns to automatic.

In the 10-minute load check, the fan rose from about 1,870rpm to 2,630rpm, and after the load ended it fell to about 1,480rpm. Alerts and GPU resets were both 0. Operation in summer and for longer periods under these settings is a future verification task.

## 4. Model Comparison: Preliminary Evaluation

Using the same 15 questions, I compared the models under single-request inference, a 150W power cap, fixed fan, temperature 0, context length 16,384, and each model's bundled chat template.

| Model | Correct | Tools | JSON | Generation speed | Prompt processing | Total time | Max VRAM | J/correct answer | tokens/J |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| MiniCPM5-15B-A2.5B Q4_K_M | 15/15 | 5/5 | 3/3 | 106.2 t/s | 378.5 t/s | 31.2 s | 8.98GiB | 298 | 0.656 |
| gpt-oss-20b MXFP4 | 14/15 | 5/5 | 2/3 | 103.5 t/s | 278.9 t/s | 31.8 s | 11.23GiB | 332 | 0.614 |
| Gemma 4 26B-A4B IQ4_XS | 14/15 | 5/5 | 3/3 | 69.0 t/s | 265.9 t/s | 144.6 s | 13.43GiB | 1,419 | 0.474 |
| Ternary Bonsai 2.5 27B Q2_0 | 14/15 | 5/5 | 3/3 | 21.8 t/s | 77.4 t/s | 192.8 s | 8.17GiB | 1,963 | 0.138 |

In this 15-question, temperature-0 preliminary evaluation, MiniCPM5 led in speed, power efficiency, and correct-answer rate. Note that temperature 0 was a uniform setting for all four models and differs from each model's recommended sampling (gpt-oss: temperature 1.0 / top_p 1.0; MiniCPM5: 1.0 / 0.8, among others). Re-measurement at recommended settings was performed only for gpt-oss, in Test B. The smallest maximum VRAM usage was Bonsai's.

The breakdown of the failures is as follows.

- gpt-oss-20b: One case in which it attached the unspecified honorific "san" (「さん」) to the name field in JSON. The JSON syntax itself was valid.
- Gemma 4 and Bonsai: One case each in which, on a summarization question, the reasoning portion used up the output limit of 1,024 tokens and the response was truncated with the body left empty.

This is a small-scale preliminary evaluation of 15 questions and does not indicate the overall superiority or inferiority of the models' intelligence. In particular, truncation due to the output limit and errors of content must be distinguished.

According to [the developer's changelog](https://github.com/openbmb/MiniCPM), MiniCPM5-15B-A2.5B is a model released on December 3, 2026, and within the scope of the published information I surveyed, I could not find a measurement report under the same conditions on a Radeon VII + Vulkan. However, this does not claim that no prior examples exist or that this is a world first.

## 5. Main Topic 1: The Harness Greatly Affects an Agent's Success Rate

I evaluated the models using 8 types of agent tasks, including file editing, multi-step tool operations, following long instructions, and self-correction.

The initial results diverged greatly: MiniCPM5 scored 8/8 at both 2 and 4 parallel, while gpt-oss-20b scored 4/8 at 2 parallel and 5/8 at 4 parallel.

However, when I investigated gpt-oss's failures from the server logs, the HTTP 500 errors included the following problems.

- Output parsing failure due to corruption of a Harmony-format heading: `The model produced output that does not match the expected peg-native format`
- Corruption of a JSON string in a long tool argument: `Failed to parse tool call arguments as JSON`

Examining the harness implementation, I found that `reasoning_content` (the intermediate reasoning content returned by the model) was missing from the history after tool execution. In addition, temperature=0 was applied uniformly to all models, which differed from the temperature=1.0 and top_p=1.0 adopted as gpt-oss's recommended settings.

### 5.1 Separating the fix conditions in stages

Without changing llama.cpp itself or the models, I duplicated the test harness and verified the following conditions separately.

| Test | Reasoning history preserved | gpt-oss recommended sampling | Retry on HTTP 500 |
|---|---|---|---|
| Baseline | No | No | No |
| A | Yes | No | No |
| B | Yes | Yes | No |
| C | Yes | Yes | Up to 1 |

Retries were limited to re-sending the unexecuted step that returned 500, so as not to duplicate tool operations that had already been executed.

| Model | Baseline (16 trials) | A (16 trials) | B (16 trials) | C, repeated (64 trials) |
|---|---:|---:|---:|---:|
| gpt-oss-20b | 9/16 (56.3%) | 14/16 (87.5%) | 13/16 (81.3%) | 57/64 (89.1%) |
| MiniCPM5 | 16/16 (100%) | 14/16 (87.5%) | 14/16 (87.5%) | 56/64 (87.5%) |

```mermaid
xychart-beta
    title "Harness improvements and observed task success rate"
    x-axis ["Baseline", "A: history preserved", "B: recommended settings", "C: repeated"]
    y-axis "Success rate (%)" 0 --> 100
    line [56.25, 87.5, 81.25, 89.0625]
    line [100, 87.5, 87.5, 87.5]
```

Figure: The first series is gpt-oss-20b and the second series is MiniCPM5. Baseline, A, and B are 16 trials each; C is 64 trials.

The 64 trials in C are not 64 independent types of tasks. They are the total of running the 8 task types 4 times each under the 2-parallel and 4-parallel conditions.

After preserving the reasoning history, gpt-oss's observed success rate improved greatly. This supports the assessment that the missing reasoning history was a likely cause of the failures. However, it cannot be said that a strict causal relationship has been established.

In Test B, request_errors fell to 0, while one content error appeared. In the repeated trials of C, request_errors were observed again, so it cannot be concluded that the format corruption was completely resolved. In this measurement, there were 0 cases in which a retry turned a failure into a pass.

The difference between 57/64 and 56/64 under the final conditions is only one trial, and the two models' observed success rates are close. Neither statistical equivalence nor the superiority of one model has been proven.

#### Breakdown by task type (Test C, 64 trials, re-aggregated)

| Task type | MiniCPM5 | gpt-oss-20b |
|---|---:|---:|
| Long autonomous task (long_autonomous) | 0/8 | 1/8 |
| The other 7 types (total) | 56/56 | 56/56 |

The failures were concentrated in the long autonomous task. Both models passed every trial of the short practical tasks (file editing, multi-step tool use, instruction following, self-correction), and long autonomous work remained the shared weakness. When delegating work to an agent, this result suggests splitting the work into small units as a promising design candidate, rather than handing over a long autonomous task as-is (the effect of splitting itself was not measured here).

The picture also changes for energy efficiency. In Test C, GPU energy per correct answer was approx. 1,850 J for MiniCPM5 and approx. 1,826 J for gpt-oss — essentially even. The efficiency advantage for MiniCPM5 seen in the Section 4 preliminary evaluation (15 short questions) did not reproduce on the real agent tasks. Efficiency comparisons depend on the task type.

As related published reports, [llama.cpp Issue #32964](https://github.com/ggml-org/llama.cpp/issues/32964) reports a case in which a reproduced error was resolved by preserving the reasoning history during tool calls as `reasoning_content`. Also, in [Issue #27720](https://github.com/ggml-org/llama.cpp/issues/27720), another cause was initially suspected, but the failure was ultimately attributed to not round-tripping the reasoning history (`reasoning_content`), and preserving it resolved the problem (temperature was not the cause). These reinforce the causal hypothesis here, but they are not an independent reproduction in the same environment. Note that #32964 remains open as an unconfirmed bug (bug-unconfirmed).

### 5.2 The cost of preserving reasoning history

| Model | Parallel | Baseline input tokens/step | Test A | Change |
|---|---:|---:|---:|---:|
| gpt-oss-20b | 2 | 1,048 | 1,622 | Approx. +55% |
| gpt-oss-20b | 4 | 853 | 1,110 | Approx. +30% |
| MiniCPM5 | 2 | 2,075 | 1,438 | Approx. −31% |
| MiniCPM5 | 4 | 1,238 | 1,478 | Approx. +19% |

While preserving history may contribute to agent continuity, it increases context consumption. Because differences in execution procedure are also included, this cannot be interpreted as the pure additional cost of history preservation alone.

### 5.3 The effect of parallelism

In MiniCPM5's baseline test, the processing results for the 8 tasks were as follows.

| Parallelism | Passed | Completion time for all tasks | Energy per correct answer |
|---|---:|---:|---:|
| 2 | 8/8 | 145 s | 2,492J |
| 4 | 8/8 | 90 s | 1,539J |

At 4 parallel, the completion time was shortened by about 38%, and the energy per correct answer also decreased by about 38%. Total processing capacity works out to an improvement of about 61%. However, this is an observation on tasks centered on short tool operations, and the same improvement is not necessarily obtained when long text generation overlaps at the same time.

Also, in the 4-parallel test, a total context of 49,152 tokens was divided among 4 slots, so there was a constraint of about 12K per slot.

### 5.4 Limitations of the agent evaluation

- The tasks are relatively small in scale, and autonomous work lasting several tens of minutes has not been verified.
- Baseline, A, and B are one run per task and parallel condition, and C is also a repeated evaluation of the same tasks.
- HTTP 500 errors, output truncation, and content errors must be treated as different types of failure.
- This did not evaluate the actual daily work in Shelly itself.

What this result shows is the importance of evaluating a model's capability and a harness's quality separately.

## 6. Main Topic 2: Long-Context Processing and the Context Cache

For the resident model, MiniCPM5-15B-A2.5B Q4_K_M, I set 65,536 tokens per slot and 131,072 tokens across 2 slots in total. VRAM usage was 12,443 MiB (approx. 12.2 GiB) out of a total of 16,368 MiB (approx. 16.0 GiB).

I evaluated long-context processing by embedding a passphrase in the middle of a document and having the model extract that information. Input lengths are shown as measured token counts, not nominal values converted from character counts.

| Actual input tokens | Ingestion time | Generation speed | Passphrase extraction |
|---:|---:|---:|---|
| 6,120 | 8.0 s | 89.7 t/s | Succeeded |
| 23,850 | 62 s | 71.7 t/s | Succeeded |
| 31,410 | 75 s | 66.4 t/s | Succeeded |
| 47,520 | 201 s | 57.1 t/s | Succeeded |
| 58,680 | 263 s | 52.7 t/s | Succeeded |

```mermaid
xychart-beta
    title "Generation speed after long-context input"
    x-axis "Actual input tokens (K)" [6.12, 23.85, 31.41, 47.52, 58.68]
    y-axis "Generation speed (t/s)" 0 --> 100
    line [89.7, 71.7, 66.4, 57.1, 52.7]
```

When 58,680 tokens were input, the first ingestion took 263 seconds, but the generation speed after ingestion was maintained at 52.7 t/s.

### 6.1 The effect of cache reuse

llama-server's context cache reuses the computation results for the prefix (the portion matching from the beginning of the input) shared with previously processed input. Under the conditions here, the following results were obtained.

| Condition | Input ingestion time |
|---|---:|
| Reading a document of approx. 31K tokens for the first time | 75 s |
| Same document, changing only the question | 0.4 s |

Note on this row: the changed question asked about the content of item 10 of the document, not the passphrase, so the passphrase-extraction check does not apply to it. The 0.4 s is the measured ingestion (prompt-processing) time; the cache effect is evaluated by this speed and is separate from answer quality. On the completely identical re-send, passphrase extraction also succeeded.
| Re-sending a completely identical request | 0.4 s |
| Reusing a context of approx. 58.7K tokens | 0.7 s |

```mermaid
xychart-beta
    title "Input ingestion time for approx. 31K tokens"
    x-axis ["First read", "Cache reuse"]
    y-axis "Seconds" 0 --> 80
    bar [75, 0.4]
```

In the 31K test, the input ingestion time was reduced from 75 seconds to 0.4 seconds, a **reduction of about 99.47% (a speedup of about 187.5×)**. This value is a comparison of input ingestion time only, and is not the speedup ratio for the entire task including generation time and tool execution time.

Under the assumption that the cache is maintained, the burden of the first ingestion can be greatly reduced across multiple requests to the same document. If the cache is lost or the shared portion is changed, recomputation is required.

### 6.2 Notes on the long-context and parallel tests

- In the 32K-class 2-parallel test, information extraction succeeded in both, and the simultaneous-execution wall-clock time was about 106 seconds. However, one of them used the cache and finished ingestion in about 3 seconds, so this must be distinguished from 2-parallel performance in a completely cold state.
- Extracting the passphrase demonstrates the ability to reference information within a long document, but it does not prove deep understanding of the entire document or success at complex reasoning.
- In the 58,680-token test, I also checked the response text. It answered the passphrase in the middle and item No. 650 at the end correctly, the response ended naturally, and the repetition rate was 0.0. Note that the passphrase check targets the combined string of the response body and the reasoning content, not the final response body alone, and the repetition rate is the duplication rate of 20-character chunks, not a per-sentence rate. Under the conditions of Q4_K_M, llama.cpp b12973, Vulkan, and 58,680 tokens, no generation loop was observed, but this does not deny its occurrence near 65K or under other settings.

### 6.3 Design implications for Shelly

From these measurements, I will consider the following designs for integration with the development agent (Shelly) going forward.

- Assign the same agent to the same slot (context-retention area) as far as possible.
- Do not carelessly change the order or content of the common prompt.
- Evaluate context compression and history reconstruction together with the re-ingestion cost that accompanies cache loss.
- Include slot release and reassignment, separation between sessions, and recording of the cache hit rate in the design.

These are design proposals derived from these measurements, and their practical effectiveness has not yet been confirmed by implementing them on the Shelly side.

## 7. Resident Operation

- llama-server was made resident with systemd (Linux's service management mechanism).
- The inference API listens only on a Tailscale IP, and I confirmed that it returns HTTP 401 when there is no API key and responds when there is one.
- I confirmed that after a reboot, the inference server, monitoring, fan control, and the 150W power cap all recover automatically.
- I prepared an HTTP API and a live display that monitor GPU temperature, power, fan speed, VRAM, generation speed, model name, and slot state.
- The resident model is MiniCPM5 (2 parallel, 65,536 tokens per slot, 131,072 tokens in total).
- gpt-oss-20b is kept as a candidate for inference and verification from a different viewpoint, and the policy is to entrust high-difficulty design decisions and final reviews to cloud AI such as Claude and Codex.

Automatic startup after a physical power loss is distinguished from the confirmed reboot test.

## 8. How This Verification Was Carried Out: The Roles of the Author and AI

This verification was carried out through collaboration between the author (a human) and multiple AI agents. The division of roles is as follows.

- The author: deciding policy, selecting parts and making purchase decisions, prioritizing the verification items, and the final evaluation of the results
- AI agents (several, including Claude, Codex, and GPT): research, directing setup and implementation, executing and recording the measurements, mutual review of the results, and draft preparation

Claims about numerical values have been checked not only by cross-checking between AIs but also against the primary records remaining on the actual machine (server logs, monitoring history, measurement result files). This article itself was also finished by having another AI prepare a draft based on the records of the AI in charge of the measurements, and then having the author and the AI in charge check it against the primary records.

The author follows a development style (Mobile Vibe Coding) in which he does not write code himself, directs AI agents from a smartphone, and verifies on the actual machine. This verification is also a record of that practice.

## 9. Summary

For a new-purchase cost of ¥49,000, I was able to build a resident AI inference server equipped with single-request generation in the 100 t/s class, context capacity of 64K × 2, and authentication, monitoring, and automatic recovery.

The important findings this time were not only about hardware performance.

1. Some of the failures that appeared to be a lack of model capability were likely attributable to the harness's history management and inference settings, and after changing the execution infrastructure, the success rate improved greatly.
2. The long-document ingestion cost of an older-generation GPU could be greatly reduced by reusing the cache of common input.
3. By adjusting the power cap and fan control separately, practical performance and cooling could be achieved together without additional hardware investment.

Introducing an expensive GPU is not the only way to improve performance. There are certainly situations in which practical performance can be drawn out of an older-generation GPU by designing the model selection, execution infrastructure, and context management to suit the use case.

The next stage is to connect llm-box to Shelly's actual development work and compare, for about 20–30 real tasks, the success rate, required time, power consumption, and the reduction effect on cloud usage quota between local AI and cloud AI.

## Limitations of This Verification and Future Issues

- This verification is a measurement on a single actual machine and a single GPU unit, and the effects of unit-to-unit variation and environmental differences cannot be excluded.
- The agent evaluation tasks are 8 types, relatively small in scale, and autonomous work lasting several tens of minutes and actual development work itself have not been verified. Comparison on 20–30 real Shelly tasks is the next task.
- The preliminary evaluation is a small-scale one of 15 questions and does not indicate the overall superiority or inferiority of the models' capabilities.
- Power values are based on sampling of the values reported by amdgpu. The measurement code reads power1_average (or power1_input when the former does not exist) at intervals of about 0.5 seconds and integrates it over the actual elapsed time, using a monotonic clock.
- Long-duration operation (several hours or more) under the fan-curve settings and behavior at summer room temperatures have not been verified, and monitoring will continue.
- Regarding generation loops, I limit the record to the fact that none were observed under the conditions of this verification (up to 58,680 tokens). Behavior with longer contexts and under other settings has not been verified.
- The complete launch arguments for each test, build options, task definitions and grading scripts, and raw logs are to be collected and published in the reproduction repository. The appendix of this article lists only the main conditions.
- This verification has not completed independent reproduction by a third party.

## Appendix: Measurement Conditions and Reproducibility

| Item | Recorded value |
|---|---|
| Verification date | 2026-12-04 |
| GPU | Radeon VII, Vega 20 rev c1, 16GB HBM2 |
| VBIOS | 113-D3600200-106 |
| PCIe | Gen3 x16 |
| CPU / RAM | Core i7-3770 / DDR3-1600 16GB |
| OS | Ubuntu Server 24.04.5 LTS |
| Kernel | 6.8.0-151 (as reported) |
| Mesa | 25.2.8 (RADV) |
| llama.cpp | b12973, commit `59b716523f1ba73be12a9f0f51eb4c072b7fa523` (2026-12-03 13:43:35 -0800), GNU 13.3.0 |
| Backend | Vulkan |
| Preliminary evaluation | 15 questions, single-request inference, ctx 16,384, temperature 0, per-task output limit (1,024 or 2,048 tokens), each model's bundled chat template |
| Agent evaluation | 8 task types, 2 parallel and 4 parallel, condition C 4 runs each, 64 trials in total per model |
| Agent evaluation change conditions | Reasoning history preservation; temperature 1.0 / top_p 1.0 for gpt-oss only; up to 1 retry on HTTP 500 |
| Power / cooling | As stated in the table for each test. In resident operation, 150W + temperature-linked fan curve |
| Resident context | 131,072 in total, 2 slots, 65,536 tokens each |
| Long-context test | Passphrase extraction from the middle of the document, end-of-document reference, ingestion and generation speed measurement using llama-server's timings |

### Measured sizes of the GGUF files

| File name | Bytes |
|---|---:|
| MiniCPM5-15B-A2.5B-Q4_K_M.gguf | 9,115,883,936 |
| gpt-oss-20b-MXFP4.gguf | 12,109,566,624 |
| gemma-4-26B-A4B-it-UD-IQ4_XS.gguf | 13,597,177,568 |
| Ternary-Bonsai-2.5-27B-Q2_0.gguf | 7,673,194,848 |

MiniCPM5's [official GGUF distribution page](https://huggingface.co/openbmb/MiniCPM5-15B-A2.5B-GGUF) shows Q4_K_M and Apache 2.0. I computed the SHA256 of the files on the actual machine and compared them against the hashes published by each GGUF's distributor repository for all four models, and all matched exactly (details in the table below). I have confirmed that the files used on the actual machine are identical to the files published by the distributors. Note that the distributors include not only the model developers themselves but also third parties that create and distribute quantized versions (such as Unsloth).

### SHA256 verification of the GGUF files (2026-12-04)

| File name | Distributor repository | SHA256 | Verification |
|---|---|---|---|
| MiniCPM5-15B-A2.5B-Q4_K_M.gguf | [openbmb/MiniCPM5-15B-A2.5B-GGUF](https://huggingface.co/openbmb/MiniCPM5-15B-A2.5B-GGUF) (rev `9f0e57b2`) | `658e7b698a9ad0a7bd061b9a676a48c5c6acc0cf8bb98e327d6b3c8b306cf523` | Match |
| gpt-oss-20b-MXFP4.gguf | [ggml-org/gpt-oss-20b-GGUF](https://huggingface.co/ggml-org/gpt-oss-20b-GGUF) (rev `41e8a94d`) | `27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901` | Match |
| gemma-4-26B-A4B-it-UD-IQ4_XS.gguf | [unsloth/gemma-4-26B-A4B-it-GGUF](https://huggingface.co/unsloth/gemma-4-26B-A4B-it-GGUF) (rev `c099eb48`) | `babd1e389d386352f71600765d37390f7dc993fbfad6725caccf996ffe34aecf` | Match |
| Ternary-Bonsai-2.5-27B-Q2_0.gguf | [prism-ml/Ternary-Bonsai-2.5-27B-GGUF](https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF) (rev `28a7093c`) | `84496171ca79d4d33fb45612a2afd8303ec494baf916281023b7dc9cb3b3b9fa` | Match |

The revisions are the head commits of each repository at the time of verification (2026-12-04).

### Resident settings (confirmed)

| Item | Value |
|---|---|
| GPU offload specification | `-ngl 999` |
| Flash Attention | `-fa on` |
| Total context / parallelism | `-c 131072` / `-np 2` |
| Template | `--jinja` |
| Resident temperature | 0.6 (separate from the preliminary evaluation's 0) |
| KV cache | No type specified; recorded as the default, f16 |
| Batch | Default; recorded as ubatch 512 |
| Connection | Restricted to within the tailnet, port 8080, API key set via a file |

Internal addresses, authentication information, and personal paths have been omitted for publication. The actually applied values for the KV type and batch will be additionally confirmed from the startup logs. The above are the resident settings and do not mean that the launch arguments were identical for all tests.

The agent evaluation defined a maximum number of steps (max_steps) for each task and was graded mechanically with per-task verification scripts. GPU power was sampled from amdgpu-reported values at intervals of about 0.5 seconds (power1_average preferred, power1_input as fallback) and integrated over the actual elapsed time.

---

This article is based on measurement records obtained on the actual machine at home. The numerical values have been checked against the primary records on the actual machine, but independent reproduction by a third party remains a future issue.
