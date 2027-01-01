import unittest

from workspace.ai import shanten


class SegmentCacheTests(unittest.TestCase):
    def setUp(self):
        for fn in (shanten._max_natural_used, shanten._combine_natural_states):
            fn.cache_clear()
            self.addCleanup(fn.cache_clear)

    def test_equivalent_suit_shapes_share_combination(self):
        left = (1, 1, 1) + (0,) * 31
        right = (0,) * 6 + (1, 1, 1) + (0,) * 25
        self.assertEqual(shanten._max_natural_used(left, 1), 3)
        self.assertEqual(shanten._max_natural_used(right, 1), 3)
        self.assertEqual(shanten._combine_natural_states.cache_info().hits, 1)

    def test_single_pool_and_group_limit_are_independent(self):
        # Isolated honors have the same decomposition states as an empty segment.
        empty = (0,) * 34
        singles = (0,) * 32 + (1, 1)
        self.assertEqual(shanten._max_natural_used(empty, 1), 0)
        self.assertEqual(shanten._max_natural_used(singles, 1), 2)
        self.assertEqual(shanten._max_natural_used(singles, 0), 1)
