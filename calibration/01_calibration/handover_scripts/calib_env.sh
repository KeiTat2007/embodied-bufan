#!/bin/bash
source /opt/ros/jazzy/setup.bash
source $HOME/bisia/lite_hackthon_repo-main_new/lite_ws/install/setup.bash
export ROS_DOMAIN_ID=12
export ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
export ROS_LOCALHOST_ONLY=1
export LITE_WS=$HOME/bisia/lite_hackthon_repo-main_new/lite_ws
export PYTHONPATH=$LITE_WS/.dsh/skills/lite-camera-calibration:$LITE_WS/.dsh/skills/lite-grasp:$PYTHONPATH
export LITE_CALIB_OUT=$HOME/.calib/dsh_calib_4
export LITE_MOTION_PORT=legacy
