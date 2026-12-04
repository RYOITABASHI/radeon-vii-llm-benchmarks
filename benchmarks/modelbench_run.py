#!/usr/bin/env python3
"""Run the fixed task set (modelbench_tasks.TASKS) against several GGUF models, one at a time,
on a local llama-server (port 8090). Records pass/fail, wall time, tokens and GPU energy
(integrated from amdgpu power1_average every 0.5 s). Writes JSONL per task and a summary JSON.
Usage: python3 modelbench_run.py OUTDIR MODEL_PATH [MODEL_PATH ...]
"""
import glob, json, os, subprocess, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modelbench_tasks import TASKS  # noqa: E402

# Repository layout: task definitions live in ../tasks
import os as _os_boot, sys as _sys_boot
_sys_boot.path.insert(0, _os_boot.path.join(_os_boot.path.dirname(_os_boot.path.abspath(__file__)), "..", "tasks"))

BIN = os.path.expanduser("~/src/llama.cpp/build/bin/llama-server")
PORT = 8090
CTX, NP = 16384, 1


def hwmon():
    for d in glob.glob("/sys/class/drm/card[0-9]/device"):
        if open(d + "/device").read().strip() == "0x66af":
            return d, glob.glob(d + "/hwmon/hwmon*")[0]
    raise SystemExit("Radeon VII not found")


DEV, HW = hwmon()
TJ = [f[:-6] + "_input" for f in glob.glob(HW + "/temp*_label") if open(f).read().strip() == "junction"][0]


class Power:
    """Integrates GPU power (W) over time into joules; tracks junction max."""
    def __init__(self):
        self.j = 0.0; self.jmax = 0; self.vmax = 0; self.on = True; self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        last = time.monotonic()
        while self.on:
            time.sleep(0.5)
            now = time.monotonic()
            try:
                pf = HW + "/power1_average" if os.path.exists(HW + "/power1_average") else HW + "/power1_input"
                w = int(open(pf).read()) / 1e6
                t = int(open(TJ).read()) // 1000
                v = int(open(DEV + "/mem_info_vram_used").read()) // 1048576
            except OSError:
                continue
            with self.lock:
                self.j += w * (now - last); self.jmax = max(self.jmax, t); self.vmax = max(self.vmax, v)
            last = now

    def read(self):
        with self.lock:
            return self.j, self.jmax

    def reset_peaks(self):
        with self.lock:
            self.jmax = 0; self.vmax = 0


def post(path, body, timeout):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def wait_health(proc, limit=600):
    t0 = time.time()
    while time.time() - t0 < limit:
        if proc.poll() is not None:
            return None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                if json.load(r).get("status") == "ok":
                    return time.time() - t0
        except Exception:
            pass
        time.sleep(2)
    return None


