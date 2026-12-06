"""兼容导入垫片：转发至 `inkdraft_core.engine`。"""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("inkdraft_core.engine")
