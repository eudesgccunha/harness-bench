"""Tests for the pure statistics functions (`hbench.stats`)."""

import math
import unittest

from hbench.stats import (
    _splitmix64,
    MIN_NOISE_TASKS,
    bootstrap_ratio_ci,
    cross_disagreement,
    mcnemar_exact,
    mean_over_tasks,
    pareto_front,
    percentile,
    pass_at_k,
    pass_hat_k,
    reps_for_ci_width,
    rerun_disagreement,
    tie_leaders,
    wilson_interval,
    within_noise,
)


def rounded(interval: tuple[float, float]) -> tuple[float, float]:
    return round(interval[0], 4), round(interval[1], 4)


class WilsonTests(unittest.TestCase):
    def test_known_values(self) -> None:
        self.assertEqual(rounded(wilson_interval(8, 10)), (0.4902, 0.9433))
        self.assertEqual(rounded(wilson_interval(0, 10)), (0.0, 0.2775))

    def test_no_data_is_the_whole_range(self) -> None:
        self.assertEqual(wilson_interval(0, 0), (0.0, 1.0))

    def test_bounds_are_clamped_to_the_unit_interval(self) -> None:
        # Unclamped, the float arithmetic gives -2.8e-17 for (0, 10) and 1.0000000000000002 for (5, 5).
        self.assertGreaterEqual(wilson_interval(0, 10)[0], 0.0)
        self.assertLessEqual(wilson_interval(5, 5)[1], 1.0)


class PassAtKTests(unittest.TestCase):
    def test_pass_at_k(self) -> None:
        self.assertAlmostEqual(pass_at_k(5, 2, 1), 0.4)
        self.assertAlmostEqual(pass_at_k(5, 2, 2), 0.7)
        self.assertEqual(pass_at_k(5, 0, 3), 0.0)

    def test_pass_hat_k(self) -> None:
        self.assertAlmostEqual(pass_hat_k(5, 2, 2), 0.1)
        self.assertEqual(pass_hat_k(5, 5, 3), 1.0)

    def test_bad_arguments_raise(self) -> None:
        for fn in (pass_at_k, pass_hat_k):
            for n, c, k in ((5, 2, 0), (5, 2, 6), (5, 6, 1)):
                with self.subTest(fn=fn.__name__, n=n, c=c, k=k), self.assertRaises(ValueError):
                    fn(n, c, k)

    def test_mean_over_tasks_averages_the_estimator(self) -> None:
        self.assertAlmostEqual(mean_over_tasks([(5, 5), (5, 0)], 1, pass_at_k), 0.5)

    def test_mean_over_no_tasks_is_zero(self) -> None:
        self.assertEqual(mean_over_tasks([], 1, pass_at_k), 0.0)


class BootstrapTests(unittest.TestCase):
    COSTS = [1.0, 1.0, 1.0, 1.0]
    PASSED = [True, True, True, False]

    def test_same_seed_gives_the_same_interval(self) -> None:
        a = bootstrap_ratio_ci(self.COSTS, self.PASSED, "h|m")
        self.assertEqual(a, bootstrap_ratio_ci(self.COSTS, self.PASSED, "h|m"))

    def test_other_seed_gives_another_interval(self) -> None:
        costs = [0.5, 1.0, 2.0, 1.5, 0.7, 3.0]
        passed = [True, False, True, True, False, True]
        self.assertNotEqual(bootstrap_ratio_ci(costs, passed, "a"), bootstrap_ratio_ci(costs, passed, "b"))

    def test_known_interval_for_fixed_input(self) -> None:
        # Expected values come from a separate throwaway script (own SplitMix64 and percentile bootstrap, same
        # sha256 seeding): sorted resample ratios [49..51] are 1.9, 1.9111.., 1.925 and [1949..1951] are
        # 8.475, 8.6667.., 8.7, so moving either percentile index by one changes the result.
        costs = [0.3, 1.7, 2.2, 4.1, 5.9, 0.8, 3.3, 2.9, 1.1]
        passed = [True, False, True, True, False, True, True, True, False]
        self.assertEqual(bootstrap_ratio_ci(costs, passed, "b"), (1.911111111111111, 8.666666666666666))

    def test_splitmix64_matches_the_reference_vector(self) -> None:
        draws = _splitmix64(1234567)
        self.assertEqual(
            [next(draws) for _ in range(3)], [6457827717110365317, 3203168211198807973, 9817491932198370423]
        )

    def test_no_pass_gives_infinite_interval(self) -> None:
        self.assertEqual(bootstrap_ratio_ci([1.0, 2.0], [False, False], "s"), (math.inf, math.inf))

    def test_interval_contains_the_point_estimate(self) -> None:
        low, high = bootstrap_ratio_ci(self.COSTS, self.PASSED, "s")
        self.assertLessEqual(low, 4 / 3)
        self.assertGreaterEqual(high, 4 / 3)

    def test_mismatched_or_empty_input_raises(self) -> None:
        for costs, passed in (([], []), ([1.0], [True, False])):
            with self.subTest(costs=costs), self.assertRaises(ValueError):
                bootstrap_ratio_ci(costs, passed, "s")


class McNemarTests(unittest.TestCase):
    def test_known_values(self) -> None:
        self.assertEqual(mcnemar_exact(0, 6), 0.03125)
        self.assertEqual(mcnemar_exact(3, 3), 1.0)
        self.assertEqual(mcnemar_exact(0, 0), 1.0)


