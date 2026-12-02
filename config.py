"""GNSS 监测程序集中配置。修改后保存，重新运行 main.py 即可生效。

命令行 / 函数显式参数优先。配置里的相对路径以本文件所在项目目录为基准。
None 用于关闭可选质量/告警条件，REFERENCE_XYZ=None 表示各文件首个有效点。
下方“内部辅助”无需修改；物理常量、数据字段和计算公式保留在各业务模块。
"""

from math import isfinite
from numbers import Integral, Real
from pathlib import Path

# 路径：可填写字符串或 Path；相对路径相对于项目，不受启动目录影响。
PROJECT_DIR = Path(__file__).resolve().parent
INPUT_DIR = 'sample_data'              # 默认扫描目录，读取直接子层所有 CSV
OUTPUT_DIR = 'output'                  # 批次输出根目录，各原始文件独立子目录
LOG_DIR = 'log'                        # 每批独立 UTF-8 运行日志目录，INFO/WARNING/ERROR
REPORT_SUBDIR = 'report'               # 输出根目录内的报告子目录，只填一个目录名
REPORT_FILENAME = 'monitoring_report.docx'  # 报告文件名，必须以 .docx 结尾
SAMPLE_DATA_DIR = 'sample_data'        # 常规模拟数据生成目录，独立于实际输入目录
EXTREME_DATA_DIR = 'extreme_data'      # 极端模拟数据生成目录

# 滤波：三个模式始终计算原始、滑动平均、卡尔曼序列用于并排对比。
FILTER_MODE = 'none'                  # none / moving_average / kalman，选择正式统计
FILTER_WINDOW = 5                     # 尾随滑动平均窗口，正整数，单位：有效观测点
KALMAN_PROCESS_NOISE = 0.01            # q，有限非负数，mm²/day³
KALMAN_MEASUREMENT_NOISE = 1.0         # R，有限正数，mm²
KALMAN_INITIAL_VELOCITY_VARIANCE = 1.0 # 初始速度方差，有限正数，(mm/day)²

# 告警：对清洗后未滤波位移判定 abs(位移)>阈值；None 关闭该方向。
EAST_THRESHOLD_MM = None
NORTH_THRESHOLD_MM = None
VERTICAL_THRESHOLD_MM = None          # 沉降和抬升均按绝对值判断

# 读取、清洗、坐标基准与统计。
INPUT_ENCODING = 'utf-8-sig'
ON_INVALID = 'raise'                  # raise 整文件拒绝非法行；drop 剔除并记录非法行
MIN_SATELLITES = None                 # 最小卫星数，非负整数，None 不额外筛选
MAX_PDOP = None                       # 最大 PDOP，有限正数，None 不额外筛选
SIGMA = 3.0                          # 粗差倍数，有限正数
MAX_ITERATIONS = 1                   # σ 剔除最大轮数，正整数，默认单轮
REFERENCE_XYZ = None                  # None 或 (X,Y,Z)，固定米制 WGS84 ECEF 基准
STAT_SEGMENT = '1D'                   # 正固定时长如 1D/6h/30min；all 只输出整体统计

# 每张图片含三个并排子图；尺寸是整张图宽、高，单位为英寸。
PLOT_FIGSIZE = (16.5, 4.5)
PLOT_DPI = 180                        # 正整数；像素约为 figsize × dpi
PLOT_FONT_CANDIDATES = ('Microsoft YaHei', 'SimHei', 'Noto Sans CJK SC',
                        'Source Han Sans CN', 'SimSun')  # 按顺序选择已安装中文字体
PLOT_FONT_SIZE = 10                   # 以下字体大小单位均为 pt，须为有限正数
PLOT_TITLE_SIZE = 15
PLOT_PANEL_TITLE_SIZE = 12
PLOT_LABEL_SIZE = 10
PLOT_LEGEND_SIZE = 9
PLOT_TICK_SIZE = 9


# 内部辅助：运行时读取配置，区分“省略参数”和“显式传入 None”。
DEFAULT = object()


def resolve(value, name):
    return globals()[name] if value is DEFAULT else value


def resolve_path(value):
    """仅用于配置路径；显式 CLI / API 相对路径仍由调用方按工作目录解释。"""
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError('配置路径必须是非空字符串或 Path。')
    path = Path(value)
    return (path if path.is_absolute() else Path(PROJECT_DIR) / path).resolve()


def _simple_name(value, label):
    if (not isinstance(value, str) or not value or value in ('.', '..')
            or any(c in value for c in '<>:"/\\|?*')
            or any(ord(c) < 32 for c in value) or value[-1] in ' .'):
        raise ValueError(f'{label} 必须是简单名称，不能含路径分隔符、特殊字符或尾随空格/点。')
    stem = value.split('.')[0].upper()
    if stem in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        raise ValueError(f'{label} 不能使用系统保留名称。')
    return value


def report_location(output_root):
    """校验报告名并计算路径；不创建目录，供主程序先做输入保护。"""
    folder = _simple_name(REPORT_SUBDIR, 'REPORT_SUBDIR')
    filename = _simple_name(REPORT_FILENAME, 'REPORT_FILENAME')
    if folder.casefold() in {'batch_report.json', 'batch_errors.csv', 'summary_total.csv'}:
        raise ValueError('REPORT_SUBDIR 与批次结果文件名冲突。')
    if Path(filename).suffix.lower() != '.docx':
        raise ValueError('REPORT_FILENAME 必须以 .docx 结尾。')
    return Path(output_root) / folder / filename


def plot_settings():
    """返回已校验的绘图配置；调用者在创建输出前执行。"""
    size = PLOT_FIGSIZE
    def positive(value):
        return (isinstance(value, Real) and not isinstance(value, bool)
                and isfinite(value) and value > 0)
    if not isinstance(size, (tuple, list)) or len(size) != 2 or not all(positive(v) for v in size):
        raise ValueError('PLOT_FIGSIZE 必须是两个有限正数 (宽, 高)，单位英寸。')
    if not isinstance(PLOT_DPI, Integral) or isinstance(PLOT_DPI, bool) or PLOT_DPI <= 0:
        raise ValueError('PLOT_DPI 必须为正整数。')
    if not all(isfinite(float(v) * PLOT_DPI) for v in size):
        raise ValueError('绘图像素尺寸溢出，请减小 PLOT_FIGSIZE 或 PLOT_DPI。')
    if any(float(v) * PLOT_DPI < 1 for v in size):
        raise ValueError('绘图宽、高均须至少为 1 像素，请增大 PLOT_FIGSIZE 或 PLOT_DPI。')
    fonts = PLOT_FONT_CANDIDATES
    if not isinstance(fonts, (tuple, list)) or not all(isinstance(v, str) and v.strip() for v in fonts):
        raise ValueError('PLOT_FONT_CANDIDATES 必须是字体名称列表或元组。')
    result = {'figsize': tuple(float(v) for v in size), 'dpi': int(PLOT_DPI),
              'font_candidates': tuple(fonts)}
    for key, name in {'font_size':'PLOT_FONT_SIZE', 'title_size':'PLOT_TITLE_SIZE',
                      'panel_title_size':'PLOT_PANEL_TITLE_SIZE', 'label_size':'PLOT_LABEL_SIZE',
                      'legend_size':'PLOT_LEGEND_SIZE', 'tick_size':'PLOT_TICK_SIZE'}.items():
        value = globals()[name]
        if not positive(value):
            raise ValueError(f'{name} 必须为有限正数，单位 pt。')
        result[key] = float(value)
    return result
