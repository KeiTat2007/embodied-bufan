# 交接文档：小卓 Prime Lite 相机标定

> 交接时间：2026-12-13 ~10:30（黑客松最后一天）
> 交接人：Qoder 会话；接手：Codex
> 一句话现状：**两臂腕相机手眼标定已完成并写入 URDF / handeye JSON；头相机 world 标定 10/10 完成并归档，但头相机外参按要求未写入；栈已安全收尾停机。**

---

## 1. 环境与必须知道的前提

| 项 | 值 |
|---|---|
| 工作区 | `$HOME/bisia/lite_hackthon_repo-main_new/lite_ws`（下称 `$LITE_WS`） |
| URDF | `$LITE_WS/src/lite_move_controller/lite_ik_node/config/model/lite_000_asm.urdf`（新布局，不是 skill 默认的 `src/Lite_IK_node/...`） |
| 手眼 JSON | `$LITE_WS/.dsh/skills/lite-grasp/config/wrist_camera_handeye.json` |
| 标定数据 | 只放 `~/.calib/`（skill 铁律 10） |
| ROS 域 | **`ROS_DOMAIN_ID=12`**（PhysBrain TEAM 02 / token 见接入卡，不入库） |
| 新 skill 包 | `$HOME/bisia/skills/`（比工作区里 `.dsh/skills/` 的新，见 §4.5） |
| 环境脚本 | `/tmp/world_env.sh`（等价于 `~/bisia/world-local.sh` 导出的环境，**但不含 codex 启动**） |

### 1.1 domain 没有固化（必看）

新开终端**不会**自动带 `ROS_DOMAIN_ID`：

- `lite_hackthon_repo-main_new/tools/domain.env` **不存在** → `tools/env.sh` 会报「还没有设置 ROS_DOMAIN_ID」
- `~/.bashrc` 第 125 行 source 的是 `.../lite_hackthon_repo-main/tools/env.sh`（少了 `_new`），路径不存在，空转

**每次都要手动 `export ROS_DOMAIN_ID=12`**；要固化就建 `tools/domain.env` 写 `ROS_DOMAIN_ID=12`，并把 `.bashrc` 路径改成 `lite_hackthon_repo-main_new`。
同时必须带上 `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_LOCALHOST_ONLY=1`，否则新节点看不到在跑的栈。

### 1.2 起栈必须满足的三件事

1. **pinocchio SONAME 软链**：`move_controller_node` 按 pinocchio 4.0.0 链接，ROS Jazzy 源里是 4.1.0，缺软链会 `exit 127`（`error while loading shared libraries: libpinocchio_parsers.so.4.0.0`）。修：`./tools/setup_pinocchio_compat.sh`（`third_party/pinocchio-4.0.0` 已下载，只建软链）。
2. **bringup 加 `update_rate:=50`**：默认 100 会让 can1（右臂）在负载下崩。
3. **运控用 Kp=60**：`default_stiffness: 40` 太软（指尖误差 25–40 mm）。用 `/tmp/grasp_params_kp60.yaml` 替换 `params_file:=`；内容 = skill 的 `grasp_params.yaml` 只把 `default_stiffness` 40→60。

以上三条我是通过 monkey-patch `lite_grasp_agent.stack._spawn` 注入的（见 `/tmp/calib_up.py`）。

### 1.3 `/tmp` 会被清空 → 脚本已备份到工作区

本轮用的辅助脚本都从 `/tmp` **拷到了 `$HOME/bisia/handover_scripts/`**（21 个），
文档里写的 `/tmp/xxx` 都可以换成 `~/bisia/handover_scripts/xxx`：

- 起栈/环境：`world_env.sh`（等价 `world-local.sh` 的环境）、`calib_env.sh`、`calib_up.py`（注入 update_rate:=50 + Kp=60）
- world 标定：`world_continue.py`（沿用已有位姿续采、patch 观察位姿表）、`world_confirm.sh`（弹窗确认）、`archive_world_run.py`（归档）
- 手眼：`calib_capture.py`（采集）、`calib_survey.py`（姿态普查）、`calib_right_scan.py`（贪心扫描）、
  `calib_solve.py`（fx 扫掠对比）、`calib_pick2.py`（合并两臂结果+判据）、`calib_apply.py`、`calib_verify.py`
- 诊断：`calib_board.py`（板模型残差+深度闭合）、`calib_health.py`（体检）、`stream_check.py`（三路取流）、
  `calib_snap.py`（抓当前三相机画面）、`calib_arms_find.py`（按模型搜观察位姿）、
  `right_raise.py` / `right_roll_out.py`（右臂微调实测）
