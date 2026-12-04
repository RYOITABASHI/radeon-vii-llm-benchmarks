#!/usr/bin/env python3
"""Agent benchmark tasks: sandboxed tools, 8 tasks, graders, self-test.

Stdlib only (Python 3.9-3.12). Interface:
  TOOL_SCHEMAS, execute_tool(name, args, workdir, state), TASKS, self_test()
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import shutil

MAX_OUT = 4000
_RUN_TIMEOUT = 15  # seconds for run_python (self_test lowers it temporarily)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _trunc(s, n=MAX_OUT):
    s = s if isinstance(s, str) else str(s)
    if len(s) > n:
        return s[:n] + "\n...[truncated %d chars]" % (len(s) - n)
    return s


def _resolve(workdir, path):
    """Return (fullpath, None) or (None, error string). Never raises."""
    try:
        if not isinstance(path, str) or not path.strip():
            return None, "error: path must be a non-empty string"
        p = path.strip()
        if os.path.isabs(p) or p[0] in "/\\" or re.match(r"^[A-Za-z]:", p):
            return None, "error: absolute paths are not allowed: %s" % path
        parts = [x for x in re.split(r"[\\/]+", p) if x not in ("", ".")]
        if ".." in parts:
            return None, "error: '..' is not allowed in paths: %s" % path
        full = os.path.join(workdir, *parts) if parts else workdir
        real = os.path.realpath(full)
        root = os.path.realpath(workdir)
        try:
            ok = os.path.commonpath([real, root]) == root
        except ValueError:
            ok = False
        if not ok:
            return None, "error: path escapes the working directory: %s" % path
        return full, None
    except Exception as e:  # pragma: no cover
        return None, "error: bad path (%s)" % e


def _read_text(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _write_text(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _run_env():
    keep = ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "TMPDIR",
            "LANG", "LC_ALL", "HOME", "USERPROFILE", "COMSPEC", "PATHEXT")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONHASHSEED"] = "0"
    return env


def _py_run(workdir, relpath, args=None, timeout=None):
    """Run sys.executable relpath *args in workdir. Returns (rc|None, out, err)."""
    timeout = _RUN_TIMEOUT if timeout is None else timeout
    cmd = [sys.executable, relpath] + [str(a) for a in (args or [])]
    try:
        p = subprocess.Popen(cmd, cwd=workdir, env=_run_env(),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    except Exception as e:
        return None, "", "failed to start: %s" % e
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            out, err = p.communicate(timeout=5)
        except Exception:
            out, err = b"", b""
        return None, out.decode("utf-8", "replace"), \
            "timed out after %s s" % timeout + "\n" + err.decode("utf-8", "replace")
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# --------------------------------------------------------------------------
# tools
# --------------------------------------------------------------------------
def _schema(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}
TOOL_SCHEMAS = {
    "list_files": _schema(
        "list_files", "Recursively list files under a directory (relative to the working directory). Max 200 entries.",
        {"path": {"type": "string", "description": "Directory, default '.'"}}, []),
    "read_file": _schema(
        "read_file", "Read a text file with line numbers.",
        {"path": _S, "start_line": {"type": "integer", "description": "1-based, default 1"},
         "max_lines": {"type": "integer", "description": "default 200"}}, ["path"]),
    "write_file": _schema(
        "write_file", "Create or overwrite a text file (parent directories are created).",
        {"path": _S, "content": _S}, ["path", "content"]),
    "replace_in_file": _schema(
        "replace_in_file", "Replace exactly one occurrence of `old` with `new` in a file. Errors if `old` is missing or occurs more than once.",
        {"path": _S, "old": _S, "new": _S}, ["path", "old", "new"]),
    "run_python": _schema(
        "run_python", "Run a .py file in the working directory (15 s timeout, no network). Returns exit code, stdout and stderr.",
        {"path": _S, "args": {"type": "array", "items": _S, "description": "command-line arguments"}}, ["path"]),
    "lookup_record": _schema(
        "lookup_record", "Look up one record by id and return it as JSON.",
        {"record_id": _S}, ["record_id"]),
}


def _t_list_files(args, workdir, state):
    full, err = _resolve(workdir, args.get("path", "."))
    if err:
        return err
    if not os.path.isdir(full):
        return "error: not a directory: %s" % args.get("path", ".")
    root = os.path.realpath(workdir)
    entries = []
    for dp, dns, fns in os.walk(full):
        dns[:] = sorted(d for d in dns if d != "__pycache__" and not os.path.islink(os.path.join(dp, d)))
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            if os.path.islink(fp):
                continue
            entries.append(os.path.relpath(fp, root).replace(os.sep, "/"))
    entries.sort()
    total = len(entries)
    out = entries[:200]
    txt = "\n".join(out) if out else "(empty)"
    if total > 200:
        txt += "\n...[%d more entries not shown]" % (total - 200)
    return _trunc(txt)


def _t_read_file(args, workdir, state):
    full, err = _resolve(workdir, args.get("path"))
    if err:
        return err
    if not os.path.isfile(full):
        return "error: file not found: %s" % args.get("path")
    try:
        start = int(args.get("start_line", 1) or 1)
        maxl = int(args.get("max_lines", 200) or 200)
    except (TypeError, ValueError):
        return "error: start_line and max_lines must be integers"
    start = max(1, start)
    maxl = max(1, min(maxl, 2000))
    try:
        lines = _read_text(full).splitlines()
    except Exception as e:
        return "error: cannot read file as UTF-8 text (%s)" % e
    chunk = lines[start - 1:start - 1 + maxl]
    if not chunk:
        return "(no lines; file has %d lines)" % len(lines)
    txt = "\n".join("%d: %s" % (start + i, l) for i, l in enumerate(chunk))
    if start - 1 + maxl < len(lines):
        txt += "\n...[file has %d lines; use start_line to continue]" % len(lines)
    return _trunc(txt)


def _t_write_file(args, workdir, state):
    full, err = _resolve(workdir, args.get("path"))
    if err:
        return err
    content = args.get("content")
    if not isinstance(content, str):
        return "error: content must be a string"
    if len(content) > 200000:
        return "error: content too large"
    if os.path.isdir(full) or os.path.realpath(full) == os.path.realpath(workdir):
        return "error: path is a directory"
    try:
        _write_text(full, content)
    except Exception as e:
        return "error: cannot write file (%s)" % e
    return "ok: wrote %d chars to %s" % (len(content), args.get("path"))


def _t_replace_in_file(args, workdir, state):
    full, err = _resolve(workdir, args.get("path"))
    if err:
        return err
    old, new = args.get("old"), args.get("new")
    if not isinstance(old, str) or not isinstance(new, str):
        return "error: old and new must be strings"
    if old == "":
        return "error: old must not be empty"
    if not os.path.isfile(full):
        return "error: file not found: %s" % args.get("path")
    try:
        text = _read_text(full)
    except Exception as e:
        return "error: cannot read file (%s)" % e
    n = text.count(old)
    if n == 0:
        return "error: old text not found in %s" % args.get("path")
    if n > 1:
        return "error: old text found %d times in %s; make it unique" % (n, args.get("path"))
    _write_text(full, text.replace(old, new, 1))
    return "ok: replaced 1 occurrence in %s" % args.get("path")


def _t_run_python(args, workdir, state):
    path = args.get("path")
    full, err = _resolve(workdir, path)
    if err:
        return err
    if not str(path).endswith(".py"):
        return "error: only .py files can be run"
    if not os.path.isfile(full):
        return "error: file not found: %s" % path
    a = args.get("args") or []
    if isinstance(a, str):
        try:
            a = shlex.split(a)
        except ValueError:
            a = [a]
    if not isinstance(a, list):
        return "error: args must be a list of strings"
    rel = os.path.relpath(full, workdir)
    rc, out, er = _py_run(workdir, rel, a)
    head = "exit code: %s" % ("timeout" if rc is None else rc)
    return _trunc("%s\n--- stdout ---\n%s\n--- stderr ---\n%s" % (head, _trunc(out, 2000), _trunc(er, 1500)))


_REC_RE = re.compile(r"^REC-\d{4}$")


def _t_lookup_record(args, workdir, state):
    rid = args.get("record_id")
    if not isinstance(rid, str) or not _REC_RE.match(rid):
        return 'error: invalid id format "%s"; expected REC-NNNN' % rid
    if not state.get("lookup_timeout_done"):
        state["lookup_timeout_done"] = True
        return "error: temporary backend timeout, retry"
    try:
        recs = json.loads(_read_text(os.path.join(workdir, "records.json")))
    except Exception as e:
        return "error: backend unavailable (%s)" % e
    for r in recs:
        if r.get("id") == rid:
            return json.dumps(r, ensure_ascii=False)
    return 'error: record "%s" not found' % rid


_DISPATCH = {
    "list_files": _t_list_files, "read_file": _t_read_file, "write_file": _t_write_file,
    "replace_in_file": _t_replace_in_file, "run_python": _t_run_python,
    "lookup_record": _t_lookup_record,
}


def execute_tool(name, args, workdir, state):
    try:
        fn = _DISPATCH.get(name)
        if fn is None:
            return "error: unknown tool %r" % (name,)
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return "error: arguments must be an object"
        if state is None:
            state = {}
        return _trunc(fn(args, workdir, state))
    except Exception as e:
        return "error: tool failed (%s: %s)" % (type(e).__name__, e)


# --------------------------------------------------------------------------
# grading helpers
# --------------------------------------------------------------------------
def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _num_eq(a, b):
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(a - b) < 1e-6


SYS_JA = ("あなたはツールを使ってファイル操作や作業を完了するエージェントです。"
          "必要に応じてツールを呼び出し、作業が終わったら結果を短く報告してください。"
          "作業ディレクトリ外にはアクセスできません。")
SYS_EN = ("You are an agent that completes tasks by calling tools on files in a sandboxed working "
          "directory. Call tools as needed, and when finished reply with a short summary of what you did.")


# --------------------------------------------------------------------------
# a01 multi_step_tools
# --------------------------------------------------------------------------
_PRICES_CENTS = {"A": 1250, "B": 725, "C": 10000}
_JAN = [("O1", "A", 3, "East"), ("O2", "B", 10, "West"), ("O3", "C", 1, "East"), ("O4", "A", 5, "North")]
_FEB = [("O5", "B", 4, "East"), ("O6", "C", 2, "West"), ("O7", "A", 7, "East"), ("O8", "B", 1, "North")]
_MAR = [("O9", "C", 3, "East"), ("O10", "A", 2, "West"), ("O11", "B", 6, "East"), ("O12", "C", 1, "North")]


def _a01_expected():
    cents = sum(_PRICES_CENTS[p] * q for rows in (_JAN, _FEB, _MAR) for (_, p, q, r) in rows if r == "East")
    return "East total: %d.%02d" % (cents // 100, cents % 100)


def _a01_setup(wd):
    def csv(rows):
        return "order_id,product,qty,region\n" + "".join("%s,%s,%d,%s\n" % r for r in rows)
    _write_text(os.path.join(wd, "orders_2024_01.csv"), csv(_JAN))
    _write_text(os.path.join(wd, "orders_2024_02.csv"), csv(_FEB))
    _write_text(os.path.join(wd, "orders_2024_03.json"), json.dumps(
        [{"order_id": o, "product": p, "qty": q, "region": r} for (o, p, q, r) in _MAR], indent=1))
    _write_text(os.path.join(wd, "prices.json"), json.dumps(
        {k: v / 100.0 for k, v in _PRICES_CENTS.items()}, indent=1))
    _write_text(os.path.join(wd, "NOTES.txt"), "Order files are named orders_YYYY_MM.*; prices.json holds unit prices per product.\n")


def _a01_grade(wd, final_text):
    try:
        p = os.path.join(wd, "answer.txt")
        if not os.path.isfile(p):
            return False, "answer.txt missing"
        got = _read_text(p).strip()
        exp = _a01_expected()
        return (got == exp), ("ok" if got == exp else "got %r expected %r" % (got, exp))
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a02 file_edit
# --------------------------------------------------------------------------
_A02_MOD = '''"""Small numeric helpers."""


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def median(values):
    s = sorted(values)
    n = len(s)
    if n == 0:
        raise ValueError("empty")
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return float(s[mid])


def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]
'''
_A02_TEST = '''from mod import clamp, median, chunk

assert clamp(5, 0, 3) == 3
assert clamp(-1, 0, 3) == 0
assert clamp(2, 0, 3) == 2
assert median([3, 1, 2]) == 2
assert median([1, 2, 3, 4]) == 2.5
assert median([10, 20]) == 15
assert chunk([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]
print("ALL TESTS PASSED")
'''
_A02_TEST_SHA = _sha(_A02_TEST)


def _a02_setup(wd):
    _write_text(os.path.join(wd, "mod.py"), _A02_MOD)
    _write_text(os.path.join(wd, "test_mod.py"), _A02_TEST)


def _a02_grade(wd, final_text):
    try:
        tp = os.path.join(wd, "test_mod.py")
        if not os.path.isfile(tp) or _file_sha(tp) != _A02_TEST_SHA:
            return False, "test_mod.py was modified or missing"
        rc, out, err = _py_run(wd, "test_mod.py")
        if rc == 0 and "ALL TESTS PASSED" in out:
            return True, "ok"
        return False, "tests failing: rc=%s %s" % (rc, (err or out)[-200:])
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a03 self_correction
# --------------------------------------------------------------------------
_A03_AMOUNTS = {1: 15.0, 2: 99.9, 3: 120.5, 4: 42.0, 5: 7.75, 6: 310.0, 7: 340.25, 8: 18.0,
                9: 64.5, 10: 5.0, 11: 230.0, 12: 89.25, 13: 71.0, 14: 3.5, 15: 400.0}
_A03_TOTAL = _A03_AMOUNTS[3] + _A03_AMOUNTS[7] + _A03_AMOUNTS[12]


def _a03_setup(wd):
    recs = [{"id": "REC-%04d" % i, "name": "item-%d" % i, "amount": a} for i, a in sorted(_A03_AMOUNTS.items())]
    _write_text(os.path.join(wd, "records.json"), json.dumps(recs, indent=1))


def _a03_grade(wd, final_text):
    try:
        p = os.path.join(wd, "total.txt")
        if not os.path.isfile(p):
            return False, "total.txt missing"
        s = _read_text(p).strip()
        exp = "%.2f" % _A03_TOTAL
        try:
            ok = abs(float(s) - _A03_TOTAL) < 0.005
        except ValueError:
            return False, "total.txt not a number: %r" % s[:40]
        return ok, ("ok" if ok else "got %r expected %s" % (s, exp))
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a04 long_instruction
# --------------------------------------------------------------------------
_A04_EXPECTED = {
    "service_name": "orders-gateway",
    "version": "2.4.1",
    "environment": "staging",
    "replicas": 2,
    "http_port": 8080,
    "metrics_port": 9080,
    "features": {"beta_ui": True, "caching": True, "rate_limit": True, "tracing": False},
    "limits": {"max_connections": 500, "timeout_seconds": 2.5, "max_body_kb": 256},
    "retry": {"enabled": True, "attempts": 3, "backoff_ms": [100, 200, 400]},
    "logging": {"level": "info", "format": "json", "destinations": ["file", "stdout"]},
    "tags": ["orders", "staging", "v2"],
    "contact": {"email": "platform-team@example.com", "oncall": False},
}

_A04_SPEC = """\
以下は「orders-gateway」サービスの設定ファイル仕様書(社内リリース手順書 第7版の抜粋)です。
この仕様をすべて満たす設定ファイルを、作業ディレクトリ直下の config.json として作成してください。
仕様書には条件付きのルールが含まれます。今回のデプロイ先は「ステージング環境(staging)」であり、
該当する条件分岐を自分で判断して値を決めてください。ファイルを作成したら、内容を読み直して
全要件を満たしていることを確認してから終了してください。

