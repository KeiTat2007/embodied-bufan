# 教程：用 MuJoCo 物理仿真完成一个"搭桥"任务（交接给 AI 执行）

> 写给接手的 AI。照做即可，遇到和本文不符的情况，以实测为准，并在最后的报告里写明。
> 全程用中文汇报。命令、路径、变量名保持原样。

## 0. 目标和验收

用主办方官方的 Lite 双臂 MuJoCo 模型做一段**物理仿真**：机械臂从取料区依次抓起 3 块 40 mm 立方体，
在底板上搭一座"桥"：两块桥墩并排放在底板上（中间留约 8 mm 的缝），第三块横跨在两块桥墩上面。

验收（全部满足才算完成）：

1. 积木都是自由刚体，靠夹爪摩擦力夹起来，**不许**用焊接约束、直接改积木位置、关掉重力等作弊手段。
2. 搭完后静置 2 s，自动检查并打印：
   - 两块桥墩底面贴着底板（z 误差 < 3 mm），中心离目标 < 8 mm，倾斜 < 5°；
   - 桥面块底面高度 = 底板顶面 + 40 mm（误差 < 3 mm），同时压在两块桥墩上（和两块的 xy 重叠都 > 10 mm），倾斜 < 5°。
3. 输出一段 MP4（1280×720 或 1920×1080，30 fps），画面带中文字幕说明当前步骤，结尾显示检查结果。
4. 写一份 `README.md` 说明结果、参数、哪些是物理仿真、哪些是脚本写死的（见第 9 节）。

时间预算：约 2 小时。**每步都有时间上限**（见各节），超时就按"退路"处理，不要死磕。

## 1. 环境

本机是 Windows，Python 3.13（`python`），已经装好：

- `mujoco` 4.1.0（官方 PyPI 超时，是从 USTC 镜像装的：`python -m pip install -i https://mirrors.ustc.edu.cn/pypi/simple mujoco`）
- `numpy`、`Pillow`、`imageio-ffmpeg`（自带 ffmpeg，路径用 `imageio_ffmpeg.get_ffmpeg_exe()` 取）

先自检：

```powershell
python -c "import mujoco, numpy, PIL, imageio_ffmpeg; print(mujoco.__version__)"
```

在 Ubuntu 上也能做：`pip install mujoco pillow imageio-ffmpeg`，把下文的 Windows 路径换成对应路径。
无显示器的 Linux 离屏渲染要设 `MUJOCO_GL=egl`（或 `osmesa`）。

## 2. 文件位置

