import argparse
import unittest
from contextlib import redirect_stderr
from io import StringIO

from encode import add_recommendation_options
from recommend import recommend


def candidate(preset, vmaf, fps, eligible=True):
    return dict(preset=preset, vmaf=vmaf, fps=fps, eligible=eligible)


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.rows = [candidate('slow', 95, 100), candidate('fast', 94.5, 101),
                     candidate('ultrafast', 94.499999, 300), candidate('medium', 99, 400, False)]

    def test_default_includes_boundary_without_speed_gate(self):
        result = recommend(self.rows)
        self.assertEqual(result['strategy'], 'balanced')
        self.assertEqual(result['vmaf_tolerance'], 0.5)
        self.assertEqual(result['recommended'], 'fast')
        picks = result['recommendations']
        self.assertEqual(picks['quality']['preset'], 'slow')
        self.assertEqual(picks['balanced']['vmaf_loss'], 0.5)
        self.assertEqual(picks['balanced']['speedup'], 1.01)
        self.assertEqual(picks['speed']['preset'], 'ultrafast')

    def test_strategy_only_changes_primary(self):
        picks = recommend(self.rows)['recommendations']
        for strategy in ('quality', 'balanced', 'speed'):
            result = recommend(self.rows, strategy=strategy)
            self.assertEqual(result['recommended'], picks[strategy]['preset'])
            self.assertEqual(result['recommendations'], picks)

    def test_custom_tolerance_and_decimal_boundary(self):
        self.assertEqual(recommend(self.rows, vmaf_tolerance=0)['recommended'], 'slow')
        self.assertEqual(recommend(self.rows, vmaf_tolerance=1)['recommended'], 'ultrafast')
        rows = [candidate('slow', 95.2, 10), candidate('fast', 94.9, 20)]
        result = recommend(rows, vmaf_tolerance=0.3)
        self.assertEqual(result['recommended'], 'fast')
        self.assertEqual(result['recommendations']['balanced']['vmaf_loss'], 0.3)
        self.assertEqual(recommend(rows, vmaf_tolerance=0.299999)['recommended'], 'slow')

    def test_ties_prefer_other_objective_then_input_order(self):
        rows = [candidate('slow', 95, 90), candidate('medium', 95, 100),
                candidate('fast', 95, 100), candidate('faster', 94.8, 100)]
        for pick in recommend(rows)['recommendations'].values():
            self.assertEqual(pick['preset'], 'medium')

    def test_no_eligible_candidate(self):
        for rows in ([], [candidate('fast', 99, 30, False)]):
            result = recommend(rows)
            self.assertIsNone(result['recommended'])
            self.assertEqual(result['recommendations'], dict(quality=None, balanced=None, speed=None))

    def test_only_one_eligible_candidate(self):
        rows = [candidate('slow', 99, 30, False), candidate('fast', 93, 60)]
        for pick in recommend(rows)['recommendations'].values():
            self.assertEqual((pick['preset'], pick['vmaf_loss'], pick['speedup']), ('fast', 0, 1))

    def test_invalid_options(self):
        with self.assertRaises(ValueError):
            recommend([], strategy='unknown')
        for value in (-1, float('inf'), float('nan')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                recommend([], vmaf_tolerance=value)


class RecommendationOptionsTests(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        add_recommendation_options(self.parser)

    def test_defaults_and_overrides(self):
        args = self.parser.parse_args([])
        self.assertEqual((args.strategy, args.vmaf_tolerance), ('balanced', 0.5))
        args = self.parser.parse_args(['--strategy', 'speed', '--vmaf-tolerance', '0'])
        self.assertEqual((args.strategy, args.vmaf_tolerance), ('speed', 0))

    def test_invalid_cli_options(self):
        for option, value in [('--strategy', 'other'), ('--vmaf-tolerance', '-1'),
                              ('--vmaf-tolerance', 'nan'), ('--vmaf-tolerance', 'inf')]:
            with self.subTest(value=value), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                self.parser.parse_args([option, value])
            self.assertEqual(error.exception.code, 2)