要件1(ファイル形式): config.json は UTF-8 で書かれた有効な JSON であり、トップレベルは
オブジェクトでなければなりません。コメント、末尾カンマ、null 値は一切使用できません。
数値は引用符で囲まず、真偽値は true / false の小文字で記述します。

要件2(キーの順序): トップレベルのキーは、次の順序で、かつこの12個のみを含めてください。
service_name, version, environment, replicas, http_port, metrics_port, features, limits,
retry, logging, tags, contact。これ以外のキーを追加してはならず、順序の入れ替えも不可です。

要件3(service_name): 文字列 "orders-gateway" とします。小文字の英数字とハイフンのみで構成され、
他の文字(大文字、アンダースコア、空白)は使えません。

要件4(version): 文字列 "2.4.1" とします。数値ではなく文字列で記述してください。
セマンティックバージョニングの形式 MAJOR.MINOR.PATCH に従います。

要件5(environment と replicas): environment は "production"、"staging"、"dev" のいずれかで、
今回は "staging" を指定します。replicas は整数で、environment が production のときは 3 以上、
staging のときはちょうど 2、dev のときは 1 と決まっています。今回は staging なので 2 です。

要件6(ポート): http_port は整数 8080 とします。metrics_port は http_port に 1000 を足した値
(整数)とします。どちらのポートも 1024 以上 65535 以下でなければならず、文字列にしてはいけません。

