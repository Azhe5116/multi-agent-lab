"""批量评测本地视频清单中的码率与 x264 预设组合。"""
import argparse
import csv
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import encode
from recommend import recommend

PRESETS = ['ultrafast', 'superfast', 'veryfast', 'faster', 'fast', 'medium',
           'slow', 'slower', 'veryslow', 'placebo']
FIELDS = ['sequence', 'input', 'width', 'height', 'fps', 'frames']


def safe_name(value):
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', value).strip('._-')
    if not name or name in {'.', '..'}:
        raise ValueError(f'无效序列名：{value!r}')
    return name


def read_manifest(parser, path):
    if not path.is_file():
        parser.error(f'清单不存在：{path}')
    try:
        with path.open(newline='', encoding='utf-8-sig') as file:
            reader = csv.DictReader(file)
            if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
                parser.error('清单必须包含 sequence,input,width,height,fps,frames 列（frames 可留空）。')
            rows = list(reader)
    except (OSError, csv.Error) as error:
        parser.error(f'无法读取清单：{error}')
    if not rows:
        parser.error('清单没有序列记录。')

    entries, seen = [], set()
    for number, row in enumerate(rows, 2):
        try:
            sequence = row['sequence'].strip()
            key = safe_name(sequence)
            if key in seen:
                raise ValueError(f'重复序列名：{sequence}')
            seen.add(key)
            source = (path.parent / row['input'].strip()).resolve()
            if not source.is_file():
                raise ValueError(f'输入文件不存在：{source}')
            is_y4m = source.suffix.lower() == '.y4m'
            width = int(row['width']) if row['width'].strip() else None
            height = int(row['height']) if row['height'].strip() else None
            fps = float(row['fps']) if row['fps'].strip() else None
            frames_text = row.get('frames') or ''
            frames = int(frames_text.strip()) if frames_text.strip() else None
            if is_y4m:
                if any(value is not None for value in (width, height, fps)):
                    raise ValueError('Y4M 的 width/height/fps 应留空，由 FFmpeg 读取。')
            else:
                if source.suffix.lower() != '.yuv':
                    raise ValueError('批量清单仅支持本地 .y4m 或 .yuv 输入。')
                if width is None or height is None or fps is None:
                    raise ValueError('.yuv 必须填写 width、height 和 fps。')
                if width <= 0 or height <= 0 or width % 2 or height % 2:
                    raise ValueError('width/height 必须为正偶数。')
                if not math.isfinite(fps) or fps <= 0:
                    raise ValueError('fps 必须为有限正数。')
            if frames is not None and frames < 2:
                raise ValueError('frames 必须至少为 2。')
            args = SimpleNamespace(width=width, height=height, fps=fps,
                                   pix_fmt=None if is_y4m else 'yuv420p', frames=frames)
            options, raw = encode.input_options(parser, args, source)
            entries.append(dict(sequence=sequence, key=key, source=source, options=options, raw=raw))
        except (ValueError, TypeError, KeyError) as error:
            parser.error(f'清单第 {number} 行无效：{error}')
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--kbps', type=int, nargs='+', required=True)
    parser.add_argument('--presets', nargs='+', choices=PRESETS, required=True)
    parser.add_argument('--min-fps', type=float, default=0)
    parser.add_argument('--output-dir', type=Path, required=True)
    encode.add_recommendation_options(parser)
    args = parser.parse_args()
    if any(value <= 0 for value in args.kbps) or len(set(args.kbps)) != len(args.kbps):
        parser.error('--kbps 必须为不重复的正整数列表。')
    if len(set(args.presets)) != len(args.presets):
        parser.error('--presets 不能重复。')
    if not math.isfinite(args.min_fps) or args.min_fps < 0:
        parser.error('--min-fps 必须为有限非负数。')
    manifest = args.manifest.resolve()
    output = args.output_dir.resolve()
    entries = read_manifest(parser, manifest)
    keys = [entry['key'] for entry in entries]
    if len(set(keys)) != len(keys):
        parser.error('序列名安全化后发生冲突。')
    if output.exists():
        parser.error(f'输出目录已存在，拒绝覆盖：{output}')
    for entry in entries:
        for budget in args.kbps:
            for preset in args.presets:
                if (output / entry['key'] / f'{budget}kbps' / preset).exists():
                    parser.error('输出路径冲突。')

    output.mkdir(parents=True)
    rows = []
    for entry in entries:
        change = encode.motion(entry['options'], entry['raw'])
        content = encode.content_analysis(entry['options'])
        for budget in args.kbps:
            group = []
            for preset in args.presets:
                folder = output / entry['key'] / f'{budget}kbps' / preset
                folder.mkdir(parents=True)
                result = encode.evaluate(entry['options'], folder, preset, budget, args.min_fps)
                if result['frames'] != content['frames']:
                    raise SystemExit(f"{entry['sequence']}：SI/TI 分析帧数与编码帧数不一致。")
                if entry['raw'] and result['frames'] != entry['raw']['frames']:
                    raise SystemExit(f"{entry['sequence']}：输出帧数与指定 YUV 帧数不一致。")
                group.append((preset, folder, result))
            decision = recommend([result for _, _, result in group], args.strategy, args.vmaf_tolerance)
            print(f"\n{entry['sequence']} | {budget} kbps")
            encode.print_recommendations(decision)
            summary = {key: decision[key] for key in ('strategy', 'vmaf_tolerance', 'recommended')}
            for name, pick in decision['recommendations'].items():
                for key in ('preset', 'vmaf_loss', 'speedup'):
                    summary[f'{name}_{key}'] = pick[key] if pick else None
            for preset, folder, result in group:
                report = dict(input=entry['source'].name, max_seconds=entry['raw']['frames'] / entry['raw']['fps'], format=entry['raw'].get('format', 'yuv'),
                              raw_input=entry['raw'], encoder='libx264', tune='zerolatency',
                              budget_kbps=budget, target_kbps=max(1, budget * 95 // 100), min_fps=args.min_fps,
                              motion_mad=round(change, 3), content_analysis=content, results=[result],
                              **decision,
                              batch=dict(sequence=entry['sequence'], preset=preset,
                                         combination_recommendation_scope='same sequence and budget across presets',
                                         content_analysis_reused=True))
                report_path = folder / 'report.json'
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                rows.append(dict(sequence=entry['sequence'], budget_kbps=budget, preset=preset,
                                 **{key: result[key] for key in ('frames', 'seconds', 'kbps', 'encode_s', 'fps',
                                                                 'vmaf', 'psnr_y_db', 'ssim_y', 'eligible')},
                                 motion_mad=round(change, 3), si_mean=content['si']['mean'],
                                 si_max=content['si']['max'], ti_mean=content['ti']['mean'],
                                 ti_max=content['ti']['max'], **summary,
                                 report=str(report_path.relative_to(output))))
    (output / 'summary.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'summary.csv').open('w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f'完成 {len(rows)} 个组合；汇总：{output / "summary.csv"}')


if __name__ == '__main__':
    main()
