#!/usr/bin/env python3
"""Agentic tool-use benchmark on a local llama-server (port 8090), concurrency N in (2, 4).
Tasks/tools come from agentbench_tasks (TOOL_SCHEMAS, execute_tool, TASKS). GPU power/VRAM/junction
come from modelbench_run.Power. Writes OUTDIR/results.jsonl (one line per task run) and
OUTDIR/summary.json (one entry per model x N).
Usage: python3 agentbench_run.py OUTDIR MODEL_PATH [MODEL_PATH ...]
Env AGENTBENCH_DRYRUN=1 runs a self-contained fake-server test (no GPU, no agentbench_tasks).
"""
import json, os, statistics, subprocess, sys, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

# Repository layout: task definitions live in ../tasks
import os as _os_boot, sys as _sys_boot
_sys_boot.path.insert(0, _os_boot.path.join(_os_boot.path.dirname(_os_boot.path.abspath(__file__)), "..", "tasks"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DRY = bool(os.environ.get("AGENTBENCH_DRYRUN"))
if DRY:  # modelbench_run reads sysfs at import time; stub what we need
    BIN, PORT, DEV, TJ = "llama-server", 8090, None, None

    class Power:
        def __init__(self):
            self.vmax = 0; self._j = 0.0
        def read(self):
            self._j += 1.0
            return self._j, 50
        def reset_peaks(self):
            self.vmax = 0

    def wait_health(proc, limit=600):
        return 0.0
else:
    from modelbench_run import Power, wait_health, BIN, PORT, DEV  # noqa: E402
    try:
        from modelbench_run import TJ  # noqa: E402
    except ImportError:
        TJ = None

TASKS = TOOL_SCHEMAS = execute_tool = None  # filled in main() (or by the dry test)

CTX = {2: 32768, 4: 49152}
LEVELS = (2, 4)
HTTP_TIMEOUT = 600
LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, kind, status=None, body=""):
        super().__init__(f"{kind} {status} {body[:200]}")
        self.kind, self.status, self.body = kind, status, body


def chat(body, timeout=HTTP_TIMEOUT):
    """POST /v1/chat/completions; raises ApiError. (Monkeypatched in the dry test.)"""
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            b = e.read().decode("utf-8", "replace")
        except Exception:
            b = ""
        raise ApiError("http", e.code, b)
    except Exception as e:
        raise ApiError("conn", None, f"{type(e).__name__}: {e}")


def med(xs):
    xs = [x for x in xs if x]
    return round(statistics.median(xs), 1) if xs else None


import os as _os
PRESERVE_RC = _os.environ.get("AB_PRESERVE_REASONING") == "1"
OSS_SAMPLING = _os.environ.get("AB_OSS_SAMPLING") == "1"
RETRY500 = _os.environ.get("AB_RETRY500") == "1"
CURRENT_MODEL = [""]

def run_agent(task, workdir):
    """Run one task's agent loop. Returns (stats dict, final_text)."""
    st = {"steps": 0, "tool_calls_total": 0, "tool_errors": 0, "completion_tokens": 0, "prompt_tokens": 0,
          "any_length_stop": False, "max_reasoning_chars": 0, "gen": [], "prm": [], "retries": 0,
          "err": None, "final_normal": False, "truncated_stop": False}
    final_text = ""
    state = {}
    os.makedirs(workdir, exist_ok=True)
    task["setup"](workdir)
    messages = [{"role": "system", "content": task["system"]}, {"role": "user", "content": task["prompt"]}]
    tools = [TOOL_SCHEMAS[t] for t in task["tools"]]
    allowed = set(task["tools"])
    for _ in range(task["max_steps"]):
        body = {"messages": messages, "tools": tools, "max_tokens": task["max_tokens"], "temperature": 0}
        if OSS_SAMPLING and "gpt-oss" in CURRENT_MODEL[0]:
            body["temperature"] = 1.0; body["top_p"] = 1.0
        try:
            try:
                d = chat(body, HTTP_TIMEOUT)
            except ApiError as e:
                if RETRY500 and e.status == 500:
                    st["retries"] += 1
                    d = chat(body, HTTP_TIMEOUT)
                else:
                    raise
        except ApiError as e:
            st["err"] = ("context_overflow" if e.status == 400 and any(
                w in e.body.lower() for w in ("context", "exceed")) else "request_error", str(e)[:200])
            return st, final_text
        except Exception as e:
            st["err"] = ("request_error", f"{type(e).__name__}: {e}"[:200])
            return st, final_text
        st["steps"] += 1
        try:
            ch = d["choices"][0]; msg = ch.get("message") or {}; fr = ch.get("finish_reason")
        except Exception as e:
            st["err"] = ("request_error", f"bad response: {e}"[:200]); return st, final_text
        u = d.get("usage") or {}; tm = d.get("timings") or {}
        st["completion_tokens"] += u.get("completion_tokens") or 0
        st["prompt_tokens"] += u.get("prompt_tokens") or 0
        st["gen"].append(tm.get("predicted_per_second") or 0)
        st["prm"].append(tm.get("prompt_per_second") or 0)
        st["max_reasoning_chars"] = max(st["max_reasoning_chars"], len(msg.get("reasoning_content") or ""))
        if fr == "length":
            st["any_length_stop"] = True
        content = msg.get("content") or ""
        tcs = msg.get("tool_calls") or []
        am = {"role": "assistant", "content": content}
        if PRESERVE_RC and msg.get("reasoning_content"):
            am["reasoning_content"] = msg["reasoning_content"]
        if tcs:
            am["tool_calls"] = tcs
        messages.append(am)
        if not tcs:
            final_text = content
            if fr == "length" and not content.strip():
                st["truncated_stop"] = True
            else:
                st["final_normal"] = fr != "length"
            return st, final_text
        for tc in tcs:
            st["tool_calls_total"] += 1
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            raw = fn.get("arguments")
            try:
                if isinstance(raw, dict):
                    args = raw
                else:
                    args = json.loads(raw) if (raw or "").strip() else {}
                if not isinstance(args, dict):
                    raise ValueError("not an object")
                perr = None
            except Exception as e:
                args, perr = None, f"error: arguments are not valid JSON: {e}"
            if perr:
                res = perr
            elif name not in allowed:
                res = f"error: unknown tool '{name}'; available tools: {', '.join(sorted(allowed))}"
            else:
                try:
                    res = str(execute_tool(name, args, workdir, state))
                except Exception as e:  # execute_tool should never raise
                    res = f"error: tool crashed: {type(e).__name__}: {e}"
            if res.startswith("error"):
                st["tool_errors"] += 1
            messages.append({"role": "tool", "tool_call_id": tc.get("id") or "", "content": res})
    return st, final_text  # step limit


def run_task(task, name, n, outdir):
    t0 = time.time()
    workdir = os.path.join(outdir, "work", f"{name}-np{n}", task["id"])
    st, final_text, passed, note = {}, "", False, ""
    try:
        st, final_text = run_agent(task, workdir)
        try:
            passed, note = task["grade"](workdir, final_text)
            passed = bool(passed)
        except Exception as e:
            passed, note = False, f"grade crashed: {type(e).__name__}: {e}"[:200]
    except Exception as e:
        st = st or {}
        st.setdefault("err", ("request_error", f"task crashed: {type(e).__name__}: {e}"[:200]))
        note = st["err"][1]
    if st.get("err"):
        note = (note + " | " if note else "") + st["err"][1]
    if passed:
        outcome = "pass"
    elif st.get("err"):
        outcome = st["err"][0]
    elif st.get("any_length_stop") and (not st.get("final_normal") or not final_text.strip()):
        outcome = "truncated"
    elif st.get("truncated_stop"):
        outcome = "truncated"
    elif not st.get("final_normal"):
        outcome = "step_limit"
    else:
        outcome = "capability"
    row = {"model": name, "np": n, "task": task["id"], "category": task["category"], "outcome": outcome,
           "passed": passed, "note": note, "steps": st.get("steps", 0),
           "tool_calls_total": st.get("tool_calls_total", 0), "tool_errors": st.get("tool_errors", 0),
           "wall_s": round(time.time() - t0, 2), "completion_tokens": st.get("completion_tokens", 0),
           "prompt_tokens": st.get("prompt_tokens", 0), "any_length_stop": st.get("any_length_stop", False),
           "max_reasoning_chars": st.get("max_reasoning_chars", 0), "retries": st.get("retries", 0),
           "gen_tps_median": med(st.get("gen", [])), "prompt_tps_median": med(st.get("prm", [])),
           "final_text_head": (final_text or "")[:300]}
    with LOCK:
        with open(os.path.join(outdir, "results.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"  {name} np{n} {task['id']} {outcome} steps={row['steps']} {row['wall_s']}s {note[:60]}", flush=True)
    return row


def run_level_tasks(name, n, outdir, pw):
    """Run all TASKS with n workers; returns (rows, wall_s, energy_j, junction_max, vram_max)."""
    pw.reset_peaks()
    j0 = pw.read()[0]; t0 = time.time()
    rows = []

    def one(task):
        try:
            return run_task(task, name, n, outdir)
        except Exception as e:  # last resort
            print(f"  task {task.get('id')} crashed: {e}", flush=True)
            return None
    with ThreadPoolExecutor(max_workers=n) as ex:
        rows = [r for r in ex.map(one, TASKS) if r]
    j1, jmax = pw.read()
    return rows, time.time() - t0, j1 - j0, jmax, pw.vmax


def make_summary(name, n, ctx, rows, wall, energy, jmax, vmax, build_info):
    passed = sum(r["passed"] for r in rows); total = len(TASKS)
    toks = sum(r["completion_tokens"] for r in rows)
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    cats = sorted({t["category"] for t in TASKS})
    return {"model": name, "np": n, "ctx": ctx, "passed": passed, "total": total, "outcomes": outcomes,
            "passed_first_try": sum(1 for r in rows if r["passed"] and not r.get("retries")),
            "passed_after_retry": sum(1 for r in rows if r["passed"] and r.get("retries")),
            "retries_total": sum(r.get("retries", 0) for r in rows),
            "by_category": {c: f"{sum(r['passed'] for r in rows if r['category'] == c)}/"
                                f"{sum(1 for t in TASKS if t['category'] == c)}" for c in cats},
            "wall_s": round(wall, 1), "energy_j": round(energy, 1), "energy_wh": round(energy / 3600, 3),
            "tokens_total": toks, "tokens_per_j": round(toks / energy, 3) if energy > 0 else None,
            "energy_per_pass_j": round(energy / max(1, passed), 1),
            "passed_per_wh": round(passed / (energy / 3600), 2) if energy > 0 else None,
            "tasks_per_hour": round(total / wall * 3600, 1) if wall > 0 else None,
            "vram_max_mib": vmax, "junction_max_c": jmax,
            "gen_tps_median": med([r["gen_tps_median"] for r in rows]),
            "prompt_tps_median": med([r["prompt_tps_median"] for r in rows]), "build_info": build_info}


def stop_server(proc):
    proc.terminate()
    try:
        proc.wait(30)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(10)
        except Exception:
            pass


def cooldown():
    if TJ is None:
        time.sleep(60); return
    t0 = time.time()
    while time.time() - t0 < 1800:
        try:
            if int(open(TJ).read()) // 1000 <= 65:
                return
        except Exception:
            time.sleep(60); return
        time.sleep(5)


def run_level(model, name, n, outdir, pw):
    CURRENT_MODEL[0] = name
    ctx = CTX[n]
    log = open(os.path.join(outdir, f"server-{name}-np{n}.log"), "w")
    proc = None
    try:
        proc = subprocess.Popen([BIN, "-m", model, "-ngl", "999", "-fa", "on", "-c", str(ctx), "-np", str(n),
                                 "--jinja", "--host", "127.0.0.1", "--port", str(PORT)],
                                stdout=log, stderr=subprocess.STDOUT)
        if wait_health(proc, 600) is None:
            return {"model": name, "np": n, "ctx": ctx, "error": "server failed to start (see server log)"}
        build_info = None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/props", timeout=10) as r:
                props = json.load(r)
            with open(os.path.join(outdir, f"props-{name}-np{n}.json"), "w") as f:
                json.dump(props, f, ensure_ascii=False, indent=1)
            build_info = props.get("build_info")
        except Exception as e:
            print(f"  props failed: {e}", flush=True)
        rows, wall, energy, jmax, vmax = run_level_tasks(name, n, outdir, pw)
        return make_summary(name, n, ctx, rows, wall, energy, jmax, vmax, build_info)
    except Exception as e:
        return {"model": name, "np": n, "ctx": ctx, "error": f"{type(e).__name__}: {e}"[:300]}
    finally:
        if proc is not None:
            try:
                stop_server(proc)
            except Exception:
                pass
        log.close()


def main():
    global TASKS, TOOL_SCHEMAS, execute_tool
    outdir = sys.argv[1]; models = sys.argv[2:]
    os.makedirs(outdir, exist_ok=True)
    import agentbench_tasks as at
    TASKS, TOOL_SCHEMAS, execute_tool = at.TASKS, at.TOOL_SCHEMAS, at.execute_tool
    pw = Power(); out = []
    for m in models:
        name = os.path.basename(m).replace(".gguf", "")
        for n in LEVELS:
            print(f"=== {name} np{n} {time.strftime('%H:%M:%S')}", flush=True)
            try:
                s = run_level(m, name, n, outdir, pw)
            except Exception as e:
                s = {"model": name, "np": n, "error": f"{type(e).__name__}: {e}"[:300]}
            out.append(s)
            with open(os.path.join(outdir, "summary.json"), "w") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
            print(json.dumps(s, ensure_ascii=False), flush=True)
            try:
                cooldown()
            except Exception:
                time.sleep(60)
    try:
        pw.on = False
    except Exception:
        pass


def selftest():
    import tempfile
    global TASKS, TOOL_SCHEMAS, execute_tool, chat
    out = tempfile.mkdtemp(prefix="agentbench-dry-")
    TOOL_SCHEMAS = {"echo": {"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}}

    def exec_fake(name, args, workdir, state):
        return "error: nope" if args.get("bad") else "ok:" + json.dumps(args)
    execute_tool = exec_fake

    def mk(i, steps):
        return {"id": i, "category": "c1" if i != "steps" else "c2", "system": "s", "prompt": i, "tools": ["echo"],
                "setup": lambda wd: None, "max_steps": steps, "max_tokens": 100,
                "grade": lambda wd, ft: ("DONE" in ft, "graded")}
    TASKS = [mk("pass", 4), mk("trunc", 4), mk("steps", 2)]

    def fake_chat(body, timeout=600):
        which = body["messages"][1]["content"]
        nres = sum(1 for m in body["messages"] if m["role"] == "tool")
        usage = {"completion_tokens": 10, "prompt_tokens": 20}
        tm = {"predicted_per_second": 30.0, "prompt_per_second": 300.0}
        tc = [{"id": "c1", "type": "function", "function": {"name": "echo", "arguments": "{\"x\": 1}"}}]

        def r(msg, fr):
            return {"choices": [{"message": msg, "finish_reason": fr}], "usage": usage, "timings": tm}
        if which == "pass":
            return r({"content": "", "tool_calls": tc}, "tool_calls") if nres == 0 else r({"content": "DONE"}, "stop")
        if which == "trunc":
            return r({"content": "", "reasoning_content": "x" * 50}, "length")
        return r({"content": "", "tool_calls": tc}, "tool_calls")
    chat = fake_chat
    pw = Power()
    rows, wall, energy, jmax, vmax = run_level_tasks("fake", 2, out, pw)
    s = make_summary("fake", 2, CTX[2], rows, wall, energy, jmax, vmax, "dry")
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump([s], f)
    got = {r["task"]: r["outcome"] for r in rows}
    assert got == {"pass": "pass", "trunc": "truncated", "steps": "step_limit"}, got
    lines = [json.loads(l) for l in open(os.path.join(out, "results.jsonl"), encoding="utf-8")]
    assert len(lines) == 3 and json.load(open(os.path.join(out, "summary.json")))[0]["passed"] == 1
    p = next(r for r in lines if r["task"] == "pass")
    assert p["tool_calls_total"] == 1 and p["steps"] == 2 and p["gen_tps_median"] == 30.0, p
    assert s["outcomes"] == {"pass": 1, "truncated": 1, "step_limit": 1}, s["outcomes"]

    def err_chat(body, timeout=600):
        raise ApiError("http", 400, "request exceeds the available context size")
    chat = err_chat
    r = run_task(TASKS[0], "fake", 2, out)
    assert r["outcome"] == "context_overflow", r
    print("DRYRUN OK", out, flush=True)


if __name__ == "__main__":
    if DRY:
        selftest()
    else:
        main()