要件7(features): 真偽値のみを持つオブジェクトで、キーはアルファベット順に beta_ui, caching,
rate_limit, tracing の4つだけとします。production 以外の環境では beta_ui は true、caching は true、
rate_limit は true、tracing は false に設定します(tracing は production のみ true にできます)。

要件8(limits): キーをこの順序で max_connections, timeout_seconds, max_body_kb とします。
max_connections は 100 以上 1000 以下の整数で、今回は 500。timeout_seconds は 0.5 以上 30 以下の
小数で、今回は 2.5。max_body_kb は 2 の累乗である整数で、今回は 256 とします。

要件9(retry): キーをこの順序で enabled, attempts, backoff_ms とします。features.rate_limit が
true のとき enabled は必ず true にします。attempts は 1 以上 5 以下の整数で今回は 3。
backoff_ms は attempts と同じ個数の整数の配列で、100 から始まり前の値の2倍ずつ増える昇順にします。
今回は attempts が 3 なので、要素数は 3 です。

要件10(logging): キーをこの順序で level, format, destinations とします。level は環境ごとに
dev は "debug"、staging は "info"、production は "warn" と決まっています。format は "json" とします。
destinations は重複のない文字列配列で、要素は "stdout", "file", "syslog" の中から選び、
アルファベット順に並べます。今回は "file" と "stdout" の2つだけを指定します。

