"""可观测性基座（文档 20 · O1）。

层位约定：import-linter 最底层——谁都能 import 它、它不 import 任何 app 模块
（仅 stdlib + 懒加载的 prometheus_client）。
"""
