# Video Coding Agent · 内容自适应视频编码实验

给定一段 SDR 视频、平均码率上限和最低处理速度，哪个 x264 预设能保留更多画面细节？[命令行工具](encode.py) 会试编码两个候选方案，在满足约束的方案中推荐平均 VMAF 最高的一个。

当前版本是**基于规则的离线编码评测工具**。无需模型、API 密钥或 GPU。Agent 编排和自动参数搜索尚未接入。

## 快速试跑

需要 Python 3.11+、[uv](https://docs.astral.sh/uv/) 和可在终端调用的 `ffmpeg`、`ffprobe`。FFmpeg 需包含 `libx264` 编码器、`siti`、`metadata` 和 `libvmaf` 滤镜，后者须支持 `psnr` 与 `float_ssim` 特征。项目仅使用 Python 标准库，`uv sync` 不会安装 FFmpeg。

在仓库根目录执行以下 PowerShell 命令，生成 3 秒测试片，无需下载视频：

```powershell
uv sync --locked
New-Item -ItemType Directory -Force runs | Out-Null
ffmpeg -n -f lavfi -i "testsrc2=size=640x360:rate=30:duration=3" -c:v ffv1 runs/demo.mkv
uv run python encode.py runs/demo.mkv --kbps 1500 --min-fps 30
```

终端会列出两组质量和速度指标。每次运行都会创建独立的 `runs/x264-*/` 目录，包含候选 MP4、各预设的逐帧质量 JSON 和汇总 `report.json`。若没有候选同时达标，报告中的 `recommended` 为 `null`。

## 使用自己的视频

**MP4 / MKV**：读取 FFmpeg 可解码的第一路视频，最多取前 10 秒，不处理音频。建议使用至少 1 秒的 SDR 片段。

```powershell
uv run python encode.py "D:\video\input.mp4" --kbps 3000 --min-fps 50
```

**原始 YUV**：仅支持无填充的 8 位 I420（Y、U、V 三平面，4:2:0）。请自备素材并替换路径。

```powershell
uv run python encode.py "D:\video\BasketballDrive_1920x1080_50.yuv" --width 1920 --height 1080 --fps 50 --pix-fmt yuv420p --frames 100 --kbps 3000 --min-fps 50
```

| 参数 | 含义 |
| --- | --- |
| `--kbps` | 必填，视频流平均码率上限，单位 kbps，正整数 |
| `--min-fps` | 最低处理吞吐量，默认 0，即不限制 |
| `--presets` | 可选，一个或多个 x264 标准预设，按给定顺序评测并去重；例如 `--presets slow medium slow` 实际依次评测 `slow`、`medium`。省略时保持 MAD 规则，选择两个候选 |
| `--width`、`--height` | 仅 YUV，必填，宽高均为正偶数 |
| `--fps` | 仅 YUV，必填，源视频帧率，必须大于 0 |
| `--pix-fmt` | 仅 YUV，默认且仅支持 `yuv420p` |
| `--frames` | 仅 YUV，取开头指定帧数，范围为 2 至总帧数；省略时最多取约 10 秒 |

YUV 单帧字节数为 `宽 × 高 × 3 / 2`。程序会检查文件大小是否为整帧倍数，但无法据此确认分辨率、色度排列或帧率是否正确。

## 如何选择预设

1. **估计画面变化**：通常以 4 Hz 采样 64×36 灰度图，计算相邻采样帧的平均绝对差（MAD）。切镜和亮度变化也会影响结果。
2. **生成候选**：固定测试 `veryfast`。若 MAD ≥ 10，再试 `superfast`；否则试 `fast`。这是经验规则，并非全预设搜索。
3. **实际编码**：使用 `libx264`、`zerolatency` 和 `yuv420p` 输出无音频 MP4。目标码率约为预算的 95%，为短片单遍编码预留余量。
4. **筛选与排序**：用 FFprobe 读取实际视频流平均码率，将解码重建帧与参考帧对齐，计算 VMAF、PSNR-Y 和 SSIM-Y。仅在码率不超预算且吞吐量达标的候选中按 VMAF 排序。

## SI / TI 内容分析

编码前使用 FFmpeg `siti` 分析同一测试片段的第一路视频，保持原分辨率、原帧时序，不缩放、不抽帧。SI 反映空间细节，TI 反映相邻帧变化；当前仅记录指标，**不改变 MAD 或预设决策规则**。

通过 `metadata=mode=print:file=-` 读取逐帧 `lavfi.siti.si` / `lavfi.siti.ti`，而非解析终端摘要。本机 FFmpeg 实测首帧 TI 为 0（没有前帧）；报告排除首帧 TI，SI 对全部 N 帧、TI 对 N−1 个相邻帧对分别计算算术平均值 `mean` 和最大值 `max`。只有一帧时 TI 的 mean/max 为 `null`。统计基于 FFmpeg 输出的小数精度（本机为两位小数），不宣称完整标准一致性，也不将 mean 与 max 混称为同一个序列指标。

终端简洁打印 SI/TI、样本数和独立耗时。`report.json` 的 `content_analysis` 包含 `si` / `ti` 的 mean/max/samples、分析帧数 `frames`、原始首帧 TI `first_frame_ti`、分析范围、统计口径、精度与实现限制，以及独立 `analysis_s`（含进程启动、读取/解码、滤镜计算和解析，不含 MAD）。分析帧数须与编码帧数一致；此耗时不计入编码吞吐量。

## 实测示例

BasketballDrive，1920×1080、50 fps、前 100 帧，使用上面的 YUV 命令。码率预算 3000 kbps，最低吞吐量 50 fps，测得 MAD 为 21.308。

| 预设 | 实际 kbps | VMAF | PSNR-Y (dB) | SSIM-Y | 处理 FPS | 耗时 (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| veryfast | 2906.792 | 46.61 | 30.087 | 0.892277 | 330.21 | 0.3028 |
| superfast | 2927.112 | 50.40 | 30.511 | 0.907932 | 438.85 | 0.2279 |

两组均达标，推荐 **superfast**。它在这段素材上多用了约 20 kbps，VMAF 高约 3.8 分。这是相同预算下的单次对比，不是严格等码率实验，也不能推断其他视频的最优预设。

处理耗时包括 FFmpeg 进程启动、读取、必要的解码、编码和封装，不含内容分析和质量评测。吞吐量受硬件和系统负载影响；即使启用 `zerolatency`，帧均处理耗时也不代表端到端延迟。

## 后续计划

- 基于已记录的 SI、TI 特征开展多序列、多码率实验，对比固定预设与内容自适应规则。
- 独立测量首帧和逐帧延迟，再使用 Optuna 搜索质量、码率和速度之间的折中方案。
- 通过 LangGraph 编排分析、编码、评测和迭代决策，保留当前规则作为对照基线。
