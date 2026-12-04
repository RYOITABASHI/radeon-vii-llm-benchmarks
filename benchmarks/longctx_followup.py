import json, subprocess, threading, time, urllib.request

KEY = open("/etc/llm-box/llama-api-key").read().strip()
URL = "http://<LLM_BOX_TAILNET_IP>:8080/v1/chat/completions"
NEEDLE = "検証用の合言葉は『蒼い鯨-7421』です。この合言葉は重要なので覚えてください。"
FILLER = ("第{n}項。本項は検証用の埋め草テキストである。春日部の小さな工房では、"
          "木材と金属を組み合わせた教材キットを組み立て、子どもたちが自分で考えて手を動かす授業を行っている。"
          "記録係は作業の順序と結果をそのつどノートに書き留め、あとから誰が読んでも再現できるようにしている。")
RATIO = 1.45  # measured chars/token from the main run
Q1 = "\n\n質問：文書の途中にあった検証用の合言葉を、そのまま答えてください。合言葉だけを答えること。"
Q2 = "\n\n質問：文書の第10項には何が書かれていましたか。短く答えてください。"

def build(target_tokens, question):
    chars = int(target_tokens * RATIO)
    parts, total, n = [], 0, 0
    half = chars // 2
    while total < half:
        s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
    parts.append(NEEDLE)
    while total < chars:
        s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
    return ("以下は長い文書です。読んだうえで、最後の質問に答えてください。\n\n" +
            "\n".join(parts) + question)

def call(prompt, tag):
    body = {"messages": [{"role": "user", "content": prompt}],
            "max_tokens": 120, "temperature": 0}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {KEY}"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=1800) as r:
        d = json.load(r)
    tm = d.get("timings", {})
    msg = d["choices"][0]["message"]
    ans = (msg.get("content") or "") + (msg.get("reasoning_content") or "")
    return {"tag": tag, "wall_s": round(time.time() - t0, 1),
            "prompt_tokens": d.get("usage", {}).get("prompt_tokens"),
            "prompt_tps": round(tm.get("prompt_per_second", 0), 1),
            "prompt_ms": round(tm.get("prompt_ms", 0)),
            "gen_tps": round(tm.get("predicted_per_second", 0), 1),
            "needle_ok": "蒼い鯨-7421" in ans or "青い鯨-7421" in ans}

# wait for the main run to finish
for _ in range(180):
    if subprocess.run(["pgrep", "-f", "longctx.py"], capture_output=True).returncode != 0:
        break
    time.sleep(10)
print("main run finished, followup starting", flush=True)

results = []
# cache reuse at true 32K: cold -> same body, different question -> identical repeat
p_q1 = build(32000, Q1)
p_q2 = build(32000, Q2)
for tag, p in (("cache-cold-32k", p_q1), ("cache-sharedprefix-32k", p_q2), ("cache-identical-32k", p_q1)):
    r = call(p, tag)
    print(json.dumps(r, ensure_ascii=False), flush=True)
    results.append(r)
# true 60K single
r = call(build(60000, Q1), "single-60000-true")
print(json.dumps(r, ensure_ascii=False), flush=True)
results.append(r)
# parallel 32K if the main run did not produce it
try:
    main = json.load(open("/home/llm/ev/longctx-results.json"))
    have_par = any(x["tag"].startswith("parallel32") for x in main)
except Exception:
    have_par = False
if not have_par:
    out = [None, None]
    def w(i):
        out[i] = call(p_q1, f"parallel32-{i}")
    ts = [threading.Thread(target=w, args=(i,)) for i in range(2)]
    for t in ts: t.start()
    for t in ts: t.join()
    for r in out:
        print(json.dumps(r, ensure_ascii=False), flush=True)
        results.append(r)
json.dump(results, open("/home/llm/ev/longctx-followup-results.json", "w"), ensure_ascii=False, indent=1)
print("FOLLOWUP DONE", flush=True)
