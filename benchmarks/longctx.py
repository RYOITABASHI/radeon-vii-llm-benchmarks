import json, threading, time, urllib.request

KEY = open("/etc/llm-box/llama-api-key").read().strip()
URL = "http://<LLM_BOX_TAILNET_IP>:8080/v1/chat/completions"
NEEDLE = "検証用の合言葉は『蒼い鯨-7421』です。この合言葉は重要なので覚えてください。"
FILLER = ("第{n}項。本項は検証用の埋め草テキストである。春日部の小さな工房では、"
          "木材と金属を組み合わせた教材キットを組み立て、子どもたちが自分で考えて手を動かす授業を行っている。"
          "記録係は作業の順序と結果をそのつどノートに書き留め、あとから誰が読んでも再現できるようにしている。")

def build(target_tokens):
    # ~2.2 chars/token for this Japanese filler (rough); verified against usage afterwards
    chars = int(target_tokens * 2.2)
    parts, total, n = [], 0, 0
    half = chars // 2
    while total < half:
        s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
    parts.append(NEEDLE)
    while total < chars:
        s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
    body = "\n".join(parts)
    return ("以下は長い文書です。読んだうえで、最後の質問に答えてください。\n\n" + body +
            "\n\n質問：文書の途中にあった検証用の合言葉を、そのまま答えてください。合言葉だけを答えること。")

def call(prompt, tag):
    body = {"messages": [{"role": "user", "content": prompt}],
            "max_tokens": 120, "temperature": 0}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {KEY}"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=1800) as r:
        d = json.load(r)
    wall = time.time() - t0
    tm = d.get("timings", {})
    msg = d["choices"][0]["message"]
    ans = (msg.get("content") or "") + (msg.get("reasoning_content") or "")
    return {"tag": tag, "wall_s": round(wall, 1),
            "prompt_tokens": d.get("usage", {}).get("prompt_tokens"),
            "prompt_tps": round(tm.get("prompt_per_second", 0), 1),
            "prompt_ms": round(tm.get("prompt_ms", 0)),
            "gen_tps": round(tm.get("predicted_per_second", 0), 1),
            "needle_ok": "蒼い鯨-7421" in ans or "青い鯨-7421" in ans,
            "answer_head": ans[:80]}

results = []
for target in (4000, 16000, 32000, 60000):
    r = call(build(target), f"single-{target}")
    print(json.dumps(r, ensure_ascii=False), flush=True)
    results.append(r)

# 2-parallel at 32K
prompt32 = build(32000)
out = [None, None]
def w(i):
    out[i] = call(prompt32, f"parallel32-{i}")
ts = [threading.Thread(target=w, args=(i,)) for i in range(2)]
t0 = time.time()
for t in ts: t.start()
for t in ts: t.join()
for r in out:
    r["wall_note"] = "concurrent pair, wall measured per call"
    print(json.dumps(r, ensure_ascii=False), flush=True)
    results.append(r)

json.dump(results, open("/home/llm/ev/longctx-results.json", "w"), ensure_ascii=False, indent=1)
print("ALL DONE", flush=True)
