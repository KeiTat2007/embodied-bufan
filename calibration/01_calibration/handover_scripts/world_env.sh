#!/bin/bash
# 与 world-local.sh 导出的本机环境一致（不启动 codex）
cd "$HOME/bisia"
export LITE_WS="$PWD/lite_hackthon_repo-main_new/lite_ws"
export WS="$LITE_WS" LITE_CALIB_ROOT="$HOME/.calib"
export LITE_GRASP_PKG="$WS/.dsh/skills/lite-grasp"
export LITE_GRASP_AGENT="$LITE_GRASP_PKG" LITE_CALIB_JSON="$LITE_GRASP_PKG/config/wrist_camera_handeye.json"
export LITE_CALIB_BUNDLE="$PWD/skills/lite-camera-calibration"
export LITE_PREFLIGHT="$PWD/skills/lite-grasp/scripts/preflight.sh"
export LITE_URDF="$WS/src/lite_move_controller/lite_ik_node/config/model/lite_000_asm.urdf"
export LITE_CALIB_BOARD="$HOME/.calib/board.json"
unset LITE_WORLD_OUT LITE_CALIB_OUT LITE_CALIB_ARCHIVE
source /opt/ros/jazzy/setup.bash
source "$WS/install/setup.bash"
export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_LOCALHOST_ONLY=1
export ROS_DOMAIN_ID=12
export PYTHONPATH="$LITE_CALIB_BUNDLE:$LITE_GRASP_PKG:${PYTHONPATH:-}"
for arm in left right; do
  dev=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["wrist"][sys.argv[2]])' "$HOME/.calib/cameras.json" "$arm")
  export "LITE_WRIST_${arm^^}=$dev"
done