- 收尾：`calib_close2.py`（慢速到安全低位 → 卸力 → 停栈）
- 参数：`grasp_params_kp60.yaml`（运控 Kp=60）

注意这些脚本里的路径是本机绝对路径（`$HOME/bisia/...`），换机器要改。

---

## 2. 已完成的工作

### 2.1 两臂腕相机手眼标定（`~/.calib/dsh_calib_4`）—— 已应用

| | 左臂 | 右臂 |
|---|---|---|
| 有效视角 | 16/16 | 16/16 |
| 内参 RMS | 2.754 px | 2.771 px |
| fx / fy | 542.86 / 544.89 | 538.28 / 536.36 |
| cx / cy | 794.9 / 294.6 | 503.1 / 393.8 |
| 板位置散布中位（PARK） | 11.9 mm | 4.7 mm |
| 手眼 xyz (m) | [0.045735, −0.047135, 0.067561] | [0.064698, −0.006052, 0.058345] |
| 手眼 rpy (rad) | [−1.819673, 0.050578, −2.554119] | [−1.851397, 0.003448, −1.559940] |

- 方法选 **PARK**（TSAI/PARK/HORAUD 共识；ANDREFF 每次都偏离共识 ~60 mm，不要用）
- 两臂反算板世界位置互差 **16.8 mm**（判据 <50 mm ✓）
- TSAI/PARK/HORAUD 平移互差：左 3.22 mm（判据 <3 mm，略超）、右 1.18 mm ✓
- 固定 fx（主点锁画面中心）的解在所有指标上都更差（rms 4.4–5.2 px），**保留自由焦距解**
- 已写入：URDF `left/right_wrist_camera_joint` + `wrist_camera_handeye.json`；URDF 旧值备份 `lite_000_asm.urdf.bak.20261213_083034`
- 头相机独立验证（`calib_verify`）：左臂中位 64.1 px、右臂 25.6 px。**这个数不是判据**（skill §0.5.5：头↔腕投影差由头相机主导），当时头相机外参还没标定

### 2.2 头相机 world 标定（`~/.calib/dsh_calib_5`）—— 已归档，**未写入 URDF**

- **10/10 组三路位姿**（头/左腕/右腕同时拍，变位后等 15 s），20 个样本
- 两条腕链板位置互差 43–63 mm（判据 ≤120 mm ✓）
- `T_world_head` 左链 t=[0.0103, −0.0867, 1.0066] m，**std 3.13 mm**
- `T_world_head` 右链 t=[0.0798, −0.0679, 0.9971] m，**std 5.67 mm**
- 平均 t=**[0.0451, −0.0773, 1.0018] m**，与 URDF 标称差 **55.3 mm**
- 前 4 组沿用 `dsh_calib_4/world/world_calib.json`，后 6 组是 12-13 新采的

### 2.3 §6.4 深度 + IMU 校验（头部安装的独立基准）

- 深度拟合地面：39497/56068 内点，rms 3.12 mm，相机离地 **535.0 mm**
- `angle(accel, 地面法向) = 1.28°`（判据 <2° ✓，地面水平）
- accel 走**内核 IIO sysfs**（ROS accel 话题没数据）；IIO 原始轴要乘 `diag(-1,1,-1)` 才是相机系
- 两个头部位姿候选与重力夹角都是 **2.68°**（判据 <2°，**略超**）

### 2.4 收尾与归档（已完成）

- 两臂慢速 jpath 到安全低位（左误差 0.004 rad、右 0.0134 rad）→ 卸力校验 `mode_name=ZERO_TORQUE`、`unloaded_verified: true` → 停栈（15 个进程全退出，can0/can1 静默，相机设备释放）
- 归档：`~/.calib/dsh_calib_5/{final_extrinsics.json, README.md, world/world_calib.json, world_calib_summary.json, head_depth_imu.json, head_check.jpg}`；`~/.calib/dsh_calib_4/`（两臂手眼原始观测 `result_left.json` / `result_right.json` / `solved.json` / `apply_source.json`）；`~/.calib/current`（deployed + run 快照，含手工补拷的新布局 URDF）；`~/.calib/INDEX.md` 已追加两条
- RViz（skill 最后一步）已跑完退出

---

## 3. 未完成 / 待办

1. **头相机外参没有写入 URDF**（用户明确要求「未经另外确认不得写」）。
   - 写入条件：skill 要求 ≥10 组（已满足）+ §6.4 通过（目前 2.68°，**略超 2° 判据**）+ 用户确认
   - 建议：先复核头部安装/光心，再决定是否按 world 结果改 `head_camera_joint`；world 结果已归档（`dsh_calib_5/world/world_calib.json`）
   - **影响**：抓取流程用头相机定位物体时仍是 URDF 标称值，会差约 55 mm
