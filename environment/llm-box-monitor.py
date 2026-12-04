#!/usr/bin/env python3
"""llm-box live monitor (read-only).

Serves a small live page and a JSON status endpoint on the Tailscale IP only.
Samples GPU / CPU / memory every SAMPLE_S seconds and keeps HISTORY_S of history in memory.
No command execution, no writes: it only reads sysfs/procfs, probes local llama-server
/health endpoints, and tails the newest load-test request log in ~/ev if one exists.
"""
import csv, glob, json, os, shutil, subprocess, threading, time, urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("MONITOR_PORT", "8099"))
SAMPLE_S = 5
HISTORY_S = 1800  # in-memory history and the largest ?history= window (30 min)
LLAMA_PORTS = [int(p) for p in os.environ.get("MONITOR_LLAMA_PORTS", "8080,8090").split(",") if p]
# Ports where a llama-server is supposed to be running right now. 8090 = test server (stages 5-6);
# stage 7 switches this to 8080 (resident llama-server.service) via the unit's Environment=.
LLAMA_EXPECTED_ENV = os.environ.get("MONITOR_LLAMA_EXPECTED", "8090")
# Runtime override, re-read every sample: test scripts write the port they start a server on
# and clear it when they stop (an empty file = no llama-server is expected to run).
EXPECTED_FILE = os.environ.get("MONITOR_EXPECTED_FILE", "/var/lib/llm-box/llama-expected")


def expected_ports():
    txt = rd(EXPECTED_FILE)
    src = txt if txt is not None else LLAMA_EXPECTED_ENV
    return {int(p) for p in src.replace(" ", ",").split(",") if p.strip().isdigit()}
EV_DIR = os.path.expanduser(os.environ.get("MONITOR_EV_DIR", "~/ev"))

