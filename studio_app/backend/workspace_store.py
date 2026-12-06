"""兼容导入垫片：转发至 `inkdraft_core.workspace_store`。"""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("inkdraft_core.workspace_store")
