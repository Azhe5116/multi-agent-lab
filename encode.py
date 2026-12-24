"""对本地 SDR 视频的前 10 秒进行无音频 x264 编码对比。"""
import argparse
import json
import math
import subprocess
import tempfile
import time
from pathlib import Path

SECONDS = 10


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True)
    if result.returncode:
        raise SystemExit(result.stderr.decode('utf-8', 'replace'))
    return result.stdout


def ffmpeg(*args, cwd=None):
    return run('ffmpeg', '-nostdin', '-v', 'error', '-xerror', *args, cwd=cwd)


def input_options(parser, args, source):
    if source.suffix.lower() != '.yuv':
        if any(x is not None for x in (args.width, args.height, args.fps, args.pix_fmt, args.frames)):
            parser.error('尺寸、帧率、像素格式和帧数参数仅用于 .yuv 输入。')
        return ['-t', str(SECONDS), '-i', source], None

    w, h, fps = args.width, args.height, args.fps
    if not w or not h or min(w, h) <= 0 or w % 2 or h % 2:
        parser.error('I420 要求 --width 和 --height 均为正偶数。')
    if not fps or not math.isfinite(fps) or fps <= 0:
        parser.error('请通过 --fps 指定正的源帧率。')
    total, remainder = divmod(source.stat().st_size, w * h * 3 // 2)
    if not total or remainder:
        parser.error('文件为空或不是完整 I420 帧的整数倍，请检查尺寸、位深和文件完整性。')
    frames = min(total, math.ceil(SECONDS * fps)) if args.frames is None else args.frames
    if not 2 <= frames <= total:
        parser.error(f'文件共 {total} 帧，--frames 需在 2 至 {total} 之间。')
    print(f'I420 {w}x{h} @ {fps:g} fps，共 {total} 帧，测试前 {frames} 帧')
    options = ['-f', 'rawvideo', '-pixel_format', 'yuv420p', '-video_size', f'{w}x{h}',
               '-framerate', str(fps), '-t', f'{frames / fps:.9f}', '-i', source]
    return options, dict(width=w, height=h, fps=fps, pix_fmt='yuv420p', total_frames=total, frames=frames)


def motion(source, raw):
    # 短片至少采两帧，常规片段按 4 Hz 采样。
    rate = max(4, 2 * raw['fps'] / raw['frames']) if raw else 4
    pixels = ffmpeg(*source, '-map', '0:v:0',
                    '-vf', f'fps={rate},scale=64:36,format=gray', '-f', 'rawvideo', '-')
    size = 64 * 36
    if len(pixels) < 2 * size:
        raise SystemExit('采样帧不足，请使用至少 1 秒的视频。')
    return sum(abs(a - b) for a, b in zip(pixels, pixels[size:])) / (len(pixels) - size)


def content_analysis(source):
    start = time.perf_counter()
    metadata = ffmpeg(*source, '-map', '0:v:0', '-an',
                      '-vf', 'siti,metadata=mode=print:file=-',
                      '-fps_mode', 'passthrough', '-f', 'null', '-').decode('utf-8')
    frames = []
    for line in metadata.splitlines():
        if line.startswith('frame:'):
            frames.append({})
        elif line.startswith(('lavfi.siti.si=', 'lavfi.siti.ti=')):
            key, value = line.split('=', 1)
            if not frames or key in frames[-1]:
                raise SystemExit('SI/TI metadata 帧结构异常。')
            frames[-1][key] = float(value)
    keys = {'lavfi.siti.si', 'lavfi.siti.ti'}
    if not frames or any(set(frame) != keys or
                         any(not math.isfinite(v) or v < 0 for v in frame.values())
                         for frame in frames):
        raise SystemExit('SI/TI metadata 缺失或数值无效，请检查 FFmpeg siti 支持。')
    si = [frame['lavfi.siti.si'] for frame in frames]
    # FFmpeg 首帧 TI 为占位值；仅统计有前帧的相邻帧对。
    ti = [frame['lavfi.siti.ti'] for frame in frames[1:]]
    return dict(method='FFmpeg siti', frames=len(frames),
                si=dict(mean=sum(si) / len(si), max=max(si), samples=len(si)),
                ti=dict(mean=sum(ti) / len(ti) if ti else None,
                        max=max(ti) if ti else None, samples=len(ti)),
                first_frame_ti=frames[0]['lavfi.siti.ti'],
                scope='Same input segment as encoding; first video stream; native resolution and frame timing; no scaling or frame sampling',
                statistics='SI: all frames; TI: consecutive frame pairs, first frame excluded; arithmetic mean and maximum of per-frame metadata',
                precision='FFmpeg metadata decimal output (observed: 2 decimal places)',
                conformance='FFmpeg siti implementation; full standards conformance not verified',
                analysis_s=round(time.perf_counter() - start, 4))


def evaluate(source, folder, preset, budget, min_fps):
    video = folder / f'{preset}.mp4'
    # 短片单遍编码可能超调，预留 5% 余量，最终仍以实测值判定。
    target = f'{max(1, budget * 95 // 100)}k'
    start = time.perf_counter()
    ffmpeg(*source, '-map', '0:v:0', '-an',
           '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', preset,
           '-tune', 'zerolatency', '-b:v', target, '-maxrate', target,
           '-bufsize', target, '-fps_mode', 'passthrough', video)
    elapsed = time.perf_counter() - start
    stream = json.loads(run('ffprobe', '-v', 'error', '-select_streams', 'v:0',
                            '-show_entries', 'stream=nb_frames,bit_rate,duration',
                            '-of', 'json', video))['streams'][0]
    count = int(stream['nb_frames'])
    fps = count / elapsed
    kbps = int(stream['bit_rate']) / 1000

    # libvmaf 的第一个输入是失真视频，第二个是参考视频。
    stats = f'{preset}.json'
    graph = ('[0:v:0]settb=AVTB,setpts=PTS-STARTPTS[dist];'
             '[1:v:0]format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[ref];'
             f'[dist][ref]libvmaf=log_fmt=json:log_path={stats}:'
             'feature=name=psnr|name=float_ssim:shortest=1')
    ffmpeg('-i', video, *source, '-filter_complex', graph,
           '-an', '-f', 'null', '-', cwd=folder)
    data = json.loads((folder / stats).read_text(encoding='utf-8'))
    if len(data['frames']) != count:
        raise SystemExit('评测帧数与编码帧数不一致，停止推荐。')
    scores = data['pooled_metrics']
    return dict(preset=preset, file=video.name, frames=count, seconds=float(stream['duration']),
                kbps=kbps, encode_s=round(elapsed, 4), fps=round(fps, 3),
                vmaf=scores['vmaf']['mean'], psnr_y_db=scores['psnr_y']['mean'],
                ssim_y=scores['float_ssim']['mean'], eligible=kbps <= budget and fps >= min_fps)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--width', type=int, help='YUV 宽度')
    parser.add_argument('--height', type=int, help='YUV 高度')
    parser.add_argument('--fps', type=float, help='YUV 源帧率')
    parser.add_argument('--pix-fmt', choices=['yuv420p'], help='仅支持无填充 8 位 I420（默认）')
    parser.add_argument('--frames', type=int, help='YUV 测试帧数，指定后替代默认的 10 秒限制')
    parser.add_argument('--kbps', type=int, required=True, help='视频平均码率上限，编码目标预留 5%% 余量')
    parser.add_argument('--min-fps', type=float, default=0, help='最低编码吞吐量，默认不限制')
    parser.add_argument('--presets', nargs='+', choices=['ultrafast', 'superfast', 'veryfast', 'faster',
                                                         'fast', 'medium', 'slow', 'slower', 'veryslow', 'placebo'],
                        help='按给定顺序评测一个或多个 x264 预设（可重复项自动去重）；省略时按 MAD 选择两个候选')
    args = parser.parse_args()
    if not args.input.is_file() or args.kbps <= 0 or not math.isfinite(args.min_fps) or args.min_fps < 0:
        parser.error('请检查输入文件、正整数码率和非负 FPS。')
    source = args.input.resolve()
    options, raw = input_options(parser, args, source)
    change = motion(options, raw)
    content = content_analysis(options)
    # 初始经验规则：帧差大时试更快的预设；始终保留 veryfast 作基线。
    presets = list(dict.fromkeys(args.presets)) if args.presets else [
        'veryfast', 'superfast' if change >= 10 else 'fast']
    root = Path(__file__).resolve().parent / 'runs'
    root.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='x264-', dir=root))
    print(f'输入：{source.name}  |  x264 · zerolatency  |  运动 MAD：{change:.3f}')
    for metric in ('si', 'ti'):
        values = content[metric]
        summary = f"mean {values['mean']:.2f} / max {values['max']:.2f}" if values['samples'] else 'N/A'
        print(f"{metric.upper()}：{summary}  |  样本 {values['samples']}")
    print(f"SI/TI：原分辨率、原帧时序；TI 排除首帧；独立分析 {content['analysis_s']:.4f} s")
    print(f'码率上限：{args.kbps} kbps  |  最低吞吐量：{args.min_fps:g} fps')
    results = []
    for preset in presets:
        print(f'正在编码与评测：{preset} ...', flush=True)
        row = evaluate(options, folder, preset, args.kbps, args.min_fps)
        if row['frames'] != content['frames']:
            raise SystemExit('SI/TI 分析帧数与编码帧数不一致，停止推荐。')
        if raw and row['frames'] != raw['frames']:
            raise SystemExit('输出帧数与指定 YUV 帧数不一致，停止推荐。')
        results.append(row)

    best = max((r for r in results if r['eligible']), key=lambda r: r['vmaf'], default=None)
    duration = raw['frames'] / raw['fps'] if raw else SECONDS
    report = dict(input=source.name, max_seconds=duration, raw_input=raw, encoder='libx264', tune='zerolatency',
                  budget_kbps=args.kbps, target_kbps=max(1, args.kbps * 95 // 100),
                  min_fps=args.min_fps, motion_mad=round(change, 3), content_analysis=content,
                  results=results, recommended=best['preset'] if best else None)
    (folder / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"\n评测结果  |  {results[0]['frames']} 帧  |  {results[0]['seconds']:.3f} 秒")
    print(f"{'Preset':<11}{'kbps':>10}{'VMAF':>9}{'PSNR-Y(dB)':>13}{'SSIM-Y':>10}{'FPS':>10}  状态")
    print('-' * 71)
    for r in results:
        print(f"{r['preset']:<11}{r['kbps']:>10.2f}{r['vmaf']:>9.2f}{r['psnr_y_db']:>13.3f}"
              f"{r['ssim_y']:>10.6f}{r['fps']:>10.2f}  {'达标' if r['eligible'] else '未达标'}")
    print('\n处理效率（偏差相对码率上限，帧均耗时不代表单帧延迟）')
    for r in results:
        print(f"{r['preset']:<11}偏差 {r['kbps'] / args.kbps - 1:>+8.2%}  "
              f"耗时 {r['encode_s']:.4f} s  帧均 {1000 / r['fps']:.3f} ms  "
              f"实时倍速 {r['seconds'] * r['fps'] / r['frames']:.2f}x")
    print(f"\n推荐：{best['preset']}（达标方案中 VMAF 最高）" if best else '\n推荐：无达标方案')
    print('报告：', folder / 'report.json')


if __name__ == '__main__':
    main()
