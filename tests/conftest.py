import os
import sys

# 保证 pytest 能从 tests/ 目录导入项目根的 app 模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
