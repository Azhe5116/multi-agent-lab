"""从同一视频、同一码率预算的实测候选中选择编码预设。"""
import math
from decimal import Decimal
from operator import itemgetter

STRATEGIES = ('quality', 'balanced', 'speed')
DEFAULT_STRATEGY = 'balanced'
DEFAULT_TOLERANCE = 0.5


def recommend(results, strategy=DEFAULT_STRATEGY, vmaf_tolerance=DEFAULT_TOLERANCE):
    if strategy not in STRATEGIES:
        raise ValueError(f'未知推荐策略：{strategy}')
    if not math.isfinite(vmaf_tolerance) or vmaf_tolerance < 0:
        raise ValueError('VMAF 容差必须为有限非负数。')

    valid = [row for row in results if row['eligible']]
    picks = dict.fromkeys(STRATEGIES)
    if valid:
        quality = max(valid, key=itemgetter('vmaf', 'fps'))
        # 按报告中的十进制值比较，避免二进制浮点误差排除恰好达标的候选。
        best_score = Decimal(str(quality['vmaf']))
        tolerance = Decimal(str(vmaf_tolerance))

        def loss(row):
            return best_score - Decimal(str(row['vmaf']))

        by_speed = itemgetter('fps', 'vmaf')
        balanced = max((row for row in valid if loss(row) <= tolerance), key=by_speed)
        speed = max(valid, key=by_speed)
        for name, row in (('quality', quality), ('balanced', balanced), ('speed', speed)):
            picks[name] = dict(preset=row['preset'], vmaf=row['vmaf'], fps=row['fps'],
                               vmaf_loss=float(loss(row)), speedup=row['fps'] / quality['fps'])

    return dict(strategy=strategy, vmaf_tolerance=vmaf_tolerance,
                recommended=picks[strategy]['preset'] if valid else None, recommendations=picks)
