"""生成两组可复现的 GNSS 样例；不依赖本项目的坐标转换实现。"""

from pathlib import Path

import config
import json

import numpy as np
import pandas as pd


def generate_samples(output_dir=None):
    """生成理想直线样例和带噪声、粗差的中文表头样例。"""
    directory = Path(output_dir) if output_dir else config.resolve_path(config.SAMPLE_DATA_DIR)
    directory.mkdir(parents=True, exist_ok=True)

    # 赤道、本初子午线处 E=Y、N=Z、U=X，能独立验证轴向和沉降符号。
    sample1_time = pd.date_range("2026-01-01", periods=72, freq="h")
    sample1_days = np.arange(72, dtype=float) / 24.0
    sample1 = pd.DataFrame({
        "time": sample1_time.strftime("%Y-%m-%d %H:%M:%S"),
        "x": 6378137.0 - 0.5 * sample1_days / 1000.0,
        "y": 2.0 * sample1_days / 1000.0,
        "z": -1.0 * sample1_days / 1000.0,
        "satellites": np.full(72, 18, dtype=int),
        "pdop": np.full(72, 1.2),
    })
    sample1_path = directory / "sample_1.csv"
    sample1.to_csv(sample1_path, index=False, encoding="utf-8-sig", float_format="%.12f")

    # 独立使用 WGS84 定义构造纬度 30°、经度 114°、高程 50 m 的基准。
    a = 6378137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)
    latitude, longitude = np.deg2rad([30.0, 114.0])
    sin_lat, cos_lat = np.sin(latitude), np.cos(latitude)
    sin_lon, cos_lon = np.sin(longitude), np.cos(longitude)
    normal = a / np.sqrt(1.0 - e2 * sin_lat ** 2)
    reference = np.array([
        (normal + 50.0) * cos_lat * cos_lon,
        (normal + 50.0) * cos_lat * sin_lon,
        (normal * (1.0 - e2) + 50.0) * sin_lat,
    ])
    time2 = pd.date_range("2026-02-01", periods=120, freq="h")
    days2 = np.arange(120, dtype=float) / 24.0
    rng = np.random.default_rng(20261120)
    noise = rng.normal(0.0, 0.10, size=(120, 3))
    noise[0] = 0.0
    east = 1.5 * days2 + noise[:, 0]
    north = -0.8 * days2 + noise[:, 1]
    up = -0.4 * days2 + noise[:, 2]
    # E/N/U 三个单位基向量分别写出，避免调用被测试模块生成真值。
    east_axis = np.array([-sin_lon, cos_lon, 0.0])
    north_axis = np.array([-sin_lat * cos_lon, -sin_lat * sin_lon, cos_lat])
    up_axis = np.array([cos_lat * cos_lon, cos_lat * sin_lon, sin_lat])
    xyz = reference + (east[:, None] * east_axis + north[:, None] * north_axis
                       + up[:, None] * up_axis) / 1000.0
    outlier_indices = [20, 60, 100]
    xyz[outlier_indices] += np.array([[0.8, -0.6, 0.7], [-0.9, 0.8, -0.7], [1.0, 0.9, 0.8]])
    sample2 = pd.DataFrame({
        "时间": time2.strftime("%Y-%m-%d %H:%M:%S"),
        "X坐标": xyz[:, 0],
        "Y坐标": xyz[:, 1],
        "Z坐标": xyz[:, 2],
        "卫星数": rng.integers(14, 23, size=120),
        "PDOP值": rng.uniform(0.8, 1.5, size=120),
    })
    sample2_path = directory / "sample_2.csv"
    sample2.to_csv(sample2_path, index=False, encoding="utf-8-sig", float_format="%.12f")
    metadata = {
        "coordinate_system": "WGS84 ECEF, metres",
        "time_system": "naive local time, hourly epochs",
        "sample_1.csv": {
            "count": 72, "reference_xyz_m": [6378137.0, 0.0, 0.0],
            "rates_mm_per_day": {"east": 2.0, "north": -1.0, "settlement": 0.5},
            "expected_outliers": 0,
        },
        "sample_2.csv": {
            "count": 120, "reference_xyz_m": reference.tolist(),
            "reference_geodetic": [30.0, 114.0, 50.0],
            "rates_mm_per_day": {"east": 1.5, "north": -0.8, "settlement": 0.4},
            "noise_std_mm": 0.10, "random_seed": 20261120,
            "outlier_indices_zero_based": outlier_indices,
            "outlier_source_rows": [index + 2 for index in outlier_indices],
            "expected_outliers": 3,
        },
    }
    (directory / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sample1_path, sample2_path


if __name__ == "__main__":
    for path in generate_samples():
        print(f"已生成样例：{path}")