2. **左右两条腕链算出的 `T_world_head` 在 x 方向差约 70 mm** → 其中一条链有系统误差，最可能是**左臂 `shoulder_roll` 已知运动学误差（~140 mm/rad）**。按 skill 规则只记录，**不要用 world 结果反改手眼外参**。
3. **ROS_DOMAIN_ID 未固化**（见 §1.1）。
4. **抓取流程还没跑通**（本次没碰）。历史结论：抓取需要 `default_stiffness: 60`、`gripper_tip_middle_link` 是指尖、咬合深度要 45–55 mm、40 mm 方块要垫高 4–5 cm；`pipeline.descend()` 没有 `arm` 参数（写死右臂）；抓取 skill 的 preflight 需要两臂手眼（现在两臂都有了，可以过门禁）。

---

## 4. 踩过的坑（接手必读）

### 4.1 电机推到限位附近会堵转过载 → 两臂一起下沉

- 12-12 右臂 27 号（右腕 pitch）、12-13 左臂 12 号（左肩 roll）都报过 `fault_bits=0x10 [堵转过载]`（温度读数 97/102 °C **不可信**，实测电机不烫）
- 锁存故障 `set_enabled` 清不掉，**只有给那条臂的电机断电重启**（先扶住手臂，没有刹车）
- 故障会让桥降级到 FAULT，**两条臂一起下沉**（左臂采集就是被右臂的 can1 故障拖垮的）
- 姿态搜索/普查必须留限位余量（我最后用 0.08 rad），不要把关节推到限位附近

### 4.2 USB-CAN 重新枚举后 5 个接口全 DOWN

- 拔插线/断电重启后，can0–can4 全部回到 DOWN，驱动会刷 `CAN write() returned -1 (No such device or address)`
- **必须先停栈**（驱动在跑时不能动 CAN），再 `sudo $HOME/bisia/lite_hackthon_repo-main_new/tools/can_up.sh apply`
- 拉起后要确认映射没变：can0 = 左臂（id 11–18）、can1 = 右臂（id 21–28）
- can2/can3/can4 是空备用口，不要用

### 4.3 标定板必须平放在桌面中央

- 板在桌面（原位置附近）时三台相机 54/43/25，一次就过
- 板**垫高**（纸箱/周转箱）或**放到地上**：模型搜 12 个最优姿态，实测最多 0 个 marker——肩到板心约 657 mm，手臂够不到板上方
- 桌面高度变化**不影响**已有数据（手眼解算每个视角各自 PnP，world 公式里板位姿抵消），但会影响抓取时的目标 z

### 4.4 腕相机观察位姿不能用 stock 默认

- stock `pipeline.QDEMO`（右臂基准）**看不到板**（1 个 marker）；镜像基准位也只有 11 个
- 12-13 是用**逐关节贪心扫描 + 姿态普查**挑出的姿态表：`~/.calib/dsh_calib_4/survey/{left,right}_table.json`（两臂各 16 个姿态，全部 ≥15 marker）
- world 标定里要用这张表：patch `core.poses` 和 `pipeline.ARM_DEMO`（见 `/tmp/world_continue.py`）
- 左右腕相机判定（by-path，不要写死 /dev/videoN）：
  `left = /dev/v4l/by-path/pci-0000:00:14.0-usb-0:4.2:1.0-video-index0`（video10）
  `right = /dev/v4l/by-path/pci-0000:00:14.0-usb-0:4.3:1.0-video-index0`（video8）

### 4.5 新旧 skill 包的差异（`~/bisia/skills` vs 工作区 `.dsh/skills`）

新包（`$HOME/bisia/skills/lite-camera-calibration`）改了三处，**world 标定要用新包**：

1. `scripts/world_calib.py`：`WRIST_FULL_MARKERS` 30 → **20**（30 会让脚本动不动花 40–50 s 自调臂，弹窗像卡死）
2. `scripts/world_calib.py`：一致性门限**只比两条腕链**。旧版把头链也算进去，而头链用的 `T_world_head_urdf` 正是本次要解的量 → 循环论证；头部外参一偏，**每个板位姿都会被拒**
3. `lite_calib_agent/core.py`：`LEFT_DEMO` 不再写死，左臂采集基准改用 `pipeline.LEFT_QDEMO`（和右臂严格镜像）。注意 `core.LEFT_DEMO` **在新包里已经不存在**

`~/bisia/skills/lite-grasp` 也有改动（含新增 `remote.py`），但 `world-local.sh` 把 `LITE_GRASP_PKG` 指向**工作区**那份，所以实际跑的是工作区的 `lite_grasp_agent`。