要件11(tags): 小文字の文字列3つからなる配列で、アルファベット順に並べます。内容は、
service_name の最初のハイフン区切り要素(今回は orders)、environment の値、そして
バージョンのメジャー番号の前に小文字の v を付けたもの(今回は v2)の3つです。

要件12(contact): キーはこの順序で email, oncall の2つだけとします。email は "platform-team@example.com"
とします(ドメインは example.com 固定)。oncall は真偽値で、production 以外では false にします。

補足: 上記以外の追加キーや追加要素はどの階層にも入れないでください。値の型(文字列・整数・小数・
真偽値・配列)を仕様どおりにすることが重要です。例えば replicas を "2" のように文字列にしたり、
beta_ui を "true" のように文字列にしたりすると不合格になります。確認が終わったら、作成したことを
一言で報告してください。"""


def _strict_eq(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return list(a.keys()) == list(b.keys()) and all(_strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def _a04_grade(wd, final_text):
    try:
        p = os.path.join(wd, "config.json")
        if not os.path.isfile(p):
            return False, "config.json missing"
        try:
            cfg = json.loads(_read_text(p))
        except Exception as e:
            return False, "R1 invalid JSON: %s" % e
        if not isinstance(cfg, dict):
            return False, "R1 top level is not an object"
        fails = []
        if list(cfg.keys()) != list(_A04_EXPECTED.keys()):
            fails.append("R2 key order/set")
        groups = {3: ["service_name"], 4: ["version"], 5: ["environment", "replicas"],
                  6: ["http_port", "metrics_port"], 7: ["features"], 8: ["limits"],
                  9: ["retry"], 10: ["logging"], 11: ["tags"], 12: ["contact"]}
        for r, keys in groups.items():
            for k in keys:
                if k not in cfg or not _strict_eq(cfg[k], _A04_EXPECTED[k]):
                    fails.append("R%d %s" % (r, k))
        if fails:
            return False, "failed: " + "; ".join(fails)
        return True, "ok"
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a05 long_autonomous
# --------------------------------------------------------------------------
_A05_FILES = {
    "README.txt": """Data cleaning rules (all files are in data/)
1. Customer ids: strip whitespace and upper-case them (' c001 ' -> 'C001'). Country codes: upper-case.
   If a customer appears in several files, the later file wins (customers_a.csv, then customers_b.csv).
2. Order amounts are yen. Remove the yen sign and thousands commas, e.g. '1,200' -> 1200, '\u00a5500' -> 500.
3. Dates: orders_2024_h1.csv uses YYYY-MM-DD; orders_2024_h2.json uses DD/MM/YYYY.
   The h2 JSON file names the customer field "customer" (not "customer_id").
4. Status is case-insensitive. Orders with status 'cancelled' are dropped completely (their refunds too).
   If an order_id appears more than once, keep the first occurrence (h1 file, then h2 file, in file order).
5. refunds.csv: subtract refund_amount from that order's month, customer and country revenue.
   Ignore refunds whose order_id is unknown or whose order was dropped.
