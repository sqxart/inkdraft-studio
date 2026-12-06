"""兼容导入垫片：转发至 `inkdraft_core.matrix_layout`。"""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("inkdraft_core.matrix_layout")