hist = deque(maxlen=HISTORY_S // SAMPLE_S)
LOG_DIR = os.environ.get("MONITOR_LOG_DIR", "/var/log/llm-box-monitor")
LOG_KEEP_DAYS = 30
events = deque(maxlen=20)  # recent notable events (llama-server stop/start on expected ports)
_prev_llama = {}
_minute = {"key": None, "rows": []}
latest = {}
lock = threading.Lock()


def rd(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def gpu_paths():
    for d in sorted(glob.glob("/sys/class/drm/card*/device")):
        if rd(d + "/vendor") == "0x1002" and rd(d + "/device") == "0x66af":
            hw = sorted(glob.glob(d + "/hwmon/hwmon*"))
            return d, (hw[0] if hw else None)
    return None, None


def gpu():
    d, h = gpu_paths()
    if not d or not h:
        return None
    temps = {}
    for lab in glob.glob(h + "/temp*_label"):
        v = rd(lab[:-6] + "_input")
        if v:
            temps[rd(lab)] = int(v) / 1000
    def active(f):
        for line in (rd(f, "") or "").splitlines():
            if line.endswith("*"):
                return line.split()[1]
        return None
    pw = rd(h + "/power1_average") or rd(h + "/power1_input")
    return {
        "edge": temps.get("edge"), "junction": temps.get("junction"), "mem": temps.get("mem"),
        "power_w": round(int(pw) / 1e6, 1) if pw else None,
        "cap_w": round(int(rd(h + "/power1_cap", "0")) / 1e6) or None,
        "fan_rpm": int(rd(h + "/fan1_input", "0") or 0),
        "fan_max": int(rd(h + "/fan1_max", "0") or 0),
        "fan_mode": "auto" if rd(h + "/pwm1_enable") == "2" else "manual",
        "fan_target": int(rd(h + "/fan1_target", "0") or 0) if rd(h + "/pwm1_enable") != "2" else None,
        "sclk": active(d + "/pp_dpm_sclk"), "mclk": active(d + "/pp_dpm_mclk"),
        "busy": int(rd(d + "/gpu_busy_percent", "0") or 0),
        "vram_used_mib": int(rd(d + "/mem_info_vram_used", "0") or 0) // 1048576,
        "vram_total_mib": int(rd(d + "/mem_info_vram_total", "0") or 0) // 1048576,
    }


def cpu_temp():
    best = None
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        if rd(h + "/name") == "coretemp":
            for f in glob.glob(h + "/temp*_input"):
                v = int(rd(f, "0")) / 1000
                best = v if best is None else max(best, v)
    return best


def board_fans():
    out = []
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        n = rd(h + "/name") or ""
        if n.startswith("nct67"):
            for f in sorted(glob.glob(h + "/fan*_input")):
                v = int(rd(f, "0") or 0)
                if v > 0:
                    out.append({"name": os.path.basename(f)[:-6], "rpm": v})
    return out


_prev_cpu = None


def cpu_util():
    global _prev_cpu
    parts = (rd("/proc/stat", "") or "").splitlines()[0].split()[1:]
    vals = list(map(int, parts))
    idle, total = vals[3] + vals[4], sum(vals)
    res = None
    if _prev_cpu:
        di, dt = idle - _prev_cpu[0], total - _prev_cpu[1]
        res = round(100 * (1 - di / dt), 1) if dt else None
    _prev_cpu = (idle, total)
    return res


def mem():
    info = {}
    for line in (rd("/proc/meminfo", "") or "").splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.split()[0]) // 1024
    return {"total_mib": info.get("MemTotal"), "avail_mib": info.get("MemAvailable"),
            "swap_used_mib": (info.get("SwapTotal", 0) - info.get("SwapFree", 0))}


_decoded = {}  # (port, slot id) -> (id_task, n_decoded) from the previous sample
_last_sample_t = None


_LLAMA_KEY = None
try:
    with open("/etc/llm-box/llama-api-key") as _kf:
        _LLAMA_KEY = _kf.read().strip() or None
except Exception:
    _LLAMA_KEY = None


def _get_json(host, port, path, timeout=1.5):
    req = urllib.request.Request(f"http://{host}:{port}{path}")
    if _LLAMA_KEY:
        req.add_header("Authorization", f"Bearer {_LLAMA_KEY}")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def llama(dt):
    """Per-port status, model, slots; plus tokens generated since the previous sample."""
    res, new_tokens = [], 0
    exp = expected_ports()
    for p in LLAMA_PORTS:
        e = {"port": p, "status": "down", "expected": p in exp, "model": None,
             "slots_total": None, "slots_busy": None, "gen_tps": None}
        host = None
        for h in ("127.0.0.1", tailscale_ip()):
            if not h:
                continue
            try:
                e["status"] = _get_json(h, p, "/health").get("status", "ok")
                host = h
                break
            except Exception as ex:  # 503 while loading etc.
                if getattr(ex, "code", None) == 503:
                    e["status"] = "loading"
                    host = h
                    break
        if host and e["status"] == "ok":
            try:
                ms = _get_json(host, p, "/v1/models").get("data") or []
                if ms:
                    e["model"] = os.path.basename(ms[0].get("id") or "") or None
            except Exception:
                pass
            try:
                slots = _get_json(host, p, "/slots")
                e["slots_total"] = len(slots)
                e["slots_busy"] = sum(1 for s in slots if s.get("is_processing"))
                port_tokens = 0
                for s in slots:
                    nd = sum(int(t.get("n_decoded") or 0) for t in (s.get("next_token") or []))
                    key, task = (p, s.get("id")), s.get("id_task")
                    prev = _decoded.get(key)
                    if prev and prev[0] == task and nd >= prev[1]:
                        port_tokens += nd - prev[1]
                    elif prev and s.get("is_processing"):
                        port_tokens += nd  # a new task started since the last sample
                    _decoded[key] = (task, nd)
                if dt:
                    e["gen_tps"] = round(port_tokens / dt, 1)
                new_tokens += port_tokens
            except Exception:
                pass
        res.append(e)
    return res, (round(new_tokens / dt, 1) if dt else None)


def load_test():
    files = sorted(glob.glob(os.path.join(EV_DIR, "*requests*.csv")), key=os.path.getmtime)
    if not files:
        return None
    f = files[-1]
    try:
        rows = list(csv.DictReader(open(f)))
    except Exception:
        return None
    ok = [r for r in rows if r.get("ok") == "1"]
    g = sorted(float(r["gen_tps"]) for r in ok if r.get("gen_tps"))
    recent = [{"time": r.get("time"), "ok": r.get("ok") == "1", "gen_tps": float(r["gen_tps"]) if r.get("gen_tps") else None} for r in rows[-60:]]
    return {"file": os.path.basename(f), "mtime": int(os.path.getmtime(f)), "requests": len(rows),
            "errors": len(rows) - len(ok), "gen_tps_median": g[len(g) // 2] if g else None, "recent": recent}


def bench():
    """Newest model-comparison run (~/ev/modelbench-*/results.jsonl): per-model pass counts."""
    dirs = sorted(glob.glob(os.path.join(EV_DIR, "modelbench-2*/results.jsonl")), key=os.path.getmtime)
    if not dirs:
        return None
    f = dirs[-1]
    per, last = {}, None
    try:
        for line in open(f, encoding="utf-8"):
            r = json.loads(line)
            m = per.setdefault(r["model"], {"model": r["model"], "passed": 0, "done": 0, "energy_j": 0.0, "wall_s": 0.0})
            m["passed"] += 1 if r.get("passed") else 0; m["done"] += 1
            m["energy_j"] += r.get("energy_j") or 0; m["wall_s"] += r.get("wall_s") or 0
            last = r["model"]
    except Exception:
        return None
    return {"run": os.path.basename(os.path.dirname(f)), "mtime": int(os.path.getmtime(f)), "current": last,
            "models": [dict(v, energy_j=round(v["energy_j"]), wall_s=round(v["wall_s"], 1)) for v in per.values()]}


_tn_cache = {"t": 0, "v": None}


def tailnet():
    """Online state of tailnet peers (cached 30 s)."""
    if time.time() - _tn_cache["t"] < 30:
        return _tn_cache["v"]
    v = None
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5).stdout
        d = json.loads(out)
        v = [{"name": p.get("HostName"), "online": bool(p.get("Online")), "os": p.get("OS")}
             for p in (d.get("Peer") or {}).values()]
        v.sort(key=lambda x: x["name"] or "")
    except Exception:
        pass
    _tn_cache.update(t=time.time(), v=v)
    return v


def alerts(snap):
    """Warning list for the page / API: [{level: warn|bad, text}]."""
    out, g = [], snap.get("gpu") or {}
    j, m = g.get("junction"), g.get("mem")
    if j is not None and j >= 105: out.append({"level": "bad", "text": f"ジャンクション {j:.0f}°C（105 以上）"})
    elif j is not None and j >= 100: out.append({"level": "warn", "text": f"ジャンクション {j:.0f}°C（100 以上）"})
    if m is not None and m >= 90: out.append({"level": "bad", "text": f"VRAM {m:.0f}°C（90 以上）"})
    elif m is not None and m >= 85: out.append({"level": "warn", "text": f"VRAM {m:.0f}°C（85 以上）"})
    recent = list(hist)[-12:]
    cap = g.get("cap_w")
    if cap and len(recent) >= 12 and all((p.get("power_w") or 0) >= 0.97 * cap for p in recent):
        out.append({"level": "warn", "text": f"電力が上限 {cap}W に 1 分以上張り付き"})
    for e in snap.get("llama") or []:
        if e.get("expected") and e.get("status") == "down":
            out.append({"level": "bad", "text": f"llama-server {e['port']} が停止（動いているはず）"})
    return out


def track_events(snap):
    for e in snap.get("llama") or []:
        prev = _prev_llama.get(e["port"])
        if prev is not None and prev != e["status"] and (e.get("expected") or prev == "ok"):
            events.append({"t": snap["t"], "text": f"llama-server {e['port']}: {prev} → {e['status']}"})
        _prev_llama[e["port"]] = e["status"]


def daily_log(snap):
    """Append 1-minute averages to LOG_DIR/YYYY-MM-DD.csv; keep LOG_KEEP_DAYS files."""
    g = snap.get("gpu") or {}
    key = time.strftime("%Y-%m-%d %H:%M", time.localtime(snap["t"]))
    if _minute["key"] is None:
        _minute["key"] = key
    if key != _minute["key"] and _minute["rows"]:
        rows = _minute["rows"]
        def avg(k):
            v = [r[k] for r in rows if r.get(k) is not None]
            return round(sum(v) / len(v), 1) if v else ""
        def mx(k):
            v = [r[k] for r in rows if r.get(k) is not None]
            return max(v) if v else ""
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            day = _minute["key"][:10]
            path = os.path.join(LOG_DIR, day + ".csv")
            new = not os.path.exists(path)
            with open(path, "a") as f:
                if new:
                    f.write("minute,junction_avg,junction_max,edge_avg,mem_max,power_avg,cap_w,fan_avg,busy_avg,gen_tps_avg,cpu_temp_avg\n")
                f.write(",".join(str(x) for x in [_minute["key"], avg("junction"), mx("junction"), avg("edge"), mx("mem"),
                                                   avg("power_w"), rows[-1].get("cap_w") or "", avg("fan_rpm"), avg("busy"),
                                                   avg("gen_tps"), avg("cpu_temp")]) + "\n")
            for old in sorted(glob.glob(os.path.join(LOG_DIR, "*.csv")))[:-LOG_KEEP_DAYS]:
                os.remove(old)
        except OSError:
            pass
        _minute["rows"] = []
    _minute["key"] = key
    _minute["rows"].append({"junction": g.get("junction"), "edge": g.get("edge"), "mem": g.get("mem"), "power_w": g.get("power_w"),
                            "cap_w": g.get("cap_w"), "fan_rpm": g.get("fan_rpm"), "busy": g.get("busy"),
                            "gen_tps": snap.get("gen_tps"), "cpu_temp": snap.get("cpu_temp")})


def read_daily(day):
    path = os.path.join(LOG_DIR, day + ".csv")
    if not (len(day) == 10 and day.replace("-", "").isdigit() and os.path.exists(path)):
        return []
    return list(csv.DictReader(open(path)))


_ts_ip = None


def tailscale_ip():
    global _ts_ip
    if _ts_ip:
        return _ts_ip
    try:
        ip = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
        _ts_ip = ip[0] if ip else None
    except Exception:
        _ts_ip = None
    return _ts_ip


def sampler():
    global _last_sample_t
    while True:
        try:
            g = gpu()
            du = shutil.disk_usage("/")
            snap = {
                "t": int(time.time()), "gpu": g, "cpu_temp": cpu_temp(), "cpu_util": cpu_util(),
                "mem": mem(), "disk_free_gib": round(du.free / 2**30, 1), "board_fans": board_fans(),
                "uptime_s": int(float((rd("/proc/uptime", "0") or "0").split()[0])),
                "load": (rd("/proc/loadavg", "") or "").split()[:3],
            }
            now = time.monotonic()
            dt = (now - _last_sample_t) if _last_sample_t else None
            _last_sample_t = now
            snap["llama"], snap["gen_tps"] = llama(dt)
            up = [e for e in snap["llama"] if e["slots_total"] is not None]
            snap["slots_busy"] = sum(e["slots_busy"] for e in up) if up else None
            snap["slots_total"] = sum(e["slots_total"] for e in up) if up else None
            snap["load_test"] = load_test()
            snap["bench"] = bench()
            snap["tailnet"] = tailnet()
            track_events(snap)
            with lock:
                hist.append({"t": snap["t"], **({k: g.get(k) for k in ("edge", "junction", "mem", "power_w", "fan_rpm", "fan_target", "busy", "vram_used_mib")} if g else {}), "cpu_temp": snap["cpu_temp"], "gen_tps": snap["gen_tps"]})
                snap["alerts"] = alerts(snap)
                snap["events"] = list(events)
                latest.clear(); latest.update(snap)
            daily_log(snap)
        except Exception as e:
            with lock:
                latest["error"] = repr(e)
        time.sleep(SAMPLE_S)


PAGE = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>llm-box ライブ</title><style>
:root{--bg:#f6f7f9;--panel:#fff;--fg:#17202b;--mut:#5f6b7a;--line:#dde2e8;--ok:#1f8a4c;--warn:#b7791f;--bad:#c53030;--c0:#d9480f;--c1:#1c7ed6;--c2:#7048e8;--c3:#2b8a3e;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#0f1318;--panel:#171d24;--fg:#e6ebf1;--mut:#93a0b0;--line:#2a333d;--ok:#51cf66;--warn:#fcc419;--bad:#ff6b6b;--c0:#ff8a50;--c1:#4dabf7;--c2:#9775fa;--c3:#69db7c;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,"Segoe UI","Hiragino Sans","Noto Sans JP",sans-serif;padding:16px max(16px,env(safe-area-inset-right)) 32px max(16px,env(safe-area-inset-left))}
h1{font-size:20px;margin:0}.mut{color:var(--mut);font-size:12px}.top{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.t{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:0}.t .l{font-size:12px;color:var(--mut)}.t .v{font-size:26px;font-variant-numeric:tabular-nums;line-height:1.15}.t .v small{font-size:13px;color:var(--mut)}
.t.sm .v{font-size:15px;line-height:1.4;padding-top:4px}.t.warn{border-color:var(--warn)}.t.bad{border-color:var(--bad)}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}.c{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 12px;min-width:0}
.c h2{font-size:13px;margin:0 0 6px;font-weight:600}canvas{width:100%;height:180px;display:block}
.lg{display:flex;flex-wrap:wrap;gap:10px;font-size:12px;color:var(--mut)}.lg i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:-1px}
.al{border-radius:10px;padding:8px 12px;margin-bottom:10px;font-weight:600}.al.warn{background:color-mix(in srgb,var(--warn) 18%,transparent);border:1px solid var(--warn)}.al.bad{background:color-mix(in srgb,var(--bad) 18%,transparent);border:1px solid var(--bad)}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;border:1px solid currentColor;font-size:12px}
</style></head><body>
<div class="top"><h1>llm-box ライブ</h1><span class="mut" id="upd">接続中…</span></div>
<div id="alerts"></div>
<div class="grid" id="tiles"></div>
<div class="charts">
 <div class="c"><h2>GPU 温度（°C、直近）</h2><div class="lg"><span><i style="background:var(--c0)"></i>ジャンクション</span><span><i style="background:var(--c1)"></i>表面</span><span><i style="background:var(--c2)"></i>VRAM</span><span><i style="background:var(--bad)"></i>上限 110</span></div><canvas id="ct"></canvas></div>
 <div class="c"><h2>GPU 電力（W）と使用率（%）</h2><div class="lg"><span><i style="background:var(--c0)"></i>電力</span><span><i style="background:var(--c3)"></i>使用率</span></div><canvas id="cp"></canvas></div>
 <div class="c"><h2>生成速度（t/s、30 秒移動平均）</h2><div class="lg" id="lt"></div><canvas id="cr"></canvas></div>
 <div class="c"><h2>GPU ファン（rpm）</h2><div class="lg"><span><i style="background:var(--c1)"></i>実回転</span><span><i style="background:var(--c2)"></i>目標（固定・カーブ時）</span></div><canvas id="cf"></canvas></div>
 <div class="c"><h2>過去 24 時間（1 分平均）</h2><div class="lg"><span><i style="background:var(--c0)"></i>ジャンクション °C</span><span><i style="background:var(--c3)"></i>電力 W</span><span id="dd"></span></div><canvas id="c24"></canvas></div>
 <div class="c"><h2>最近の出来事</h2><div id="ev" class="mut">なし</div></div>
 <div class="c"><h2>モデル比較（最新の実行）</h2><div id="bench" class="mut">記録なし</div></div>
</div>
<p class="mut">llm-box 上で 5 秒ごとに計測。読み取り専用。Tailscale の内側からのみ見えます。</p>
<script>
const $=s=>document.querySelector(s),css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
let range=1800;
function tile(l,v,u,cls){return `<div class="t ${cls||''}"><div class="l">${l}</div><div class="v">${v??'—'}<small> ${u||''}</small></div></div>`}
function draw(cv,series,opt){const dpr=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;const x=cv.getContext('2d');x.scale(dpr,dpr);x.clearRect(0,0,w,h);
 const L=34,R=6,T=6,B=18,pts=series.flatMap(s=>s.d.filter(p=>p[1]!=null));if(!pts.length){x.fillStyle=css('--mut');x.fillText('データなし',L,h/2);return}
 const t0=opt.t0??Math.min(...pts.map(p=>p[0])),t1=opt.t1??Math.max(...pts.map(p=>p[0])),y0=opt.y0,y1=opt.y1??Math.max(...pts.map(p=>p[1]))*1.1;
 const X=t=>L+(t-t0)/Math.max(1,t1-t0)*(w-L-R),Y=v=>T+(1-(v-y0)/Math.max(1e-9,y1-y0))*(h-T-B);
 x.strokeStyle=css('--line');x.fillStyle=css('--mut');x.font='11px system-ui';x.lineWidth=1;
 for(let i=0;i<=4;i++){const v=y0+(y1-y0)*i/4,yy=Y(v);x.beginPath();x.moveTo(L,yy);x.lineTo(w-R,yy);x.stroke();x.fillText(Math.round(v),2,yy+4)}
 const span=(t1-t0)/60;x.fillText(span>=1?`${Math.round(span)}分前`:'',L,h-4);x.fillText('今',w-R-14,h-4);
 (opt.refs||[]).forEach(r=>{x.strokeStyle=css('--bad');x.setLineDash([4,3]);x.beginPath();x.moveTo(L,Y(r));x.lineTo(w-R,Y(r));x.stroke();x.setLineDash([])});
 series.forEach(s=>{x.strokeStyle=s.c;x.fillStyle=s.c;x.lineWidth=1.6;if(s.dots){s.d.forEach(p=>{x.beginPath();x.arc(X(p[0]),p[1]==null?Y(y0):Y(p[1]),3,0,7);x.fillStyle=p[2]===false?css('--bad'):s.c;x.fill()});return}
  x.beginPath();let on=false;s.d.forEach(p=>{if(p[1]==null){on=false;return}on?x.lineTo(X(p[0]),Y(p[1])):x.moveTo(X(p[0]),Y(p[1]));on=true});x.stroke()})}
async function tick(){try{const r=await fetch('api/status?history='+range,{cache:'no-store'});const s=await r.json(),g=s.latest.gpu||{},m=s.latest.mem||{},lt=s.latest.load_test;
 const j=g.junction,jc=j>=108?'bad':j>=100?'warn':'';
 const ll=(s.latest.llama||[]).map(p=>`${p.port}: ${p.status==='ok'?'稼働中':p.status==='loading'?'読込中':(p.expected?'停止':'未使用')}${p.model?' '+p.model.replace(/\.gguf$/,''):''}`).join('<br>');
 $('#tiles').innerHTML=tile('ジャンクション',j?.toFixed(0),'°C',jc)+tile('表面 / VRAM',`${g.edge?.toFixed(0)??'—'} / ${g.mem?.toFixed(0)??'—'}`,'°C')+tile('GPU 電力',g.power_w,`W / 上限 ${g.cap_w??'—'}`)+tile('生成速度（いま）',s.latest.gen_tps,`t/s・処理中 ${s.latest.slots_busy??'—'}/${s.latest.slots_total??'—'}`)+tile('GPU 使用率',g.busy,'%')+tile('GPU ファン',g.fan_rpm,`rpm / ${g.fan_max}・${g.fan_mode==='auto'?'自動':'固定'}`)+tile('VRAM 使用',g.vram_used_mib!=null?(g.vram_used_mib/1024).toFixed(1):null,`GiB / ${(g.vram_total_mib/1024).toFixed(0)}`)+tile('CPU',s.latest.cpu_util,`% / ${s.latest.cpu_temp??'—'}°C`)+tile('メモリ空き',m.avail_mib!=null?(m.avail_mib/1024).toFixed(1):null,`GiB / ${(m.total_mib/1024).toFixed(0)}`)+tile('llama-server（ポート）',ll||'—','','sm')+tile('tailnet',(s.latest.tailnet||[]).map(p=>`${p.online?'●':'○'} ${p.name}`).join('<br>')||'—','','sm')+tile('ケースファン（rpm）',(s.latest.board_fans||[]).map(f=>f.rpm).join(' / ')||'—','','sm');
 const h=s.history,now=s.latest.t,t0=now-range;
 draw($('#ct'),[{c:css('--c0'),d:h.map(p=>[p.t,p.junction])},{c:css('--c1'),d:h.map(p=>[p.t,p.edge])},{c:css('--c2'),d:h.map(p=>[p.t,p.mem])}],{y0:20,y1:115,refs:[110],t0,t1:now});
 draw($('#cf'),[{c:css('--c1'),d:h.map(p=>[p.t,p.fan_rpm])},{c:css('--c2'),d:h.map(p=>[p.t,p.fan_target||null])}],{y0:0,y1:4000,t0,t1:now});
 const al=s.latest.alerts||[];$('#alerts').innerHTML=al.map(a=>`<div class="al ${a.level}">${a.level==='bad'?'⚠ 危険':'注意'}：${a.text}</div>`).join('');
 const evs=(s.latest.events||[]).slice().reverse();$('#ev').innerHTML=evs.length?evs.map(e=>`<div>${new Date(e.t*1000).toLocaleTimeString('ja-JP')}　${e.text}</div>`).join(''):'なし';
 draw($('#cp'),[{c:css('--c0'),d:h.map(p=>[p.t,p.power_w])},{c:css('--c3'),d:h.map(p=>[p.t,p.busy])}],{y0:0,y1:260,t0,t1:now});
 const gs=h.map(p=>[p.t,p.gen_tps]),ma=gs.map((p,k)=>{const w=gs.slice(Math.max(0,k-5),k+1).filter(q=>q[1]!=null);return [p[0],w.length?w.reduce((a,q)=>a+q[1],0)/w.length:null]});
 draw($('#cr'),[{c:css('--c1'),d:ma}],{y0:0,y1:Math.max(60,...ma.map(p=>p[1]||0))*1.15,t0,t1:now});
 $('#lt').textContent=`いま ${s.latest.gen_tps??'—'} t/s・処理中 ${s.latest.slots_busy??'—'}/${s.latest.slots_total??'—'}`+(lt?`｜最新の負荷試験 ${lt.file}：${lt.requests} 件・エラー ${lt.errors}`:'');
 const b=s.latest.bench;if(b){$('#bench').innerHTML=`<div class="mut">${b.run}${(now-b.mtime)<600?'（実行中: '+b.current+'）':''}</div>`+b.models.map(m=>`<div style="display:flex;justify-content:space-between;gap:8px;font-variant-numeric:tabular-nums"><span>${m.model.replace(/-(Q|IQ|MXFP|UD)[^-]*$/,'')}</span><span>${m.passed}/${m.done} 正答・${m.wall_s}s・${Math.round(m.energy_j/Math.max(1,m.passed))} J/正答</span></div>`).join('')}
 $('#upd').textContent=`更新 ${new Date(now*1000).toLocaleTimeString('ja-JP')}・起動から ${Math.floor(s.latest.uptime_s/3600)} 時間 ${Math.floor(s.latest.uptime_s%3600/60)} 分`;
}catch(e){$('#upd').textContent='接続できません（llm-box が停止中か、Tailscale の外から開いています）'}}
async function daily(){try{const r=await fetch('api/daily',{cache:'no-store'});const d=await r.json();const pts=d.rows.map(x=>[Date.parse(x.minute.replace(' ','T'))/1000,+x.junction_max||null,+x.power_avg||null]);const t1=Date.now()/1000;$('#dd').textContent=`${d.date}・${d.rows.length} 分・保存 ${d.days.length} 日分`;draw($('#c24'),[{c:css('--c0'),d:pts.map(p=>[p[0],p[1]])},{c:css('--c3'),d:pts.map(p=>[p[0],p[2]])}],{y0:0,y1:260,refs:[110],t0:t1-86400,t1})}catch(e){}}
tick();daily();setInterval(tick,5000);setInterval(daily,60000);addEventListener('resize',tick);
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path, _, qs = self.path.partition("?")
        if path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if path == "/api/daily":
            day = time.strftime("%Y-%m-%d")
            for kv in qs.split("&"):
                if kv.startswith("date="):
                    day = kv[5:]
            days = [os.path.basename(f)[:-4] for f in sorted(glob.glob(os.path.join(LOG_DIR, "*.csv")))]
            return self._send(200, json.dumps({"date": day, "days": days, "rows": read_daily(day)}), "application/json")
        if path == "/api/status":
            sec = 1800
            for kv in qs.split("&"):
                if kv.startswith("history="):
                    try:
                        sec = max(60, min(HISTORY_S, int(kv[8:])))
                    except ValueError:
                        pass
            with lock:
                cut = int(time.time()) - sec
                body = json.dumps({"latest": dict(latest), "history": [p for p in hist if p["t"] >= cut]})
            return self._send(200, body, "application/json")
        self._send(404, "not found", "text/plain")


def main():
    threading.Thread(target=sampler, daemon=True).start()
    ip = None
    for _ in range(120):  # wait for the tailnet address after boot
        ip = tailscale_ip()
        if ip:
            break
        time.sleep(5)
    if not ip:
        raise SystemExit("no tailscale ip; refusing to bind elsewhere")
    ThreadingHTTPServer((ip, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