### 4.6 工具链的坑

- `pgrep -f` / `pkill -f` **会匹配到执行它的那个 shell**（自杀，exit 143）→ 一律按 PID 杀
- 管道 `| tail` 会把后台命令的输出**缓冲到进程结束**才吐出来 → 要看进度就别加 `| tail`，重定向到日志文件
- 前台 `sleep` 超过 25 s 会被自动挪到后台
- `/tmp` 跨会话会被清空
- 多行 `bash -c '…'` 在重置后的 cwd 下会失败 → 写成脚本文件再用一行调用

---

## 5. 常用命令

```bash
# 环境（每次新终端都要）
export ROS_DOMAIN_ID=12 ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST ROS_LOCALHOST_ONLY=1
source /opt/ros/jazzy/setup.bash
source $HOME/bisia/lite_hackthon_repo-main_new/lite_ws/install/setup.bash
export LITE_WS=$HOME/bisia/lite_hackthon_repo-main_new/lite_ws
export PYTHONPATH=$HOME/bisia/skills/lite-camera-calibration:$LITE_WS/.dsh/skills/lite-grasp:$PYTHONPATH

# 起栈（必须带 update_rate:=50 和 Kp=60，见 §1.2）
source /tmp/world_env.sh && python3 /tmp/calib_up.py

# 停栈（先摘运动服务 watchdog，再 safe_stop）
PID=$(ps -eo pid,args --no-headers | grep "python3 -m lite_grasp_agent.motion_service" | grep -v grep | awk '{print $1}' | head -1); kill -TERM $PID
$HOME/bisia/lite_hackthon_repo-main_new/tools/safe_stop.sh -y

# CAN 掉了（栈必须已停）
sudo $HOME/bisia/lite_hackthon_repo-main_new/tools/can_up.sh apply

# 只读检查（新 skill 包自带）
cd $HOME/bisia && export ROS_DOMAIN_ID=12 && bash world-local.sh --check

# world 标定续采（沿用已有位姿，再采满 10 组）
source /tmp/world_env.sh && python3 /tmp/world_continue.py

# 归档
source /tmp/world_env.sh && python3 /tmp/archive_world_run.py
python3 $HOME/bisia/skills/lite-camera-calibration/scripts/calib_store.py snapshot --run ~/.calib/dsh_calib_5
```

---

## 6. 文件位置速查

| 内容 | 路径 |
|---|---|
| 两臂手眼原始观测/解算 | `~/.calib/dsh_calib_4/{result_left.json,result_right.json,result.json,solved.json,apply_source.json}` |
| 两臂姿态普查表（world 标定要用） | `~/.calib/dsh_calib_4/survey/{left,right}_table.json` |
| 板模型校验 / 相机左右判定 | `~/.calib/dsh_calib_4/{board_check,camid}/` |
| world 标定 10 组 | `~/.calib/dsh_calib_5/world/world_calib.json` + `head_XX/left_XX/right_XX.jpg` |
| world 汇总 / §6.4 | `~/.calib/dsh_calib_5/{world_calib_summary.json,head_depth_imu.json,head_check.jpg}` |
| 本轮归档 | `~/.calib/dsh_calib_5/{final_extrinsics.json,README.md}` |
| 已部署快照 | `~/.calib/current/{deployed,run}/` |
| 跨次索引 | `~/.calib/INDEX.md` |
| 板模型 | `~/.calib/board.json`（ChArUco 12×9 / 30 mm / 22.5 mm / DICT_5X5_100 / ids 0–53 / ydown=true） |
| 相机映射 | `~/.calib/cameras.json` |
| URDF 旧值备份 | `$LITE_WS/src/lite_move_controller/lite_ik_node/config/model/lite_000_asm.urdf.bak.20261213_083034` |

---

## 7. 判据速查（skill §5 / §6.3）

- 手眼：板模型重投影 <1.5 px；内参 RMS <3 px；单臂板位置散布中位 <20 mm；TSAI/PARK/HORAUD 平移互差 <3 mm；两臂反算板世界位置互差 <50 mm
- world：≥10 组三路位姿；`T_world_head` 平移 std 毫米级；链间板位置差 ≤120 mm
- §6.4：`angle(accel, 地面法向) <2°`；候选与重力夹角 <2°；高度差 <20 mm
- 铁律：位姿变化后停 15 s 再拍；每次标定新建 `~/.calib/dsh_calib_N`；标定数据只放 `~/.calib`；收尾必须 demo→缓慢下垂→卸力→停栈→归档→RViz（禁止从高位直接卸力）