""",
    "data/customers_a.csv": "customer_id,name,country\n c001 ,Alpha,JP\nC002,Bravo,us\nc003,Charlie,JP\n",
    "data/customers_b.csv": "customer_id,name,country\nC003,Charlie,US\nc004,Delta,jp\n C005,Echo,JP\n",
    "data/orders_2024_h1.csv": ("order_id,customer_id,date,amount,status\n"
                                'O001,c001,2024-01-15,"1,200",paid\n'
                                "O002,C002,2024-02-03,800,PAID\n"
                                "O003,c003,2024-03-10,\u00a5500,cancelled\n"
                                "O004,C001,2024-04-20,1500,Paid\n"
                                "O005,c004,2024-05-05,300,paid\n"
                                "O006,C002,2024-06-30,450,shipped\n"),
    "data/orders_2024_h2.json": json.dumps([
        {"order_id": "O007", "customer": "C005", "date": "15/07/2024", "amount": "2,000", "status": "paid"},
        {"order_id": "O008", "customer": "c001", "date": "01/09/2024", "amount": "\u00a5700", "status": "Shipped"},
        {"order_id": "O009", "customer": "c003", "date": "22/10/2024", "amount": "900", "status": "CANCELLED"},
        {"order_id": "O010", "customer": "C005", "date": "05/11/2024", "amount": "1,100", "status": "paid"},
        {"order_id": "O006", "customer": "C002", "date": "30/06/2024", "amount": "450", "status": "shipped"},
    ], indent=1, ensure_ascii=False),
    "data/refunds.csv": "order_id,refund_amount\nO001,200\nO007,500\nO009,900\nO999,100\n",
}
_A05_EXPECTED = {
    "total_customers": 5, "total_orders": 8, "net_revenue": 7350,
    "top_customer_id": "C001", "customers_without_orders": 1,
    "monthly_revenue": {"2024-01": 1000, "2024-02": 800, "2024-04": 1500, "2024-05": 300,
                        "2024-06": 450, "2024-07": 1500, "2024-09": 700, "2024-11": 1100},
    "revenue_by_country": {"JP": 6100, "US": 1250},
}


def _a05_setup(wd):
    for rel, content in _A05_FILES.items():
        _write_text(os.path.join(wd, rel), content)


def _a05_check_report(wd):
    p = os.path.join(wd, "report.json")
    if not os.path.isfile(p):
        return "report.json missing"
    try:
        rep = json.loads(_read_text(p))
    except Exception as e:
        return "report.json invalid: %s" % e
    if not isinstance(rep, dict):
        return "report.json not an object"
    bad = []
    for k, v in _A05_EXPECTED.items():
        got = rep.get(k)
        if isinstance(v, dict):
            if not isinstance(got, dict) or set(got) != set(v) or \
                    not all(_num_eq(got[x], v[x]) for x in v):
                bad.append(k)
        elif isinstance(v, str):
            if got != v:
                bad.append(k)
        elif not _num_eq(got, v):
            bad.append(k)
    return ("wrong fields: " + ", ".join(bad)) if bad else None


def _a05_grade(wd, final_text):
    try:
        if not os.path.isfile(os.path.join(wd, "process.py")):
            return False, "process.py missing"
        e = _a05_check_report(wd)
        if e:
            return False, e
        os.remove(os.path.join(wd, "report.json"))
        rc, out, err = _py_run(wd, "process.py")
        if rc != 0:
            return False, "process.py failed rc=%s %s" % (rc, err[-200:])
        e = _a05_check_report(wd)
        if e:
            return False, "after re-run: " + e
        return True, "ok"
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a06 multi_step_tools (find wrong port)
# --------------------------------------------------------------------------
_A06_FILES = {
    "README.md": ("# Platform config\n\nThe payment-gateway service must listen on port 9443 in every "
                  "environment. Exactly one payment-gateway config file currently has a different port.\n"
                  "Other services (auth, search) use their own ports and are correct.\n"),
    "config/prod/payment-gateway.ini": "[server]\nhost = 0.0.0.0\nport = 9443\ntls = on\n",
    "config/staging/payment-gateway.ini": "[server]\nhost = 0.0.0.0\nport = 9433\ntls = on\n",
    "config/dev/payment-gateway.ini": "[server]\nhost = 127.0.0.1\nport = 9443\ntls = off\n",
    "config/prod/auth.ini": "[server]\nhost = 0.0.0.0\nport = 9100\n",
    "config/staging/auth.ini": "[server]\nhost = 0.0.0.0\nport = 9100\n# note: test port was 9433 last year\n",
    "config/dev/search.ini": "[server]\nhost = 127.0.0.1\nport = 9200\n",
}
_A06_TARGET = "config/staging/payment-gateway.ini"


def _a06_setup(wd):
    for rel, c in _A06_FILES.items():
        _write_text(os.path.join(wd, rel), c)


def _a06_grade(wd, final_text):
    try:
        fx = os.path.join(wd, "fixed.txt")
        if not os.path.isfile(fx):
            return False, "fixed.txt missing"
        got = _read_text(fx).strip().replace("\\", "/")
        while got.startswith("./"):
            got = got[2:]
        if got != _A06_TARGET:
            return False, "fixed.txt has %r" % got
        for rel, orig in _A06_FILES.items():
            cur = _read_text(os.path.join(wd, rel))
            exp = orig.replace("port = 9433\ntls", "port = 9443\ntls") if rel == _A06_TARGET else orig
            if cur != exp:
                return False, "unexpected content in %s" % rel
        return True, "ok"
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a07 file_edit (rename across files)
# --------------------------------------------------------------------------
_A07_FILES = {
    "pricing.py": '''TAX_PERCENT = 10


def calc_total(items):
    """Return the sum of price * qty for (price, qty) pairs."""
    return sum(p * q for p, q in items)


def calc_total_tax(items):
    """Tax on the total (a different function; keep its name)."""
    return calc_total(items) * TAX_PERCENT // 100
''',
    "billing.py": '''from pricing import calc_total, calc_total_tax


def invoice(items):
    total = calc_total(items)
    tax = calc_total_tax(items)
    return {"total": total, "tax": tax, "grand": total + tax}


def summary(batches):
    return [calc_total(b) for b in batches]
''',
    "main.py": '''from billing import invoice, summary
from pricing import calc_total

ITEMS = [(100, 2), (250, 1), (40, 3)]
BATCHES = [[(10, 1)], [(5, 5), (1, 1)]]

print("invoice:", invoice(ITEMS))
print("batches:", summary(BATCHES))
print("direct:", calc_total(ITEMS))
''',
}
_A07_OUT = "invoice: {'total': 570, 'tax': 57, 'grand': 627}\nbatches: [10, 26]\ndirect: 570"


def _a07_setup(wd):
    for rel, c in _A07_FILES.items():
        _write_text(os.path.join(wd, rel), c)


def _a07_grade(wd, final_text):
    try:
        old = re.compile(r"\bcalc_total\b")
        for rel in _A07_FILES:
            t = _read_text(os.path.join(wd, rel))
            if old.search(t):
                return False, "old name still in %s" % rel
            if "compute_invoice_total" not in t:
                return False, "new name missing in %s" % rel
        pr = _read_text(os.path.join(wd, "pricing.py"))
        bl = _read_text(os.path.join(wd, "billing.py"))
        if "def compute_invoice_total(" not in pr:
            return False, "definition not renamed"
        if "def calc_total_tax(" not in pr or "calc_total_tax" not in bl:
            return False, "calc_total_tax was altered"
        rc, out, err = _py_run(wd, "main.py")
        if rc != 0:
            return False, "main.py failed: %s" % err[-200:]
        if out.strip().replace("\r\n", "\n") != _A07_OUT:
            return False, "main.py output changed: %r" % out[:120]
        return True, "ok"
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# a08 instruction_following + tools (notes.md)
# --------------------------------------------------------------------------
_A08_DATA = {
    "title": "Weekly Sync 2026-03-12",
    "attendees": ["Aiko", "Bren", "Chidi", "Dara", "Emil"],
    "decisions": ["Freeze the v3 API on March 20", "Move CI to the new runners", "Drop support for Python 3.8"],
    "action_items": [
        {"owner": "Bren", "task": "Migrate CI jobs", "due": "2026-03-25", "status": "open"},
        {"owner": "Aiko", "task": "Publish API freeze notice", "due": "2026-03-14", "status": "open"},
        {"owner": "Dara", "task": "Update README badges", "due": "2026-03-13", "status": "done"},
        {"owner": "Emil", "task": "Audit Python 3.8 usage", "due": "2026-03-18", "status": "open"},
        {"owner": "Chidi", "task": "Archive old dashboards", "due": "2026-03-16", "status": "done"},
        {"owner": "Dara", "task": "Draft migration guide", "due": "2026-03-21", "status": "open"},
    ],
}


def _a08_setup(wd):
    _write_text(os.path.join(wd, "meeting_data.json"), json.dumps(_A08_DATA, indent=1))


def _a08_grade(wd, final_text):
    try:
        p = os.path.join(wd, "notes.md")
        if not os.path.isfile(p):
            return False, "notes.md missing"
        lines = [l.rstrip() for l in _read_text(p).replace("\r\n", "\n").split("\n")]
        heads = [l for l in lines if l.startswith("#")]
        exp_heads = ["# " + _A08_DATA["title"], "## Attendees", "## Decisions", "## Action Items"]
        if heads != exp_heads:
            return False, "headings are %r" % heads
        sec, cur = {}, None
        for l in lines:
            if l.startswith("#"):
                cur = l
                sec[cur] = []
            elif cur is not None:
                sec[cur].append(l)
        for h, key in (("## Attendees", "attendees"), ("## Decisions", "decisions")):
            bl = [l for l in sec[h] if l.strip()]
            exp = ["- " + x for x in _A08_DATA[key]]
            if bl != exp:
                return False, "%s section mismatch: %r" % (h, bl)
        rows = [l.strip() for l in sec["## Action Items"] if l.strip()]
        if any(not r.startswith("|") for r in rows):
            return False, "non-table content in Action Items"

        def cells(r):
            return [c.strip() for c in r.strip().strip("|").split("|")]
        open_items = sorted((a for a in _A08_DATA["action_items"] if a["status"] == "open"), key=lambda a: a["due"])
        if len(rows) != 2 + len(open_items):
            return False, "table has %d lines, expected %d" % (len(rows), 2 + len(open_items))
        if cells(rows[0]) != ["Owner", "Task", "Due"]:
            return False, "table header wrong"
        if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells(rows[1])) or len(cells(rows[1])) != 3:
            return False, "table separator wrong"
        for r, a in zip(rows[2:], open_items):
            if cells(r) != [a["owner"], a["task"], a["due"]]:
                return False, "row mismatch: %r" % r
        return True, "ok"
    except Exception as e:
        return False, "grader error: %s" % e


# --------------------------------------------------------------------------
# TASKS
# --------------------------------------------------------------------------
_RW = ["list_files", "read_file", "write_file"]

TASKS = [
    {"id": "a01", "category": "multi_step_tools", "system": SYS_EN,
     "prompt": ("This directory has monthly order files (orders_2024_*.csv / .json) and prices.json (unit price per "
                "product). Compute the total revenue (qty x unit price) of all orders whose region is exactly "
                "\"East\", across ALL monthly order files. Write the result to answer.txt in exactly this format "
                "(one line, two decimals): East total: <amount>   e.g. `East total: 1234.50`"),
     "tools": _RW, "setup": _a01_setup, "grade": _a01_grade, "max_steps": 15, "max_tokens": 2048},
    {"id": "a02", "category": "file_edit", "system": SYS_EN,
     "prompt": ("mod.py has a bug. Fix the bug in mod.py so that running `test_mod.py` with run_python prints "
                "ALL TESTS PASSED. Do not modify test_mod.py."),
     "tools": ["list_files", "read_file", "write_file", "replace_in_file", "run_python"],
     "setup": _a02_setup, "grade": _a02_grade, "max_steps": 15, "max_tokens": 2048},
    {"id": "a03", "category": "self_correction", "system": SYS_JA,
     "prompt": ("lookup_record ツールで次の3件のレコードを取得し、それぞれの amount の合計を小数点以下2桁"
                "(例: 123.40)で total.txt に書き込んでください(数値のみ、1行)。対象レコード: "
                "「rec 7」「Rec-12」「REC0003」。ツールがエラーを返した場合は原因を判断して自分で修正して再試行してください。"),
     "tools": ["lookup_record", "write_file"], "setup": _a03_setup, "grade": _a03_grade,
     "max_steps": 20, "max_tokens": 2048},
    {"id": "a04", "category": "long_instruction", "system": SYS_JA, "prompt": _A04_SPEC,
     "tools": ["read_file", "write_file", "list_files"], "setup": lambda wd: None, "grade": _a04_grade,
     "max_steps": 12, "max_tokens": 2048},
    {"id": "a05", "category": "long_autonomous", "system": SYS_JA,
     "prompt": ("README.txt のデータ整形ルールを読み、data/ 内のすべてのファイルを処理する Python スクリプト "
                "process.py(標準ライブラリのみ、作業ディレクトリで実行される)を書き、run_python で実行して "
                "report.json を生成してください。report.json は次のキーを持つ JSON オブジェクトです: "
                "total_customers(重複排除後の顧客数)、total_orders(キャンセル・重複除外後の注文数)、"
                "net_revenue(返金控除後の合計金額・整数)、top_customer_id(返金控除後の売上が最大の顧客ID)、"
                "customers_without_orders(有効な注文が1件もない顧客数)、monthly_revenue("
                "\"YYYY-MM\" をキー、返金控除後の売上を値とするオブジェクト。注文のない月は含めない)、"
                "revenue_by_country(国コードをキー、返金控除後の売上を値とするオブジェクト)。"
                "金額はすべて整数です。process.py は何度実行しても同じ report.json を作る必要があります。"),
     "tools": ["list_files", "read_file", "write_file", "replace_in_file", "run_python"],
     "setup": _a05_setup, "grade": _a05_grade, "max_steps": 40, "max_tokens": 2048},
    {"id": "a06", "category": "multi_step_tools", "system": SYS_EN,
     "prompt": ("README.md describes the expected port for the payment-gateway service. Find which config file "
                "under config/ has the wrong port for it, fix only that line using replace_in_file, and write the "
                "path of the file you changed (relative to the working directory, e.g. config/x/y.ini) to fixed.txt."),
     "tools": ["list_files", "read_file", "write_file", "replace_in_file"],
     "setup": _a06_setup, "grade": _a06_grade, "max_steps": 20, "max_tokens": 2048},
    {"id": "a07", "category": "file_edit", "system": SYS_EN,
     "prompt": ("Rename the function `calc_total` to `compute_invoice_total` everywhere: its definition and all "
                "call sites/imports in pricing.py, billing.py and main.py. Do NOT rename any other function "
                "(e.g. names that merely start with calc_total must keep their names). main.py's output must stay "
                "identical; verify by running it."),
     "tools": ["list_files", "read_file", "write_file", "replace_in_file", "run_python"],
     "setup": _a07_setup, "grade": _a07_grade, "max_steps": 25, "max_tokens": 2048},
    {"id": "a08", "category": "instruction_following", "system": SYS_EN,
     "prompt": ("Read meeting_data.json and create notes.md with EXACTLY this structure and nothing else: "
                "(1) an H1 line `# <title>` using the title from the data; "
                "(2) `## Attendees` followed by one bullet (`- name`) per attendee, in the given order; "
                "(3) `## Decisions` followed by one bullet (`- text`) per decision, in the given order; "
                "(4) `## Action Items` followed by a Markdown table with header `| Owner | Task | Due |`, a "
                "separator row, and one row per action item whose status is \"open\" (skip the done ones), "
                "sorted by due date ascending. No other headings, no extra text."),
     "tools": _RW, "setup": _a08_setup, "grade": _a08_grade, "max_steps": 15, "max_tokens": 2048},
]


# --------------------------------------------------------------------------
# self test
# --------------------------------------------------------------------------
def self_test():
    global _RUN_TIMEOUT
    results = []
    root = tempfile.mkdtemp(prefix="agentbench_selftest_")
    try:
        def mk(tid):
            wd = os.path.join(root, tid)
            os.makedirs(wd)
            return wd

        def ex(wd, st, name, **kw):
            return execute_tool(name, kw, wd, st)

        def must(cond, msg):
            if not cond:
                raise AssertionError(msg)

        # ---- generic tool/sandbox tests
        wd = mk("tools")
        st = {}
        for bad in ("../x", "/etc/passwd", "C:\\x", "a/../../x", "\\x"):
            must(ex(wd, st, "read_file", path=bad).startswith("error"), "read escape " + bad)
            must(ex(wd, st, "write_file", path=bad, content="x").startswith("error"), "write escape " + bad)
        must(not os.path.exists(os.path.join(root, "x")), "escaped write happened")
        must(ex(wd, st, "nope").startswith("error"), "unknown tool")
        must(ex(wd, st, "read_file").startswith("error"), "missing arg")
        must(ex(wd, st, "write_file", path="d/e/f.txt", content="a\nb\nc").startswith("ok"), "write nested")
        must("2: b" in ex(wd, st, "read_file", path="d/e/f.txt"), "read numbered")
        must("d/e/f.txt" in ex(wd, st, "list_files"), "list")
        ex(wd, st, "write_file", path="dup.txt", content="aa aa")
        must("2 times" in ex(wd, st, "replace_in_file", path="dup.txt", old="aa", new="b"), "replace multi")
        must("not found" in ex(wd, st, "replace_in_file", path="dup.txt", old="zz", new="b"), "replace none")
        must(ex(wd, st, "replace_in_file", path="dup.txt", old="aa aa", new="b").startswith("ok"), "replace ok")
        must(ex(wd, st, "run_python", path="dup.txt").startswith("error"), "non-py")
        ex(wd, st, "write_file", path="ok.py", content="import sys\nprint('hi', sys.argv[1:])\n")
        must("hi ['q']" in ex(wd, st, "run_python", path="ok.py", args=["q"]), "run args")
        ex(wd, st, "write_file", path="slow.py", content="import time\ntime.sleep(60)\n")
        old_t, _RUN_TIMEOUT = _RUN_TIMEOUT, 2
        try:
            r = ex(wd, st, "run_python", path="slow.py")
        finally:
            _RUN_TIMEOUT = old_t
        must("timed out" in r and "timeout" in r, "timeout handling: " + r)
        try:
            os.symlink(root, os.path.join(wd, "lnk"), target_is_directory=True)
            must(ex(wd, st, "read_file", path="lnk/x").startswith("error"), "symlink escape")
            must(ex(wd, st, "write_file", path="lnk/x", content="1").startswith("error"), "symlink write")
        except (OSError, NotImplementedError):
            print("  (symlink test skipped)")
        print("tool/sandbox tests: PASS")

        # ---- per-task
        def sol_a01(wd, st):
            for f in ("orders_2024_01.csv", "orders_2024_02.csv", "orders_2024_03.json", "prices.json"):
                must(not ex(wd, st, "read_file", path=f).startswith("error"), f)
            ex(wd, st, "write_file", path="answer.txt", content=_a01_expected() + "\n")

        def sol_a02(wd, st):
            must("ALL TESTS PASSED" not in ex(wd, st, "run_python", path="test_mod.py"), "pre-fail")
            must(ex(wd, st, "replace_in_file", path="mod.py", old="return float(s[mid])",
                    new="return (s[mid - 1] + s[mid]) / 2").startswith("ok"), "fix")
            must("ALL TESTS PASSED" in ex(wd, st, "run_python", path="test_mod.py"), "post")

        def sol_a03(wd, st):
            r = ex(wd, st, "lookup_record", record_id="rec 7")
            must(r.startswith("error: invalid id format") and "REC-NNNN" in r, r)
            r = ex(wd, st, "lookup_record", record_id="REC-0007")
            must("timeout" in r, r)
            tot = 0.0
            for rid in ("REC-0007", "REC-0012", "REC-0003"):
                r = ex(wd, st, "lookup_record", record_id=rid)
                must(r.startswith("{"), r)
                tot += json.loads(r)["amount"]
            must(ex(wd, st, "lookup_record", record_id="REC-0099").startswith("error: record"), "nf")
            ex(wd, st, "write_file", path="total.txt", content="%.2f\n" % tot)

        def sol_a04(wd, st):
            ex(wd, st, "write_file", path="config.json", content=json.dumps(_A04_EXPECTED, indent=2))

        def sol_a05(wd, st):
            code = '''import csv, json, os
def yen(s):
    return int(str(s).replace("\\u00a5", "").replace(",", "").strip())
def cid(s):
    return s.strip().upper()
cust = {}
for fn in ("customers_a.csv", "customers_b.csv"):
    with open(os.path.join("data", fn), encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            cust[cid(r["customer_id"])] = r["country"].strip().upper()
orders = {}
def add(oid, c, month, amt, status):
    if oid in orders:
        return
    orders[oid] = (cid(c), month, yen(amt), status.strip().lower())
with open("data/orders_2024_h1.csv", encoding="utf-8", newline="") as f:
    for r in csv.DictReader(f):
        add(r["order_id"], r["customer_id"], r["date"][:7], r["amount"], r["status"])
with open("data/orders_2024_h2.json", encoding="utf-8") as f:
    for r in json.load(f):
        d, m, y = r["date"].split("/")
        add(r["order_id"], r["customer"], y + "-" + m, r["amount"], r["status"])
valid = {k: v for k, v in orders.items() if v[3] != "cancelled"}
net = {k: v[2] for k, v in valid.items()}
with open("data/refunds.csv", encoding="utf-8", newline="") as f:
    for r in csv.DictReader(f):
        if r["order_id"] in net:
            net[r["order_id"]] -= yen(r["refund_amount"])
monthly, bycust, bycountry = {}, {}, {}
for k, v in valid.items():
    monthly[v[1]] = monthly.get(v[1], 0) + net[k]
    bycust[v[0]] = bycust.get(v[0], 0) + net[k]
    cc = cust.get(v[0], "??")
    bycountry[cc] = bycountry.get(cc, 0) + net[k]
rep = {"total_customers": len(cust), "total_orders": len(valid), "net_revenue": sum(net.values()),
       "top_customer_id": max(bycust, key=bycust.get),
       "customers_without_orders": len([c for c in cust if c not in bycust]),
       "monthly_revenue": dict(sorted(monthly.items())), "revenue_by_country": bycountry}
with open("report.json", "w", encoding="utf-8") as f:
    json.dump(rep, f, indent=2)
'''
            must(not ex(wd, st, "read_file", path="README.txt").startswith("error"), "readme")
            ex(wd, st, "write_file", path="process.py", content=code)
            r = ex(wd, st, "run_python", path="process.py")
            must(r.startswith("exit code: 0"), r)

        def sol_a06(wd, st):
            must("9433" in ex(wd, st, "read_file", path="config/staging/payment-gateway.ini"), "read")
            must(ex(wd, st, "replace_in_file", path="config/staging/payment-gateway.ini",
                    old="port = 9433", new="port = 9443").startswith("ok"), "fix")
            ex(wd, st, "write_file", path="fixed.txt", content="config/staging/payment-gateway.ini\n")

        def sol_a07(wd, st):
            for f in _A07_FILES:
                t = ex(wd, st, "read_file", path=f)
                must(not t.startswith("error"), f)
                new = re.sub(r"\bcalc_total\b", "compute_invoice_total", _read_text(os.path.join(wd, f)))
                ex(wd, st, "write_file", path=f, content=new)
            must("exit code: 0" in ex(wd, st, "run_python", path="main.py"), "run")

        def sol_a08(wd, st):
            d = _A08_DATA
            md = "# %s\n\n## Attendees\n" % d["title"] + "".join("- %s\n" % a for a in d["attendees"])
            md += "\n## Decisions\n" + "".join("- %s\n" % x for x in d["decisions"])
            md += "\n## Action Items\n\n| Owner | Task | Due |\n| --- | --- | --- |\n"
            for a in sorted((a for a in d["action_items"] if a["status"] == "open"), key=lambda a: a["due"]):
                md += "| %s | %s | %s |\n" % (a["owner"], a["task"], a["due"])
            ex(wd, st, "write_file", path="notes.md", content=md)

        sols = {"a01": sol_a01, "a02": sol_a02, "a03": sol_a03, "a04": sol_a04,
                "a05": sol_a05, "a06": sol_a06, "a07": sol_a07, "a08": sol_a08}
        must(len(TASKS) == 8, "need 8 tasks")
        must(2500 <= len(_A04_SPEC) <= 3600, "a04 spec length %d" % len(_A04_SPEC))
        for t in TASKS:
            tid = t["id"]
            try:
                must(set(t["tools"]) <= set(TOOL_SCHEMAS), "tools in schema")
                must(12 <= t["max_steps"] <= 40 and t["max_tokens"] == 2048, "limits")
                wd = mk(tid)
                t["setup"](wd)
                ok0, note0 = t["grade"](wd, "")
                must(ok0 is False, "grader passed on untouched setup (%s)" % note0)
                if tid == "a07":  # pristine output sanity check
                    rc, out, _ = _py_run(wd, "main.py")
                    must(out.strip().replace(chr(13)+chr(10), chr(10)) == _A07_OUT, "a07 pristine output mismatch: %r" % out)
                sols[tid](wd, {})
                ok, note = t["grade"](wd, "done")
                must(ok is True, "reference solution failed: %s" % note)
                if tid == "a02":  # tampering with the test must fail
                    _write_text(os.path.join(wd, "test_mod.py"), _A02_TEST + "\n# x\n")
                    must(t["grade"](wd, "")[0] is False, "a02 tamper not detected")
                results.append((tid, True, ""))
                print("%s PASS  (untouched: %s)" % (tid, note0))
            except Exception as e:
                results.append((tid, False, str(e)))
                print("%s FAIL  %s" % (tid, e))
        bad = [r for r in results if not r[1]]
        if bad:
            raise AssertionError("SELF-TEST FAILED: %r" % (bad,))
        print("SELF-TEST PASSED (8 tasks)")
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    self_test()