| 路径 | 说明 |
|---|---|
| `D:\hackathon\lite_hackthon_repo\lite_ws\src\lite_motor_controller\lite_description\mjcf\lite.xml` | 官方 MuJoCo 模型。**只读，不要改**，所有改动用 `MjSpec` 在内存里做 |
| `D:\hackathon\lite_hackthon_repo\lite_ws\.dsh\skills\lite-grasp\lite_grasp_agent\pipeline.py` | 官方抓取代码（参考它的姿态约定、种子和抓取深度，**只读**） |
| `D:\hackathon\sim_videos\mujoco_bridge\mjlite.py` | 已写好的场景、控制和逆解模块（见第 3 节，**部分未验证**） |
| `D:\hackathon\sim_videos\mujoco_bridge\` | 所有新文件都放这里：`bridge.py`（主脚本）、视频、`README.md` |
| `D:\hackathon\sim_videos\render3d.py` | 之前做的示意动画，字幕和 HUD 的画法可以参考（Pillow 画中文用 `C:/Windows/Fonts/msyh.ttc`） |

不要往 `D:\hackathon\team-repo` 提交任何东西（除非用户另外要求）；不要改主办方仓库。

## 3. 已经确认的事实（本机实测）

### 3.1 官方模型 `lite.xml`

- 双臂，各 7 个关节，顺序：`shoulder_pitch, shoulder_roll, shoulder_yaw, elbow_pitch, wrist_yaw, wrist_roll, wrist_pitch`，
  前缀 `left_` / `right_`。夹爪是滑轨关节 `left_gripper`，另一指 `left_gripper_passive_joint` 用 equality 跟随（右臂同理）。
- 关节限位（左臂；右臂部分符号相反，以 xml 为准）：shoulder_pitch [−3.14, 0.785]，shoulder_roll [−1.57, 1.92]，
  shoulder_yaw ±1.57，elbow_pitch [−2.356, 0]，wrist_yaw ±1.57，**wrist_roll ±0.698，wrist_pitch ±0.785**（手腕活动范围小，是可达性的主要瓶颈）。
- 执行器原来全是力矩 `motor`：肩肘 14–17 N·m，手腕 4 N·m，夹爪 4 N。
- 没有 `<camera>`，只有 site：`head_camera_link`（世界坐标约 (0, −0.108, 1.01)）、`left/right_wrist_camera_link`、
  `left/right_gripper_tip_middle_link`（指尖中点，抓取的参考点）。
- 碰撞体：连杆是简化的圆柱和盒子（group 3），两个手指各有一个碰撞网格 `*_gripper_finger_*_link_collision`。
  可视网格 `contype=0`，不参与碰撞。
- 世界坐标系和官方抓取代码一致：**机器人面朝 −y**，桌上物体在 y 为负的一侧，+x 是左臂一侧。
  官方默认桌面高度 `TABLE_Z_DEFAULT = 0.4425` m，官方自测物体在 y = −0.46 ~ −0.68。
- 零位是"T 字"姿势：两臂向两侧水平伸直，左指尖约在 (0.66, −0.012, 0.80)。

### 3.2 夹爪

- 关节值越大开得越大。两指**连杆原点**的距离 = 0.0705 + 2·q（m），q ∈ [0, 0.047]。
- 指面实际间隙和 q 的关系**还没量**，要在第 5 步实测（官方文档：全开约 78–83 mm）。

### 3.3 官方姿态约定（`pipeline.make_orientation`，务必照用）

- 工具坐标系就是 `gripper_tip_middle_link` site 的坐标系：**x 轴 = 开口轴**（两指连线方向），**z 轴 = 接近方向**（指向手指外）。
- 开口轴必须**严格水平**（两指等高，否则一指压到积木、另一指擦过去）。
- 接近方向 = cos(tilt)·(0,0,−1) + sin(tilt)·d，其中 d 是水平且垂直于开口轴的方向，sign 选 d 的正负。
  顶抓 tilt 在 (0, 20, 30, 40) 里搜，两个 sign 都试。
- 逆解种子用官方观察位（`ARM_DEMO`、`LEGACY_DEMO`，已抄进 `mjlite.SEEDS`）。
- 其他官方常数：`PRE_DZ = 0.10`（预抓位在顶面上方 10 cm），`SAFE_TRAVEL_Z = 0.68`（关节空间大动作前先升到这个高度），
  抓取深度用 `grasp_bite`（指尖下到顶面以下约 45% 边长，同时离桌面至少 12 mm）。

### 3.4 `mjlite.py` 现状

已写好、已跑通：

- `build(blocks, board_xy, table_z)`：加载官方模型；把 16 个 motor 改成位置伺服（肩肘 kp=400，手腕 kp=120，夹爪 kp=400，
  力矩上限沿用原模型）；所有机器人连杆 `gravcomp=1`（重力补偿）；加桌子（木纹）、8×8 底板（中心默认 (0, −0.36)，厚 6 mm）、
  积木（自由刚体，35 g，摩擦 0.9）、两盏灯、头部相机 `head_cam`。手指碰撞网格的摩擦改成 1.5。
- `Robot(m)`：`arm[side]` 里有各关节的 qpos/dof 地址、限位、执行器编号、指尖 site 编号。side：`1` = 左臂，`-1` = 右臂。
- `Robot.ik(side, pos, approach, open_axis, q0)`：阻尼最小二乘，约束指尖位置 + 接近方向 + 开口轴（开口轴正反都算对）。

**未验证 / 已知问题**：

1. 第一次测可达性时，"竖直朝下 + 位置"的逆解在 y = −0.25 ~ −0.50 全部失败，卡在手腕关节极限上；只约束位置时能收敛。
   之后加了 `make_orientation`、`SEEDS`、`solve()`（按官方顺序搜倾角和种子），**这版还没测过**，第 4 步先测它。
2. `head_cam` 的朝向（site 四元数乘以绕 x 转 180°）没有用渲染图验证过，可能反了。它只用于画中画，不影响验收。
3. `calibrate_axes()` 现在直接设 A = site z、O = site x，调用 `ik` 前必须先调一次。

## 4. 第 1 步：可达性地图（上限 20 分钟）

目的：找出顶抓能到的区域，再决定取料区和底板放哪。

1. 写 `reach.py`：对左右臂，在 x ∈ [−0.25, 0.25]、y ∈ [−0.25, −0.65]（步长 4 cm）、z = 桌面 + 20 mm（积木中心高度）上调 `mjlite.solve()`，
   开口轴分别试世界 x 和世界 y。可达的判据：位置误差 < 3 mm，方向误差 < 3°，且没有关节贴着限位（离限位 > 0.02 rad）。
2. 还要查**预抓位**（同一点上方 10 cm）和**抬起位**（上方 15 cm）也可达。
3. 打印一张字符表（每格写可达的最小 tilt，或 `x`）。
4. 判断：
   - 找出**两条臂都能到**的区域放底板（桥搭在中间，可以一臂放一块桥墩）；
   - 左臂负责 +x 一侧的取料点，右臂负责 −x 一侧。

**如果全部不可达**，按顺序排查：

- 逆解本身：用正运动学造一个"肯定可达"的目标（取种子关节角 → 正解得到指尖位姿 → 再拿这个位姿去逆解），应当误差≈0。不行就是逆解写错了。
- 坐标轴：打印种子姿态下 site 的 x、z 轴世界方向，确认 z 轴大致朝下、x 轴大致水平。如果不是，说明官方 Kin 的工具系和这个 site 不同，
  到 `pipeline.py` 里查 `class Kin` 用的是哪个坐标系（URDF 的 `*_gripper_tip_middle_link`），对齐后再测。
- 放宽：tilt 加到 50°（官方侧抓用 40–70°）；或把桌面抬高（`table_z` 参数，比如 0.50）让目标离肩更近。
  **改了就在 README 里写明**，因为和真机不一致。

## 5. 第 2 步：运动和夹爪（上限 30 分钟）

### 5.1 运动原语

- `ctrl` 设关节目标即可（位置伺服）。仿真步长 0.002 s。
- `move_joints(side, q_target, T)`：在 T 秒内把目标从当前值按 smoothstep 插值过去，每步写 `d.ctrl[act]`，再 `mj_step`。
  T 按最大关节位移定（约 1 rad/s），结尾多跑 0.3 s 让它稳住。
- `move_cart(side, waypoints, ...)`：对每个笛卡尔路点（位置 + 同一姿态）用上一个解当种子求逆解，相邻两解的任一关节变化 > 0.5 rad 视为换了解的分支，
  在两点之间插更密的路点重解；仍不行就报错，不要硬走。
- 每次移动后检查实际指尖位置和目标的误差，> 5 mm 时打印警告（重力补偿下一般 < 2 mm；如果偏差大，先调大 kp 或加积分项）。

### 5.2 夹爪

1. 量开度：不夹东西，把夹爪 ctrl 从 0 扫到 0.047，用 `mujoco.mj_geomDistance`（或对两个手指碰撞几何体算最近距离）
   得到"指面间隙 ↔ q"的对照，记进 README。
2. 抓之前开到"间隙 ≈ 边长 + 30 mm"（或全开）。
3. 合爪：ctrl 直接给 0（目标完全闭合），靠 4 N 的力矩上限夹紧；等 0.5 s。
4. 判断夹住没有：手指的关节值稳定在"间隙 ≈ 40 mm"对应的位置，且抬起 5 cm 后积木 z 跟着升高。没夹住就报失败，不要继续搬。
5. 松爪：ctrl 慢慢回到"间隙 ≈ 边长 + 20 mm"（0.3 s 内），不要一下子全开，避免把积木弹歪。

### 5.3 物理参数（先用默认值，抓不稳再调）

- 已设：积木 35 g、摩擦 0.9、`condim=4`、`solref=[0.004, 1]`；手指摩擦 1.5；`noslip_iterations=3`。
- 积木在手里打滑：手指摩擦加到 2.0、`condim` 改 6、`impratio` 已是 10。
- 抓的时候积木被推着走：下探最后 3 cm 放慢；检查开口轴是不是平行于积木侧面（开口轴要沿世界 x 或 y，积木 yaw = 0）。
- 积木穿透或乱跳：时间步改 0.001。

## 6. 第 3 步：单块抓放（上限 25 分钟）

脚本 `bridge.py --only-one`：取料区一块，左臂抓起，放到底板中心，松爪抬起。流程照官方 `place_on_block`：

1. 预抓位：积木正上方 10 cm（tilt、sign 用第 4 步选好的）。
2. 竖直下探到抓取深度（顶面以下约 18 mm，同时指尖离桌面 ≥ 12 mm）。
3. 合爪、确认夹住。
4. 竖直抬到 `SAFE_TRAVEL_Z`（0.68）或至少高出所有积木 8 cm。
5. 同高平移到目标正上方。
6. 竖直下落：目标是"积木底面 = 下方顶面 + 2 mm"，指尖高度 = 下方顶面 + 2 mm + 抓取时指尖在积木底面以上的高度
   （抓的时候记下来：指尖 z − 积木底面 z）。
7. 松爪（按 5.2 第 5 条），竖直抬起 10 cm，回观察位。
8. 静置 1 s，打印积木的位置误差和倾斜角。

做到位置误差 < 5 mm、倾斜 < 3° 再往下。

## 7. 第 4 步：搭桥（上限 25 分钟）

建议布局（第 4 步可达性允许的话；不允许就按可达区域平移整体）：

| 块 | 颜色 | 取料位置（桌面上） | 目标中心 | 哪条臂 |
|---|---|---|---|---|
| 桥墩 A | 白 | 底板左侧外 2 格 | 底板中心 x − 24 mm | 右臂（−x 侧）|
| 桥墩 B | 绿 | 底板右侧外 2 格 | 底板中心 x + 24 mm | 左臂（+x 侧）|
| 桥面 | 黄 | 底板右侧外 2 格、再往前 2 格 | 底板中心，高一层 | 左臂 |

- 两块桥墩中心距 48 mm，中间缝 8 mm；桥面压在每块桥墩上各 16 mm。
- 顺序：A → B → 桥面。桥面下落时"下方顶面" = 桥墩顶面（底板顶面 + 40 mm）。
- 搬桥面时转运高度要高出桥墩 8 cm 以上；下落最后 3 cm 放慢（约 2 cm/s），避免撞歪桥墩。
- 一条臂干活时，另一条臂停在观察位或"让开位"，别挡住。
- 搭完静置 2 s，跑第 0 节的检查，结果写进 `result.json`。

如果桥面放上去把桥墩推开：先查下落终点是不是太低（应该在接触前 2 mm 就停下松爪），再查桥面块在手里是不是歪了（抓之后打印它的倾斜）。

## 8. 第 5 步：出视频（上限 20 分钟）

- 用 `mujoco.Renderer(m, height, width)`；模型里已经把离屏缓冲设成 1920×1080。
- 主画面：自由相机 `mujoco.MjvCamera()`，lookat 设在底板中心上方 10 cm，distance 约 1.2，elevation −25°，azimuth 让镜头从机器人斜前方看
  （机器人面朝 −y，镜头放在 y 负方向、略偏一侧）；整段可以让 azimuth 缓慢变化 20–30°。
- 每 1/30 s 仿真时间渲染一帧（步长 0.002 s 就是每 17 步一帧）。
- 字幕用 Pillow 叠在画面上：当前步骤（"右臂抓取桥墩 A"、"下落放置"……）和进度 1/3、2/3、3/3；结尾叠检查结果（✓ 不要用 msyh 字体里没有的符号，写"通过/不通过"）。
- 可选画中画：右上角放 `head_cam` 渲染的小图（先确认朝向对：画面里应该看到桌面和积木）。
- 编码：把 RGB 帧写进 ffmpeg 的 stdin：

```python
import imageio_ffmpeg, subprocess
cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
       "-s", f"{W}x{H}", "-r", "30", "-i", "-", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
       "-movflags", "+faststart", "bridge.mp4"]
proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
proc.stdin.write(frame.tobytes())   # 每帧
proc.stdin.close(); proc.wait()
```

- 出完用 ffmpeg 抽 3 帧（开头、中间、结尾）存成 PNG 看一眼，确认画面不是黑的、机器人在画面里。

## 9. 交付和汇报

放在 `D:\hackathon\sim_videos\mujoco_bridge\`：

- `bridge.py`（一条命令从头跑到出视频：`python bridge.py`），`reach.py`，`mjlite.py`（改过就保留新版）
- `bridge.mp4`、`result.json`（检查结果和每块的最终位置、误差）、3 张抽帧 PNG
- `README.md`：结果、运行命令、所有改过的参数，以及下面这段**必须写清楚**：
  - 物理仿真的部分：积木、桌面、手指之间的接触和摩擦，机械臂按位置伺服 + 重力补偿运动，桥是否搭稳由物理决定；
  - 脚本写死的部分：积木在哪里由脚本直接给（没有用相机识别），抓放流程是参照官方 `place_on_block` 重写的，不是运行官方代码；
  - 和真机的差别：控制器、手指摩擦、积木质量都是估计值；如果改了桌面高度或放宽了倾角，写明。

最后更新共享记录 `D:\hackathon\CLAUDE.md` 的「当前进度」：加一条 `- [x] 日期 系统：…`，写清做到哪、结果、文件位置、没验证的地方。

## 10. 常见坑

- **不要改官方文件**，包括 `lite.xml`；用 `MjSpec` 改内存里的副本。
- `MjData` 新建时 qpos = 模型默认值（积木在初始位置）。不要把整个 `qpos` 清零：自由关节的四元数会变成 0，积木会乱飞。只改臂关节的那几个地址。
- 被动手指靠 equality 跟随，**只给主动夹爪关节下 ctrl**。
- 重力补偿只补机器人，不补手里的积木；手腕 kp 太小时，拿着积木会下垂几毫米，下落终点要按实测补偿。
- 逆解每次都要用上一个解当种子；换种子时检查关节跳变，避免手臂在空中大幅翻转扫到积木。
- Windows 上 `mujoco.Renderer` 第一次创建可能要 1–2 s；帧数多时渲染比仿真慢，1080p 每帧约 20–50 ms，正常。
- 某一步卡住超过它的时间上限，就停下，把现象、已试过的办法和建议写进 README，交回给用户决定，不要无限调参。
