import json, time, urllib.request

KEY = open("/etc/llm-box/llama-api-key").read().strip()
URL = "http://<LLM_BOX_TAILNET_IP>:8080/v1/chat/completions"
NEEDLE = "検証用の合言葉は『蒼い鯨-7421』です。この合言葉は重要なので覚えてください。"
FILLER = ("第{n}項。本項は検証用の埋め草テキストである。春日部の小さな工房では、"
          "木材と金属を組み合わせた教材キットを組み立て、子どもたちが自分で考えて手を動かす授業を行っている。"
          "記録係は作業の順序と結果をそのつどノートに書き留め、あとから誰が読んでも再現できるようにしている。")
chars = int(60000 * 1.45)
parts, total, n = [], 0, 0
half = chars // 2
while total < half:
    s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
parts.append(NEEDLE)
while total < chars:
    s = FILLER.format(n=n); parts.append(s); total += len(s); n += 1
last_item = n - 1
prompt = ("以下は長い文書です。読んだうえで、最後の質問に答えてください。\n\n" + "\n".join(parts) +
          f"\n\n質問：合言葉と、文書の最後の項の番号（第○項）を答えてください。簡潔に。")
body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 300, "temperature": 0}
req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json",
                                      "Authorization": f"Bearer {KEY}"})
t0 = time.time()
with urllib.request.urlopen(req, timeout=1800) as r:
    d = json.load(r)
msg = d["choices"][0]["message"]
content = msg.get("content") or ""
reason = msg.get("reasoning_content") or ""
tm = d.get("timings", {})
print("prompt_tokens:", d.get("usage", {}).get("prompt_tokens"),
      "prompt_ms:", round(tm.get("prompt_ms", 0)),
      "completion_tokens:", d.get("usage", {}).get("completion_tokens"),
      "finish:", d["choices"][0].get("finish_reason"),
      "wall_s:", round(time.time() - t0, 1), "last_item_expected:", last_item)
print("--- reasoning head ---")
print(reason[:400])
print("--- content ---")
print(content[:600])
# crude loop detector: repeated 20-char chunks in content+reasoning tail
text = content + reason
chunks = [text[i:i+20] for i in range(0, max(0, len(text)-20), 20)]
if chunks:
    dup = 1 - len(set(chunks)) / len(chunks)
    print("dup20 ratio:", round(dup, 3), "len:", len(text))
