#!/bin/bash
# Agent-task comparison (stage 9b): 150W cap + GPU fan ~2600 rpm (same auto-restore unit as
# stages 5c/6), port 8090 marked expected only while running. Restores 200W + automatic fan.
OUT=~/ev/agentbench-$(date +%Y%m%d-%H%M)
mkdir -p "$OUT"
echo "### agentbench start $(date -Is) out=$OUT"
echo 8090 | sudo tee /var/lib/llm-box/llama-expected >/dev/null
H=$(for d in /sys/class/drm/card[0-9]/device; do [ "$(cat $d/device)" = 0x66af ] && ls -d $d/hwmon/hwmon* | head -1; done)
cleanup() {
  sudo systemctl stop gpu-fan-test 2>/dev/null
  sudo systemctl restart gpu-powercap.service
  sudo truncate -s 0 /var/lib/llm-box/llama-expected
  echo "restored: pwm1_enable=$(cat $H/pwm1_enable) power1_cap=$(( $(cat $H/power1_cap)/1000000 ))W expected='$(cat /var/lib/llm-box/llama-expected)'"
  echo "### agentbench end $(date -Is)"
}
trap cleanup EXIT
echo $((150*1000000)) | sudo tee $H/power1_cap >/dev/null
sudo systemctl reset-failed gpu-fan-test 2>/dev/null
sudo systemd-run --unit=gpu-fan-test -p ExecStopPost=/usr/local/sbin/gpu-fan-auto.sh -p RuntimeMaxSec=14400 /usr/local/sbin/gpu-fan-hold.sh 2600
sleep 3; echo "cap=$(( $(cat $H/power1_cap)/1000000 ))W fan1_enable=$(cat $H/fan1_enable)"
~/src/llama.cpp/build/bin/llama-server --version 2>&1 | tail -2 | tee "$OUT/llama-build.txt"
git -C ~/src/llama.cpp log -1 --format="commit %H %cd" | tee -a "$OUT/llama-build.txt"
python3 ~/tools/agentbench_fix.py "$OUT" ~/models/MiniCPM5-15B-A2.5B-Q4_K_M.gguf ~/models/gpt-oss-20b-MXFP4.gguf
echo "dmesg amdgpu: $(sudo dmesg | grep -ciE 'amdgpu.*(timeout|reset|fault|hang)') alerts"
