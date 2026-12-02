"""用无界面 matplotlib 后端保存原始、滑动平均及卡尔曼位移对比图。"""

from pathlib import Path

import config

import matplotlib
matplotlib.use('Agg')  # 无需桌面窗口，适用于命令行及自动测试。
import matplotlib.dates as mdates
from matplotlib import font_manager
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


FILTER_MODES = ('none', 'moving_average', 'kalman')


def plot_displacements(data, output_dir, prefix='gnss', alarms=None, filter_mode=config.DEFAULT):
    """每个方向保存一张 1×3 对比图，所有面板共享时间及位移尺度。

    data 须包含 time、east/north/settlement_mm 以及同三方向的
    *_moving_average_mm、*_kalman_mm；图中使用流水线已计算的结果，
    不隐式重新滤波。filter_mode 仅标记当前 CSV 输出选择的模式。
    alarms 的 time、direction、displacement_mm 定位原始位移告警；
    direction='vertical' 映射沉降图，告警只画在原始面板。
    """
    # 配置在每次调用时解析并校验，非法值不得留下输出目录或部分图件。
    settings = config.plot_settings()
    filter_mode = config.resolve(filter_mode, 'FILTER_MODE')
    if not isinstance(data, pd.DataFrame) or data.empty:
        raise ValueError('绘图数据必须是非空 DataFrame。')
    if not prefix or Path(prefix).name != prefix or '/' in prefix or '\\' in prefix:
        raise ValueError('图片前缀必须是简单文件名。')
    if filter_mode not in FILTER_MODES:
        raise ValueError('绘图滤波模式必须为 none、moving_average 或 kalman。')
    directions = ('east', 'north', 'settlement')
    columns = [f'{direction}_mm' for direction in directions]
    comparison_columns = [f'{direction}_{method}_mm'
                          for method in ('moving_average', 'kalman')
                          for direction in directions]
    missing = [column for column in ['time', *columns, *comparison_columns]
               if column not in data.columns]
    if missing:
        raise ValueError(f'绘图对比数据列不完整，缺少：{", ".join(missing)}。')
    try:
        values = data[columns + comparison_columns].to_numpy(dtype=float)
        times = pd.to_datetime(data['time'], errors='coerce')
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('绘图数据包含非法时间或非数值位移。') from exc
    if not np.isfinite(values).all():
        raise ValueError('绘图数据含非法原始或滤波位移。')
    if times.isna().any() or not pd.api.types.is_datetime64_any_dtype(times.dtype):
        raise ValueError('绘图数据含非法时间。')
    # 性能优化：只复制绘图所需10列，避免连带复制坐标、质量、模长等大表列。
    sorted_data = data[['time', *columns, *comparison_columns]].copy()
    sorted_data['time'] = times
    sorted_data[columns + comparison_columns] = values
    # 性能优化：流水线已按时间排序；公开API仍对乱序输入保留排序能力。
    if not sorted_data['time'].is_monotonic_increasing:
        sorted_data = sorted_data.sort_values('time')
    alarm_data = None
    if alarms is not None and not alarms.empty:
        required = ['time', 'direction', 'displacement_mm']
        missing = [column for column in required if column not in alarms.columns]
        if missing:
            raise ValueError(f'绘图告警列不完整，缺少：{", ".join(missing)}。')
        alarm_data = alarms[required].copy()
        if not alarm_data['direction'].isin(['east', 'north', 'vertical']).all():
            raise ValueError('绘图告警方向必须为 east、north 或 vertical。')
        try:
            alarm_values = alarm_data['displacement_mm'].to_numpy(dtype=float)
            alarm_data['time'] = pd.to_datetime(alarm_data['time'], errors='coerce')
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError('绘图告警数据包含非法时间或非数值位移。') from exc
        if not np.isfinite(alarm_values).all():
            raise ValueError('绘图告警数据含非法位移。')
        if alarm_data['time'].isna().any():
            raise ValueError('绘图告警数据含非法时间。')
        alarm_data['displacement_mm'] = alarm_values
        if not alarm_data['time'].is_monotonic_increasing:
            alarm_data = alarm_data.sort_values('time')
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    installed = {font.name for font in font_manager.fontManager.ttflist}
    cjk_font = next((name for name in settings['font_candidates'] if name in installed), None)
    style = {'font.family': cjk_font or 'DejaVu Sans', 'axes.unicode_minus': False,
             'font.size': settings['font_size'], 'axes.titlesize': settings['panel_title_size'],
             'axes.labelsize': settings['label_size'], 'legend.fontsize': settings['legend_size'],
             'xtick.labelsize': settings['tick_size'], 'ytick.labelsize': settings['tick_size']}
    configs = [
        ('east', '东向位移', 'East displacement'),
        ('north', '北向位移', 'North displacement'),
        ('settlement', '竖向沉降（向下为正）', 'Vertical settlement (positive downward)'),
    ]
    panels = [
        ('none', '原始数据', 'Raw data', '#475569'),
        ('moving_average', '滑动平均滤波', 'Moving average', '#137F8A'),
        ('kalman', '卡尔曼滤波', 'Kalman filter', '#7553B4'),
    ]
    paths = []
    with plt.rc_context(style):
        for suffix, chinese, english in configs:
            fig, axes = plt.subplots(1, 3, figsize=settings['figsize'], sharex=True,
                                     sharey=True, constrained_layout=True)
            try:
                fig.suptitle(f'{chinese if cjk_font else english}  |  n = {len(sorted_data)}',
                             fontsize=settings['title_size'], fontweight='bold', color='#1E293B')
                for ax, (mode, chinese_panel, english_panel, color) in zip(axes, panels):
                    title = chinese_panel if cjk_font else english_panel
                    selected = mode == filter_mode
                    if selected:
                        title += ' · 当前输出' if cjk_font else ' · Selected output'
                    ax.set_title(title, loc='left', pad=12,
                                 fontweight='bold' if selected else 'normal', color=color)
                    if selected:
                        ax.set_facecolor('#F5F8FC')
                    raw_column = f'{suffix}_mm'
                    if mode != 'none':
                        ax.plot(sorted_data['time'], sorted_data[raw_column],
                                color='#CBD5E1', linewidth=0.9, alpha=0.65,
                                label='原始参考' if cjk_font else 'Raw reference', zorder=1)
                    column = raw_column if mode == 'none' else f'{suffix}_{mode}_mm'
                    ax.plot(sorted_data['time'], sorted_data[column], color=color,
                            linewidth=1.4 if mode == 'none' else 2.0,
                            marker='o' if mode == 'none' else None, markersize=2.8,
                            label=chinese_panel if cjk_font else english_panel, zorder=3)
                    if mode == 'none' and alarm_data is not None:
                        direction = 'vertical' if suffix == 'settlement' else suffix
                        direction_alarms = alarm_data[alarm_data['direction'] == direction]
                        if not direction_alarms.empty:
                            count = len(direction_alarms)
                            label = f'原始告警 ({count})' if cjk_font else f'Raw alarms ({count})'
                            ax.scatter(direction_alarms['time'], direction_alarms['displacement_mm'],
                                       marker='^', color='#DC2626', edgecolors='white',
                                       linewidths=0.5, s=58, zorder=5, label=label)
                    ax.legend(loc='best', frameon=False, fontsize=settings['legend_size'])
                    ax.axhline(0, color='#94A3B8', linewidth=0.7, linestyle='--', alpha=0.7)
                    ax.set_xlabel('时间（输入时间标准）' if cjk_font else 'Time (input time standard)')
                    ax.grid(True, linestyle=':', alpha=0.3)
                    ax.spines[['top', 'right']].set_visible(False)
                    ax.spines[['bottom', 'left']].set_color('#CBD5E1')
                    ax.tick_params(colors='#475569', labelsize=settings['tick_size'])
                    locator = mdates.AutoDateLocator(minticks=3, maxticks=5)
                    ax.xaxis.set_major_locator(locator)
                    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
                    ax.margins(x=0.03, y=0.12)
                axes[0].set_ylabel('位移 / mm' if cjk_font else 'Displacement / mm')
                if suffix == 'settlement':
                    # sharey 联动所有面板；仅反转一次，避免三次重复切换。
                    axes[0].invert_yaxis()
                target = output_dir / f'{prefix}_{suffix}.png'
                fig.savefig(target, dpi=settings['dpi'], facecolor='white')
                paths.append(target)
            finally:
                plt.close(fig)
    return paths
