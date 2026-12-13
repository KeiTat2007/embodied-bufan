#!/usr/bin/env bash
export DISPLAY="${DISPLAY:-:0}"
zenity --question --title "world 标定：重新采集确认" --width=640 \
  --ok-label="确认，开始" --cancel-label="取消" \
  --text "即将起栈使能双臂，并把它们移动到观察位，然后采集 world 标定。\n\n请逐项确认：\n1) 左臂电机已断电重启，12 号（肩 roll）的锁存故障已清除\n2) 左臂肩 roll 已在 URDF 限位内（上次读数 -1.582，限位 -1.5708）\n3) 标定板已平放在桌面中央\n4) 机械臂运动范围内无人，桌面无遮挡\n\n本次会沿用已有的 4 组数据（~/.calib/dsh_calib_4/world/world_calib.json），\n只需再采 6 组即可凑够 10 组；每个位姿变位后等 15 秒再拍。\n\n头相机外参不会写入（除非另外确认）。"
rc=$?
echo "zenity_exit=$rc"
