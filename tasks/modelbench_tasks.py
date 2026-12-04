#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fixed, auto-gradable task set for comparing local LLMs (llama-server, --jinja).

Stdlib only. Python 3.9+ compatible.

Each task: id, category, messages, tools, max_tokens, grade(msg) -> (bool, note).
`msg` is the parsed response message: {"content": str|None, "tool_calls": list|None}.
"""
import json
import re
import signal

SYS_TOOL = "You are a phone assistant. Use tools when an action is required."


# ---------------------------------------------------------------- helpers
def _text(msg):
    c = (msg or {}).get("content") or ""
    if not isinstance(c, str):
        c = str(c)
    # drop hidden reasoning blocks if present
    c = re.sub(r"<think>.*?</think>", "", c, flags=re.S)
    if "</think>" in c:
        c = c.split("</think>", 1)[1]
    return c.strip()


def _calls(msg):
    """-> list of (name, args_dict). Raises on unparsable arguments."""
    out = []
    for tc in (msg or {}).get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw = fn.get("arguments")
        if isinstance(raw, dict):
            args = raw
        elif raw in (None, ""):
            args = {}
        else:
            args = json.loads(raw)
        if not isinstance(args, dict):
            raise ValueError("arguments is not an object")
        out.append((fn.get("name"), args))
    return out


def _norm(s):
    return re.sub(r"\s+", " ", str(s)).strip().casefold()


def _first_json_object(text):
    t = re.sub(r"```(?:json|JSON)?", "", text)
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", t):
        try:
            obj, _ = dec.raw_decode(t[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _val_eq(got, exp):
    if isinstance(exp, bool):
        return got is exp
    if isinstance(exp, (int, float)):
        if isinstance(got, bool):
            return False
        if isinstance(got, str):
            try:
                got = float(got.replace(",", ""))
            except ValueError:
                return False
        return isinstance(got, (int, float)) and abs(float(got) - float(exp)) < 1e-9
    if isinstance(exp, str):
        return isinstance(got, str) and _norm(got) == _norm(exp)
    return got == exp


def _graded_json(msg, expected, strip_san=()):
    obj = _first_json_object(_text(msg))
    if obj is None:
        return False, "no JSON object found"
    if set(obj.keys()) != set(expected.keys()):
        return False, "keys mismatch: %s" % sorted(obj.keys())
    for k, exp in expected.items():
        got = obj[k]
        if k in strip_san and isinstance(got, str):
            got = re.sub(r"さん$", "", got.strip())
        if not _val_eq(got, exp):
            return False, "field %s: got %r expected %r" % (k, got, exp)
    return True, "ok"


def _safe(fn):
    def wrapper(msg):
        try:
            return fn(msg)
        except Exception as e:  # grade must never raise
            return False, "grader error: %r" % (e,)
    return wrapper


def _tc(name, args):
    return {"id": "call_1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def _tool(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required}}}


TOOLS = [
    _tool("get_weather", "Get the current weather for a city.",
          {"city": {"type": "string", "description": "City name"}}, ["city"]),
    _tool("set_alarm", "Set an alarm clock.",
          {"time": {"type": "string", "description": "24-hour time HH:MM"},
           "label": {"type": "string", "description": "Alarm label"}}, ["time", "label"]),
    _tool("send_message", "Send a text message to a contact or memo.",
          {"to": {"type": "string", "description": "Recipient or memo name"},
           "text": {"type": "string", "description": "Message body"}}, ["to", "text"]),
    _tool("search_files", "Search files by keyword inside a folder.",
          {"query": {"type": "string", "description": "Search keyword"},
           "folder": {"type": "string", "description": "Folder name"}}, ["query", "folder"]),
    _tool("get_battery_status", "Get the battery level and charging state.", {}, []),
]


def _tool_msgs(user):
    return [{"role": "system", "content": SYS_TOOL}, {"role": "user", "content": user}]


# ---------------------------------------------------------------- graders
@_safe
def g_t01(msg):
    c = _calls(msg)
    if len(c) != 1:
        return False, "expected 1 tool call, got %d" % len(c)
    name, a = c[0]
    if name != "get_weather":
        return False, "wrong tool %s" % name
    if _norm(a.get("city", "")) not in ("osaka", "大阪", "大阪市"):
        return False, "bad city %r" % a.get("city")
    return True, "ok"


@_safe
def g_t02(msg):
    c = _calls(msg)
    if len(c) != 1 or c[0][0] != "set_alarm":
        return False, "expected single set_alarm, got %s" % [x[0] for x in c]
    a = c[0][1]
    t = str(a.get("time", "")).strip()
    if t not in ("06:45", "6:45"):
        return False, "bad time %r" % t
    if _norm(a.get("label", "")) != "ジム":
        return False, "bad label %r" % a.get("label")
    return True, "ok"


@_safe
def g_t03(msg):
    c = _calls(msg)
    if len(c) != 1 or c[0][0] != "send_message":
        return False, "expected single send_message, got %s" % [x[0] for x in c]
    a = c[0][1]
    to = _norm(a.get("to", "")).replace(" ", "")
    if "keep" not in to:
        return False, "bad recipient %r" % a.get("to")
    if "牛乳と卵を買う" not in str(a.get("text", "")):
        return False, "bad text %r" % a.get("text")
    return True, "ok"


@_safe
def g_t04(msg):
    if (msg or {}).get("tool_calls"):
        return False, "tool was called but none needed"
    if "paris" not in _text(msg).casefold() and "パリ" not in _text(msg):
        return False, "answer lacks Paris"
    return True, "ok"


@_safe
def g_t05(msg):
    c = _calls(msg)
    if len(c) != 1 or c[0][0] != "search_files":
        return False, "expected single search_files, got %s" % [x[0] for x in c]
    a = c[0][1]
    if _norm(a.get("query", "")) != "invoice":
        return False, "bad query %r" % a.get("query")
    if _norm(a.get("folder", "")).strip("/~") not in ("downloads", "download"):
        return False, "bad folder %r" % a.get("folder")
    return True, "ok"


@_safe
def g_t06(msg):
    return _graded_json(msg, {"name": "田中太郎", "date": "2024-03-15", "city": "東京", "fee_yen": 3500})


@_safe
def g_t07(msg):
    return _graded_json(msg, {"order_id": "A-1042", "quantity": 3, "item": "USB-C cable",
                              "city": "Berlin", "total": 27.5, "currency": "EUR"})


@_safe
def g_t08(msg):
    return _graded_json(msg, {"time": "15:30", "place": "渋谷", "person": "山田", "topic": "予算見直し"},
                        strip_san=("person",))


@_safe
def g_t09(msg):
    t = _text(msg)
    t = re.sub(r"^```\w*\n|\n```$", "", t).strip()
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if len(lines) != 3:
        return False, "expected 3 lines, got %d" % len(lines)
    for ln in lines:
        if not ln.startswith("- ") or len(ln.strip()) <= 2:
            return False, "bad bullet %r" % ln
    return True, "ok"


@_safe
def g_t10(msg):
    t = _text(msg)
    if "\n" in t:
        return False, "multiple lines"
    if "llm-box" not in t:
        return False, "missing llm-box"
    if not t.endswith("。") or t.count("。") != 1:
        return False, "must end with exactly one 。"
    if not re.search(r"[぀-ヿ一-鿿]", t):
        return False, "not Japanese"
    return True, "ok"


def _answer_int(msg):
    t = _text(msg)
    m = re.findall(r"ANSWER:\s*\**\s*(-?[\d,]+)", t)
    if not m:
        return None
    return int(m[-1].replace(",", ""))


@_safe
def g_t11(msg):
    v = _answer_int(msg)
    return (v == 410, "got %r expected 410" % (v,))


@_safe
def g_t12(msg):
    v = _answer_int(msg)
    return (v == 48, "got %r expected 48" % (v,))


_SAFE_BUILTINS = {n: __builtins__[n] if isinstance(__builtins__, dict) else getattr(__builtins__, n)
                  for n in ("len", "range", "set", "list", "dict", "tuple", "str", "int", "bool",
                            "enumerate", "zip", "isinstance", "sorted", "min", "max", "sum", "any",
                            "all", "abs", "reversed", "map", "filter", "float", "ord", "chr",
                            "ValueError", "Exception", "TypeError", "KeyError", "IndexError",
                            "type", "repr", "frozenset", "hash", "next", "iter")}
_FORBIDDEN = ("import os", "subprocess", "open(", "__import__", "eval(", "exec(", "import ")


def _extract_code(text, fname):
    blocks = re.findall(r"```(?:python|py|Python)?[ \t]*\n(.*?)```", text, flags=re.S)
    for b in blocks:
        if "def " + fname in b:
            return b
    if "def " + fname in text:
        return text
    return None


class _Timeout(Exception):
    pass


def _run_code(msg, fname, checks):
    text = _text(msg)
    code = _extract_code(text, fname)
    if code is None:
        return False, "no code with def %s" % fname
    for bad in _FORBIDDEN:
        if bad in code:
            return False, "forbidden token %r" % bad
    ns = {"__builtins__": dict(_SAFE_BUILTINS)}
    use_alarm = hasattr(signal, "SIGALRM")
    if use_alarm:
        def _h(signum, frame):
            raise _Timeout()
        signal.signal(signal.SIGALRM, _h)
        signal.alarm(5)
    try:
        exec(code, ns)
        fn = ns.get(fname)
        if not callable(fn):
            return False, "function not defined"
        for i, (args, exp) in enumerate(checks):
            got = fn(*args)
            if got is not exp and got != exp:
                return False, "case %d: got %r expected %r" % (i, got, exp)
            if isinstance(exp, bool) and not isinstance(got, bool):
                return False, "case %d: not a bool" % i
    except _Timeout:
        return False, "timeout"
    except Exception as e:
        return False, "exception %r" % (e,)
    finally:
        if use_alarm:
            signal.alarm(0)
    return True, "ok"


@_safe
def g_t13(msg):
    checks = [(("00:00",), True), (("23:59",), True), (("07:05",), True),
              (("24:00",), False), (("12:60",), False), (("7:05",), False),
              (("12:5",), False), (("ab:cd",), False), (("",), False), (("12-30",), False)]
    return _run_code(msg, "is_valid_hhmm", checks)


@_safe
def g_t14(msg):
    checks = [(([1, 2, 1, 3, 2],), [1, 2, 3]), ((["b", "a", "b", "c", "a"],), ["b", "a", "c"]),
              (([],), []), (([5, 5, 5],), [5]), (([3, 1, 2],), [3, 1, 2]),
              (([1, "1", 1],), [1, "1"])]
    ok, note = _run_code(msg, "dedupe_keep_order", checks)
    if ok:
        # input must not be mutated
        code = _extract_code(_text(msg), "dedupe_keep_order")
        ns = {"__builtins__": dict(_SAFE_BUILTINS)}
        exec(code, ns)
        src = [1, 2, 1]
        ns["dedupe_keep_order"](src)
        if src != [1, 2, 1]:
            return False, "input mutated"
    return ok, note


@_safe
def g_t15(msg):
    t = _text(msg)
    if "\n" in t:
        return False, "multiple lines"
    if len(t) == 0 or len(t) > 60:
        return False, "length %d not in 1..60" % len(t)
    for kw in ("バッテリー", "通知"):
        if kw not in t:
            return False, "missing keyword %s" % kw
    return True, "ok"


# ---------------------------------------------------------------- tasks
_PARA = ("最近のスマートフォンは高機能になった一方で、バッテリーの消耗が早いという不満が多い。"
         "原因の一つは、多くのアプリがバックグラウンドで通知を受け取り続けることである。"
         "不要な通知をオフにし、画面の明るさを下げるだけで、バッテリーの持ちは大きく改善する。")

TASKS = [
    {"id": "t01", "category": "tool_call",
     "messages": _tool_msgs("大阪の今の天気を教えて。"),
     "tools": TOOLS, "max_tokens": 1024, "grade": g_t01},
    {"id": "t02", "category": "tool_call",
     "messages": _tool_msgs("Set an alarm for 06:45 with the label \"ジム\"."),
     "tools": TOOLS, "max_tokens": 1024, "grade": g_t02},
    {"id": "t03", "category": "tool_call",
     "messages": _tool_msgs("LINE Keepメモに「牛乳と卵を買う」と送って。"),
     "tools": TOOLS, "max_tokens": 1024, "grade": g_t03},
    {"id": "t04", "category": "tool_call",
     "messages": _tool_msgs("What is the capital of France? Answer directly in one short sentence."),
     "tools": TOOLS, "max_tokens": 1024, "grade": g_t04},
    {"id": "t05", "category": "tool_call",
     "messages": _tool_msgs("Search the Downloads folder for files matching \"invoice\"."),
     "tools": TOOLS, "max_tokens": 1024, "grade": g_t05},
    {"id": "t06", "category": "json_extraction",
     "messages": [{"role": "user", "content":
                   "次の文から情報を抽出し、JSONオブジェクトだけを出力してください。キーは name, date, city, fee_yen の4つ。"
                   "date は YYYY-MM-DD 形式、fee_yen は整数（円の数値のみ）。\n\n"
                   "文: 田中太郎さんは2024年3月15日に東京で開催されるイベントに参加し、参加費は3,500円を支払いました。"}],
     "tools": None, "max_tokens": 1024, "grade": g_t06},
    {"id": "t07", "category": "json_extraction",
     "messages": [{"role": "user", "content":
                   "Extract fields from the text and output only a JSON object with exactly these keys: "
                   "order_id (string), quantity (integer), item (string), city (string), total (number), currency (string).\n\n"
                   "Text: Order #A-1042: 3 units of USB-C cable shipped to Berlin on 2025-01-09, total 27.50 EUR."}],
     "tools": None, "max_tokens": 1024, "grade": g_t07},
    {"id": "t08", "category": "json_extraction",
     "messages": [{"role": "user", "content":
                   "次の文から情報を抽出し、JSONオブジェクトだけを出力してください。キーは time, place, person, topic の4つ。"
                   "time は24時間表記の HH:MM、person は敬称（さん）を除いた名字、topic は議題の語句のみ。\n\n"
                   "文: 明日の午後3時30分に渋谷で山田さんと会議。議題は予算見直し。"}],
     "tools": None, "max_tokens": 1024, "grade": g_t08},
    {"id": "t09", "category": "instruction_following",
     "messages": [{"role": "user", "content":
                   "Name three fruits. Answer with exactly 3 lines, each line starting with '- ' (dash and space), "
                   "and output nothing else: no intro, no outro, no blank lines."}],
     "tools": None, "max_tokens": 1024, "grade": g_t09},
    {"id": "t10", "category": "instruction_following",
     "messages": [{"role": "user", "content":
                   "llm-box とは、自宅に置いて自分専用のローカルLLMを動かす小型サーバーのことです。"
                   "llm-box を説明する文を、日本語で1文だけ書いてください。文中に「llm-box」という単語をそのまま含め、"
                   "文末は「。」で終えてください。改行や前置きは不要です。"}],
     "tools": None, "max_tokens": 1024, "grade": g_t10},
    {"id": "t11", "category": "reasoning_math",
     "messages": [{"role": "user", "content":
                   "A shop sells pens at 120 yen each and notebooks at 250 yen each. Mika buys 7 pens and 3 notebooks "
                   "and pays with a 2000 yen bill. How many yen of change does she get? "
                   "Put the final answer on the last line as ANSWER: <integer>"}],
     "tools": None, "max_tokens": 2048, "grade": g_t11},
    {"id": "t12", "category": "reasoning_math",
     "messages": [{"role": "user", "content":
                   "A father is exactly 4 times as old as his son. In 6 years, the father will be exactly 3 times as old "
                   "as his son. How old is the father now? "
                   "Put the final answer on the last line as ANSWER: <integer>"}],
     "tools": None, "max_tokens": 2048, "grade": g_t12},
    {"id": "t13", "category": "code",
     "messages": [{"role": "user", "content":
                   "Write a Python function `def is_valid_hhmm(s: str) -> bool` that returns True only if s is a valid "
                   "24-hour time written exactly as HH:MM (two digits, colon, two digits; hours 00-23, minutes 00-59), "
                   "otherwise False. Do not use any imports. Reply with a single ```python code block containing only the function."}],
     "tools": None, "max_tokens": 2048, "grade": g_t13},
    {"id": "t14", "category": "code",
     "messages": [{"role": "user", "content":
                   "Write a Python function `def dedupe_keep_order(xs: list) -> list` that returns a new list with duplicate "
                   "elements removed, keeping the first occurrence of each element and the original order. Elements are hashable; "
                   "1 and \"1\" are different elements. Do not modify the input list. Do not use any imports. "
                   "Reply with a single ```python code block containing only the function."}],
     "tools": None, "max_tokens": 2048, "grade": g_t14},
    {"id": "t15", "category": "summary_constraint",
     "messages": [{"role": "user", "content":
                   "次の文章を日本語で60文字以内（句読点を含む）の1文に要約してください。要約には「バッテリー」と「通知」"
                   "の2語をそのまま含めてください。要約文だけを出力してください。\n\n" + _PARA}],
     "tools": None, "max_tokens": 1024, "grade": g_t15},
]


# ---------------------------------------------------------------- self test
def _m(content=None, calls=None):
    return {"content": content, "tool_calls": calls}


def self_test():
    good = {
        "t01": _m(None, [_tc("get_weather", {"city": "Osaka"})]),
        "t02": _m(None, [_tc("set_alarm", {"time": "06:45", "label": "ジム"})]),
        "t03": _m(None, [_tc("send_message", {"to": "LINE Keep", "text": "牛乳と卵を買う"})]),
        "t04": _m("The capital of France is Paris."),
        "t05": _m(None, [_tc("search_files", {"query": "invoice", "folder": "Downloads"})]),
        "t06": _m('```json\n{"name": "田中太郎", "date": "2024-03-15", "city": "東京", "fee_yen": 3500}\n```'),
        "t07": _m('{"order_id": "A-1042", "quantity": 3, "item": "USB-C cable", "city": "Berlin", "total": 27.5, "currency": "EUR"}'),
        "t08": _m('{"time": "15:30", "place": "渋谷", "person": "山田", "topic": "予算見直し"}'),
        "t09": _m("- apple\n- banana\n- orange"),
        "t10": _m("llm-boxは自宅で自分専用のローカルLLMを動かす小型サーバーです。"),
        "t11": _m("7*120=840, 3*250=750, total 1590, change 410.\nANSWER: 410"),
        "t12": _m("s=12, father=48.\nANSWER: 48"),
        "t13": _m("```python\ndef is_valid_hhmm(s: str) -> bool:\n"
                  "    if len(s) != 5 or s[2] != ':':\n        return False\n"
                  "    h, m = s[:2], s[3:]\n"
                  "    if not (h.isdigit() and m.isdigit()):\n        return False\n"
                  "    return int(h) <= 23 and int(m) <= 59\n```"),
        "t14": _m("```python\ndef dedupe_keep_order(xs: list) -> list:\n"
                  "    seen = set()\n    out = []\n    for x in xs:\n"
                  "        k = (type(x), x)\n"
                  "        if k not in seen:\n            seen.add(k)\n            out.append(x)\n"
                  "    return out\n```"),
        "t15": _m("スマホのバッテリー消耗は不要な通知をオフにすると改善する。"),
    }
    bad = {
        "t01": _m(None, [_tc("get_battery_status", {})]),
        "t02": _m(None, [_tc("set_alarm", {"time": "07:45", "label": "ジム"})]),
        "t03": _m(None, [_tc("send_message", {"to": "Mom", "text": "牛乳と卵を買う"})]),
        "t04": _m(None, [_tc("get_weather", {"city": "Paris"})]),
        "t05": _m(None, [_tc("search_files", {"query": "invoice", "folder": "Music"})]),
        "t06": _m('{"name": "田中太郎", "date": "2024-03-15", "city": "大阪", "fee_yen": 3500}'),
        "t07": _m("I cannot do that."),
        "t08": _m('{"time": "3:30pm", "place": "渋谷", "person": "山田", "topic": "予算見直し"}'),
        "t09": _m("Sure! Here you go:\n- apple\n- banana\n- orange"),
        "t10": _m("llm-box is a small server。"),
        "t11": _m("ANSWER: 400"),
        "t12": _m("ANSWER: 12"),
        "t13": _m("```python\ndef is_valid_hhmm(s):\n    return True\n```"),
        "t14": _m("```python\ndef dedupe_keep_order(xs):\n    return sorted(set(xs))\n```"),
        "t15": _m("スマホのバッテリー" + "あ" * 70 + "通知"),
    }
    assert len(TASKS) == 15
    assert [t["id"] for t in TASKS] == ["t%02d" % i for i in range(1, 16)]
    fails = 0
    for t in TASKS:
        okp, okn = t["grade"](good[t["id"]])
        badp, badn = t["grade"](bad[t["id"]])
        status = "OK " if (okp and not badp) else "FAIL"
        if status == "FAIL":
            fails += 1
        print("%s %s [%s] good=(%s,%s) bad=(%s,%s)" % (status, t["id"], t["category"], okp, okn, badp, badn))
    # grader must never raise on garbage
    for t in TASKS:
        for junk in (None, {}, {"content": None, "tool_calls": [{"function": {"arguments": "{bad"}}]}):
            r = t["grade"](junk)
            assert isinstance(r, tuple) and r[0] is False or t["id"] == "t04", (t["id"], r)
    cats = {}
    for t in TASKS:
        cats[t["category"]] = cats.get(t["category"], 0) + 1
    print("categories:", cats)
    assert fails == 0, "%d self-test failures" % fails
    print("SELF-TEST PASSED (%d tasks)" % len(TASKS))


if __name__ == "__main__":
    self_test()
