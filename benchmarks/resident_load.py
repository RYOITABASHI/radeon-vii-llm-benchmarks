import json, threading, time, urllib.request

KEY = open("/etc/llm-box/llama-api-key").read().strip()
URL = "http://<LLM_BOX_TAILNET_IP>:8080/v1/chat/completions"
DUR = 600
PROMPT = ("日本の製造業の歴史について、江戸時代の手工業から明治の殖産興業、戦後の高度成長、"
          "バブル崩壊後の変化まで、時代ごとの特徴と転機を詳しく論じてください。")

def worker(n, stats):
    t0 = time.time()
    while time.time() - t0 < DUR:
        body = {"messages": [{"role": "user", "content": PROMPT}],
                "max_tokens": 1200, "temperature": 0.6}
        req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {KEY}"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                d = json.load(r)
            stats[n] += d.get("usage", {}).get("completion_tokens", 0)
        except Exception as e:
            print(f"worker{n} error: {e}", flush=True)

stats = [0, 0]
ts = [threading.Thread(target=worker, args=(i, stats)) for i in range(2)]
print(f"load start {time.strftime('%H:%M:%S')}", flush=True)
for t in ts: t.start()
for t in ts: t.join()
print(f"load end {time.strftime('%H:%M:%S')} tokens={stats}", flush=True)
