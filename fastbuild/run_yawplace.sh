#!/usr/bin/env bash
# 转腕放置（fastbuild.yawplace）的入口。环境和官方 scripts/run_grab_flow.sh 一样：
# source ROS 和官方工作区、沿用当前官方会话目录、过官方 preflight（ROS 域 + 标定）、自适应绑核，
# 然后跑 python3 -m fastbuild.yawplace（它把官方 grab_flow.py 当库用：同一个 .grab_state.json、同一个闸门）。
#
# 官方 lite-grasp 目录：环境变量 LITE_GRASP_PKG 或 HARNESS_LITE_GRASP（fastbuild 会自动设）。
#
#   bash fastbuild/run_yawplace.sh place_block '{"x":0.05,"y":-0.40}' 0.4825 --yaw 30 --dry
#
# 不改官方任何文件。官方 run_grab_flow.sh 改了环境准备的步骤时，这里要跟着改。
set -eo pipefail

_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
REPO="$(dirname "$_SELF_DIR")"
PKG="${LITE_GRASP_PKG:-${HARNESS_LITE_GRASP:-}}"
if [[ -z "$PKG" || ! -f "$PKG/scripts/grab_flow.py" ]]; then
    echo "[run_yawplace] 找不到官方 lite-grasp（设 LITE_GRASP_PKG=<lite-grasp 目录>）：'$PKG'" >&2
    exit 4
fi
_find_ws() {
    local d="$1"
    while [ "$d" != "/" ] && [ -n "$d" ]; do
        if [ -d "$d/src" ] && [ -d "$d/install" ]; then printf '%s\n' "$d"; return 0; fi
        d="$(dirname "$d")"
    done
    return 1
}
WS="${LITE_WS:-$(_find_ws "$PKG" || printf '%s\n' "$PKG")}"

source /opt/ros/jazzy/setup.bash >&2
# shellcheck disable=SC1090
source "${WS}/install/setup.bash" >&2
export LITE_WS="$WS"
export LITE_GRASP_PKG="$PKG"

# 会话目录：和官方一样读 grasp_runs/.current_session（放置不会是会话的第一步，不新建会话）
RUN_ROOT="${LITE_GRASP_ROOT:-${WS}/grasp_runs}"
if [[ -z "${LITE_GRASP_OUT:-}" ]]; then
    SID_FILE="${RUN_ROOT}/.current_session"
    if [[ -s "$SID_FILE" ]]; then
        SID="$(head -n1 "$SID_FILE")"
    else
        SID="$(date +%Y%m%d_%H%M%S)_$$"
        mkdir -p "$RUN_ROOT"
        printf '%s\n' "$SID" > "$SID_FILE"
    fi
    export LITE_GRASP_OUT="${RUN_ROOT}/sessions/${SID}"
fi
mkdir -p "$LITE_GRASP_OUT"
export LITE_PREFLIGHT_FILE="${LITE_PREFLIGHT_FILE:-${RUN_ROOT}/preflight.json}"

PREFLIGHT="${PKG}/scripts/preflight.sh"
if [[ ! -x "$PREFLIGHT" ]]; then
    echo "[run_yawplace] 拒绝启动：缺少 ${PREFLIGHT}" >&2
    exit 4
fi
if _domain="$(bash "$PREFLIGHT" ensure --phase place_block)"; then
    :
else
    _rc=$?
    if (( _rc == 5 || _rc == 6 )); then exit "$_rc"; fi
    echo "[run_yawplace] 拒绝启动：开工闸门未通过（domain/标定）。" >&2
    exit 4
fi
export ROS_DOMAIN_ID="$_domain"
export ROS_HOME="${ROS_HOME:-${WS}/roslog}"
export LITE_DA_PROBE="${LITE_DA_PROBE:-0}"
export LITE_MOTION_PORT="${LITE_MOTION_PORT:-legacy}"
export PYTHONPATH="${PKG}:${REPO}${PYTHONPATH:+:$PYTHONPATH}"

_layout_exports="$(/usr/bin/python3 -m lite_grasp_agent.cpu_layout --export 2>/dev/null || true)"
if [[ -n "$_layout_exports" ]]; then
    eval "$_layout_exports"
fi
export LITE_NICE="${LITE_NICE:-5}"
echo "[run_yawplace] ROS_DOMAIN_ID=$_domain 会话产物：$LITE_GRASP_OUT" >&2

if [[ -n "${LITE_TASKSET:-}" ]]; then
    exec taskset -c "$LITE_TASKSET" nice -n "$LITE_NICE" /usr/bin/python3 -m fastbuild.yawplace "$@"
else
    exec nice -n "$LITE_NICE" /usr/bin/python3 -m fastbuild.yawplace "$@"
fi
