import os
import sys

# src 布局：pytest 直接使用 backend/src 下的 lan_transfer 包
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend", "src"))
