"""ASMR 检测算法版本常量（asmr_detector 与 asmr_monitor 共用，避免版本漂移）。"""

#: 音频检测/章节生成算法版本；变更后 asmr_monitor 会重新处理旧版本 success 记录。
ALGORITHM_VERSION = 4
