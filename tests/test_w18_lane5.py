"""Lane 5 (report text and small fixes) of issue batch 1: #14 #19 #15 #35 #34 #21 #22."""
import re

import numpy as np
import pandas as pd
import pytest

from aar_lib import insights, report, techniques
from test_w7_sectors import _session
from test_w10_visual_fixes import S5


# ---- #14

def test_peak_target_rounds_down():
    assert techniques._peak_target(88, 70) == 75      # halfway is 79, rounded down to 75
    assert techniques._peak_target(80, 70) == 75      # exact halfway 75 stays
    assert techniques._peak_target(90, 90) == 90


