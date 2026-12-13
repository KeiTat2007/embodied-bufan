#!/usr/bin/env bash
# 仅模拟。每次使用独立目录，不读取真机任务记录。
set -euo pipefail
here="$(cd -- "$(dirname -- "$0")" && pwd)"
cd "$here/../prime-lite-team"
export HARNESS_TUNING="$here/tuning.yaml"
export HARNESS_LITE_GRASP="$here/../lite_hackthon_repo-main_new/lite_ws/.dsh/skills/lite-grasp"
unset PB_URL PB_TOKEN
FASTBUILD_RUN_DIR="$(mktemp -d /tmp/prime40-sim.XXXXXXXX)"
export FASTBUILD_RUN_DIR
echo "模拟记录保存在 $FASTBUILD_RUN_DIR"
layout=block-lab/block-layout.v3.demo.json
python3 -m harness.cli check-config > "$FASTBUILD_RUN_DIR/tuning.json"
python3 -m fastbuild.cli check-config > "$FASTBUILD_RUN_DIR/fast-config.json"
python3 -m harness.cli plan "$layout" --text
python3 -c 'import json,sys; v=json.load(sys.stdin)["values"]; print(json.dumps({"format":"team-sim-scenario/1", **{k.split(".")[1]:v[k] for k in ["block.edge_mm","gripper.finger_width_mm","gripper.finger_thickness_mm"]}}))' < "$FASTBUILD_RUN_DIR/tuning.json" > "$FASTBUILD_RUN_DIR/tuning-scenario.json"
python3 -m fastbuild.cli start "$layout" --sim "$FASTBUILD_RUN_DIR/tuning-scenario.json"
python3 -m fastbuild.cli auto > "$FASTBUILD_RUN_DIR/auto.json" || { cat "$FASTBUILD_RUN_DIR/auto.json"; exit 1; }
python3 -m fastbuild.cli report --text
