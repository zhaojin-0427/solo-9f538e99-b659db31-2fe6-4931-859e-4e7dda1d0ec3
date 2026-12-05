"""让 tests 目录在任意工作目录下都能导入仓库根目录的 app 包。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