class PercentileTests(unittest.TestCase):
    def test_the_nearest_rank_is_always_one_of_the_values(self) -> None:
        values = [40.0, 10.0, 30.0, 20.0]
        self.assertEqual((percentile(values, 0.5), percentile(values, 0.95)), (20.0, 40.0))

    def test_p95_of_twenty_values_leaves_one_above(self) -> None:
        self.assertEqual(percentile([float(n) for n in range(1, 21)], 0.95), 19.0)

    def test_one_value_is_every_percentile(self) -> None:
        self.assertEqual((percentile([7.0], 0.0), percentile([7.0], 1.0)), (7.0, 7.0))

    def test_no_value_or_a_level_outside_zero_to_one_is_refused(self) -> None:
        for values, level in (([], 0.5), ([1.0], 1.5), ([1.0], -0.1)):
            with self.subTest(values=values, level=level), self.assertRaises(ValueError):
                percentile(values, level)


class ParetoTests(unittest.TestCase):
    def test_dominated_points_are_off_the_front(self) -> None:
        self.assertEqual(pareto_front([(1, 0.5), (2, 0.9), (3, 0.8), (1, 0.4)]), [True, True, False, False])

    def test_identical_points_both_stay(self) -> None:
        self.assertEqual(pareto_front([(1, 0.5), (1, 0.5)]), [True, True])


class TieTests(unittest.TestCase):
    def test_groups_by_overlap_with_the_leader(self) -> None:
        self.assertEqual(tie_leaders([(1, 2), (1.5, 3), (4, 5), None]), [1, 1, None, None])

    def test_a_low_bound_equal_to_the_leader_high_bound_is_a_tie(self) -> None:
        self.assertEqual(tie_leaders([(1, 2), (2, 3)]), [1, 1])

    def test_a_later_group_can_tie_too(self) -> None:
        self.assertEqual(tie_leaders([(1, 2), (5, 6), (5.5, 7)]), [None, 2, 2])

    def test_missing_interval_ends_the_group(self) -> None:
        self.assertEqual(tie_leaders([(1, 2), None, (1.5, 3)]), [None, None, None])


class RepsTests(unittest.TestCase):
    def test_smallest_run_count_reaching_the_width(self) -> None:
        # Wilson width at p = 0.5: 0.2002 with 92 runs, 0.1992 with 93.
        self.assertEqual(reps_for_ci_width(0.5, 0.2, 1), 93)
        self.assertEqual(reps_for_ci_width(0.5, 0.2003, 1), 92)

    def test_runs_are_converted_to_reps_per_task(self) -> None:
        self.assertEqual(reps_for_ci_width(0.5, 0.2, 10), 10)

    def test_no_data_assumes_one_half(self) -> None:
        self.assertEqual(reps_for_ci_width(None, 0.2, 1), reps_for_ci_width(0.5, 0.2, 1))

    def test_unreachable_width_gives_none(self) -> None:
        self.assertIsNone(reps_for_ci_width(0.5, 1e-9, 1, max_runs=50))


class NoiseTests(unittest.TestCase):
    def test_rerun_disagreement_counts_pairs(self) -> None:
        self.assertEqual(rerun_disagreement({f"t{i}": [True, False] for i in range(20)}), 1.0)
        self.assertEqual(rerun_disagreement({f"t{i}": [True, True] for i in range(20)}), 0.0)
        mixed = {f"t{i}": [True, False] for i in range(10)} | {f"u{i}": [True, True] for i in range(10)}
        self.assertEqual(rerun_disagreement(mixed), 0.5)

    def test_rerun_disagreement_three_reps(self) -> None:
        outcomes = {f"t{i}": [True, True, True] for i in range(19)} | {"odd": [True, True, False]}
        self.assertAlmostEqual(rerun_disagreement(outcomes) or 0.0, 2 / 60)

    def test_rerun_disagreement_unknown_below_minimum(self) -> None:
        self.assertIsNone(rerun_disagreement({f"t{i}": [True, False] for i in range(19)}))
        self.assertIsNone(rerun_disagreement({f"t{i}": [True] for i in range(20)}))

    def test_single_rep_tasks_do_not_count_toward_minimum(self) -> None:
        outcomes = {f"t{i}": [True, False] for i in range(19)} | {f"s{i}": [True] for i in range(5)}
        self.assertIsNone(rerun_disagreement(outcomes))

    def test_cross_disagreement(self) -> None:
        a = {(f"t{i}", 0): True for i in range(20)}
        b = {(f"t{i}", 0): i >= 4 for i in range(20)}
        self.assertEqual(cross_disagreement(a, b), 0.2)
        self.assertIsNone(cross_disagreement(a, {(f"x{i}", 0): True for i in range(20)}))

    def test_cross_disagreement_needs_distinct_tasks(self) -> None:
        a = {("t", rep): True for rep in range(30)}
        self.assertIsNone(cross_disagreement(a, dict(a)))

    def test_within_noise(self) -> None:
        self.assertTrue(within_noise(0.24, 0.22, 3.0))
        self.assertFalse(within_noise(0.26, 0.22, 3.0))
        self.assertFalse(within_noise(None, 0.22, 3.0))
        self.assertFalse(within_noise(0.24, None, 3.0))

    def test_within_noise_zero_margin(self) -> None:
        self.assertFalse(within_noise(0.22, 0.22, 0.0))
        self.assertTrue(within_noise(0.2, 0.22, 0.0))
        self.assertEqual(MIN_NOISE_TASKS, 20)


if __name__ == "__main__":
    unittest.main()
