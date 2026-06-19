"""Headless pair-A overlay PTS goldens (``VideoExpectation.frame`` = ``presentation_key``).

Values are verified by ``tests/test_manual_suite_pair_a_presentation_keys.py``.
"""

# ``file_example_AVI_640_800kB.avi`` — same media as ``TestManualSuiteSyncIntegration._pair_a``.
PAIR_A_AVI_AFTER_STEP_1_PTS = 1
PAIR_A_AVI_AFTER_STEP_30_PTS = 30
PAIR_A_AVI_AFTER_MT09_NET_PTS = 5

# ``file_example_AVI_640_800kB_12fps_with_1s_black.mp4`` — normative TestSuite pair A CFR control.
PAIR_A_CFR_MP4_AFTER_STEP_1_PTS = 1024
PAIR_A_CFR_MP4_AFTER_STEP_30_PTS = 30720