def run_model(model, outdir, pw):
    name = os.path.basename(model).replace(".gguf", "")
    log = open(os.path.join(outdir, f"server-{name}.log"), "w")
    proc = subprocess.Popen([BIN, "-m", model, "-ngl", "999", "-fa", "on", "-c", str(CTX), "-np", str(NP),
                             "--jinja", "--host", "127.0.0.1", "--port", str(PORT)], stdout=log, stderr=subprocess.STDOUT)
    summary = {"model": name, "load_s": None, "error": None}
    try:
        load_s = wait_health(proc)
        if load_s is None:
            summary["error"] = "server failed to start (see server log)"; return summary
        summary["load_s"] = round(load_s, 1)
        summary["vram_after_load_mib"] = int(open(DEV + "/mem_info_vram_used").read()) // 1048576
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/props", timeout=10) as r:
                props = json.load(r)
            json.dump(props, open(os.path.join(outdir, f"props-{name}.json"), "w"), ensure_ascii=False, indent=1)
            dg = props.get("default_generation_settings", {})
            summary.update({"n_ctx": dg.get("n_ctx") or props.get("n_ctx"), "n_parallel": props.get("total_slots"),
                            "build_info": props.get("build_info"),
                            "chat_template_head": (props.get("chat_template") or "")[:160]})
        except Exception as ex:
            summary["props_error"] = str(ex)[:120]
        summary.update({"server_args": f"-ngl 999 -fa on -c {CTX} -np {NP} --jinja", "temperature": 0})
        pw.reset_peaks()
        rows, j0 = [], pw.read()[0]
        for t in TASKS:
            body = {"messages": t["messages"], "max_tokens": t["max_tokens"], "temperature": 0}
            if t.get("tools"):
                body["tools"] = t["tools"]
            e0, s0 = pw.read()[0], time.time()
            try:
                d = post("/v1/chat/completions", body, timeout=900)
                msg = d["choices"][0]["message"]; usage = d.get("usage", {}); tm = d.get("timings", {})
                ok, note = t["grade"](msg)
                err = None
            except Exception as ex:  # timeout, HTTP error, bad JSON
                msg, usage, tm, ok, note, err = {}, {}, {}, False, "request failed", f"{type(ex).__name__}: {str(ex)[:150]}"
            wall = time.time() - s0; e1 = pw.read()[0]
            row = {"model": name, "task": t["id"], "category": t["category"], "passed": bool(ok), "note": note,
                   "error": err, "wall_s": round(wall, 2), "energy_j": round(e1 - e0, 1),
                   "completion_tokens": usage.get("completion_tokens"), "prompt_tokens": usage.get("prompt_tokens"),
                   "gen_tps": round(tm.get("predicted_per_second", 0) or 0, 1),
                   "prompt_tps": round(tm.get("prompt_per_second", 0) or 0, 1),
                   "finish_reason": (d["choices"][0].get("finish_reason") if err is None else None),
                   "max_tokens": t["max_tokens"],
                   "reasoning_chars": len(msg.get("reasoning_content") or ""),
                   "empty": err is None and not (msg.get("content") or "").strip() and not msg.get("tool_calls"),
                   "content_head": (msg.get("content") or "")[:300],
                   "tool_calls": msg.get("tool_calls")}
            rows.append(row)
            with open(os.path.join(outdir, "results.jsonl"), "a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  {name} {t['id']} {'PASS' if ok else 'FAIL'} {wall:.1f}s {note[:60]}", flush=True)
        j1, jmax = pw.read()
        toks = sum(r["completion_tokens"] or 0 for r in rows)
        energy = j1 - j0; wall = sum(r["wall_s"] for r in rows)
        summary.update({"passed": sum(r["passed"] for r in rows), "total": len(rows),
                        "by_category": {c: f"{sum(r['passed'] for r in rows if r['category']==c)}/{sum(1 for r in rows if r['category']==c)}"
                                        for c in sorted({r["category"] for r in rows})},
                        "wall_s": round(wall, 1), "energy_j": round(energy, 1), "energy_wh": round(energy / 3600, 3),
                        "completion_tokens": toks, "tokens_per_j": round(toks / energy, 3) if energy else None,
                        "avg_power_w": round(energy / wall, 1) if wall else None,
                        "passed_per_wh": round(sum(r["passed"] for r in rows) / (energy / 3600), 2) if energy else None,
                        "junction_max_c": jmax, "vram_max_mib": pw.vmax,
                        "energy_per_pass_j": round(energy / max(1, sum(r["passed"] for r in rows)), 1),
                        "prompt_tps_median": sorted(r["prompt_tps"] for r in rows)[len(rows)//2],
                        "gen_tps_median": sorted(r["gen_tps"] for r in rows)[len(rows)//2],
                        "json_success": f"{sum(r['passed'] for r in rows if r['category']=='json_extraction')}/{sum(1 for r in rows if r['category']=='json_extraction')}",
                        "tool_success": f"{sum(r['passed'] for r in rows if r['category']=='tool_call')}/{sum(1 for r in rows if r['category']=='tool_call')}",
                        "timeouts": sum(1 for r in rows if r["error"] and "imeout" in r["error"]),
                        "request_errors": sum(1 for r in rows if r["error"]),
                        "truncated": sum(1 for r in rows if r["finish_reason"] == "length"),
                        "empty_answers": sum(1 for r in rows if r["empty"])})
        return summary
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def main():
    outdir = sys.argv[1]; models = sys.argv[2:]
    os.makedirs(outdir, exist_ok=True)
    pw = Power(); out = []
    for m in models:
        print(f"=== {m} {time.strftime('%H:%M:%S')}", flush=True)
        while int(open(TJ).read()) // 1000 > 65:  # cool down between models
            time.sleep(5)
        s = run_model(m, outdir, pw); out.append(s)
        print(json.dumps(s, ensure_ascii=False), flush=True)
        json.dump(out, open(os.path.join(outdir, "summary.json"), "w"), ensure_ascii=False, indent=1)
    pw.on = False


if __name__ == "__main__":
    main()
