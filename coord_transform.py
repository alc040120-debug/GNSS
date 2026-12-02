"""WGS84 地心地固坐标转换与站心位移计算。

输入 X、Y、Z 必须为单位为米的 ECEF 坐标；输出位移统一使用毫米。
站心 ENU 的 U 轴向上，沉降使用向下为正的符号约定。
"""

import numpy as np
import pandas as pd

import config


WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
WGS84_B = WGS84_A * (1.0 - WGS84_F)


def _finite_scalar(value, name):
    """集中检查标量，避免 NaN、无穷大参与坐标运算。"""
    try:
        array = np.asarray(value, dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} 必须是有限数值。") from exc
    if array.ndim != 0 or not np.isfinite(array):
        raise ValueError(f"{name} 必须是有限数值标量。")
    return float(array)


def _validate_lat_lon(latitude_deg, longitude_deg):
    latitude = _finite_scalar(latitude_deg, "纬度")
    longitude = _finite_scalar(longitude_deg, "经度")
    if not -90.0 <= latitude <= 90.0:
        raise ValueError("纬度必须位于 [-90, 90] 度。")
    if not -180.0 <= longitude <= 180.0:
        raise ValueError("经度必须位于 [-180, 180] 度。")
    return latitude, longitude


def _validate_reference(reference_xyz):
    try:
        reference = np.asarray(reference_xyz, dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("基准点必须包含三个有限的 ECEF 坐标，单位为米。") from exc
    if reference.shape != (3,) or not np.all(np.isfinite(reference)):
        raise ValueError("基准点必须包含三个有限的 ECEF 坐标，单位为米。")
    # 排除经纬度、局部坐标或全零坐标被误当成 ECEF 的常见情形。
    radius = np.hypot(np.hypot(reference[0], reference[1]), reference[2])
    if not 1.0e6 <= radius <= 1.0e8:
        raise ValueError("基准点距地心的距离应在 1e6～1e8 米，请确认输入是米制 ECEF 坐标。")
    return reference


def geodetic_to_ecef(latitude_deg, longitude_deg, height_m=0.0):
    """将 WGS84 大地纬度、经度（度）及椭球高（米）转换为 ECEF。"""
    latitude, longitude = _validate_lat_lon(latitude_deg, longitude_deg)
    height = _finite_scalar(height_m, "椭球高")
    lat, lon = np.deg2rad([latitude, longitude])
    sin_lat, cos_lat = np.sin(lat), np.cos(lat)
    prime_vertical = WGS84_A / np.sqrt(1.0 - WGS84_E2 * sin_lat**2)
    with np.errstate(over="ignore", invalid="ignore"):
        xyz = np.array([
            (prime_vertical + height) * cos_lat * np.cos(lon),
            (prime_vertical + height) * cos_lat * np.sin(lon),
            (prime_vertical * (1.0 - WGS84_E2) + height) * sin_lat,
        ])
    if not np.all(np.isfinite(xyz)):
        raise ValueError("坐标转换结果溢出，请检查椭球高。")
    return xyz


def ecef_to_geodetic(x, y, z):
    """返回 WGS84 (大地纬度/度, 经度/度, 椭球高/米)。

    迭代求大地纬度，避免将地心纬度直接用于站心旋转。
    极点经度无唯一值，此处约定为 0 度。
    """
    x, y, z = _validate_reference([x, y, z])
    p = float(np.hypot(x, y))
    if p < 1.0e-8:
        return (90.0 if z >= 0.0 else -90.0, 0.0, float(abs(z) - WGS84_B))
    longitude = np.arctan2(y, x)
    latitude = np.arctan2(z, p * (1.0 - WGS84_E2))
    for _ in range(100):
        sin_lat = np.sin(latitude)
        prime_vertical = WGS84_A / np.sqrt(1.0 - WGS84_E2 * sin_lat**2)
        updated = np.arctan2(z + WGS84_E2 * prime_vertical * sin_lat, p)
        if abs(updated - latitude) < 1.0e-14:
            latitude = updated
            break
        latitude = updated
    else:
        raise ValueError("ECEF 转大地坐标迭代未收敛，请检查基准点。")
    sin_lat, cos_lat = np.sin(latitude), np.cos(latitude)
    # 投影形式在赤道和近极点均稳定，不需要除以 cos(latitude)。
    height = p * cos_lat + z * sin_lat - WGS84_A * np.sqrt(
        1.0 - WGS84_E2 * sin_lat**2
    )
    return float(np.rad2deg(latitude)), float(np.rad2deg(longitude)), float(height)


def ecef_to_enu_rotation(latitude_deg, longitude_deg):
    """返回 ECEF 差向量到站心东、北、天方向的 3×3 正交旋转矩阵。"""
    latitude, longitude = _validate_lat_lon(latitude_deg, longitude_deg)
    lat, lon = np.deg2rad([latitude, longitude])
    sin_lat, cos_lat = np.sin(lat), np.cos(lat)
    sin_lon, cos_lon = np.sin(lon), np.cos(lon)
    return np.array([
        [-sin_lon, cos_lon, 0.0],
        [-sin_lat * cos_lon, -sin_lat * sin_lon, cos_lat],
        [cos_lat * cos_lon, cos_lat * sin_lon, sin_lat],
    ], dtype=float)


def transform_displacements(data, reference_xyz=config.DEFAULT):
    """计算相对于固定基准点的位移，返回 (结果数据, 基准元数据)。

    未传入基准点时，以清洗后时间最早的有效观测为基准。所有时刻
    采用同一个站心坐标系，不随观测点更新旋转矩阵。
    """
    reference_xyz = config.resolve(reference_xyz, 'REFERENCE_XYZ')
    if not isinstance(data, pd.DataFrame) or data.empty:
        raise ValueError("坐标转换输入必须是非空 DataFrame。")
    required = {"time", "x", "y", "z"}
    missing = sorted(required.difference(data.columns))
    if missing:
        raise ValueError(f"坐标转换缺少字段：{', '.join(missing)}。")
    result = data.copy()
    try:
        result["time"] = pd.to_datetime(result["time"], errors="raise")
        xyz = result[["x", "y", "z"]].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("时间或 X/Y/Z 坐标非法，无法执行坐标转换。") from exc
    if result["time"].isna().any() or not np.all(np.isfinite(xyz)):
        raise ValueError("时间或 X/Y/Z 坐标存在缺失值、NaN 或无穷大。")
    if not pd.api.types.is_datetime64_any_dtype(result["time"].dtype):
        raise ValueError("时间格式不统一，无法执行坐标转换。")
    if result["time"].dt.tz is not None:
        raise ValueError("时间必须是不带时区的统一时间。")
    result = result.sort_values("time", kind="mergesort").reset_index(drop=True)
    xyz = result[["x", "y", "z"]].to_numpy(dtype=float)
    default_reference = reference_xyz is None
    reference = _validate_reference(xyz[0] if default_reference else reference_xyz)
    latitude, longitude, height = ecef_to_geodetic(*reference)
    rotation = ecef_to_enu_rotation(latitude, longitude)
    with np.errstate(over="ignore", invalid="ignore"):
        enu_mm = ((xyz - reference) @ rotation.T) * 1000.0
        horizontal_mm = np.hypot(enu_mm[:, 0], enu_mm[:, 1])
        displacement_3d_mm = np.hypot(horizontal_mm, enu_mm[:, 2])
    if not (np.all(np.isfinite(enu_mm)) and np.all(np.isfinite(displacement_3d_mm))):
        raise ValueError("位移计算结果溢出，请检查坐标数值和单位。")
    result["east_mm"] = enu_mm[:, 0]
    result["north_mm"] = enu_mm[:, 1]
    result["up_mm"] = enu_mm[:, 2]
    result["settlement_mm"] = -enu_mm[:, 2]
    result["horizontal_mm"] = horizontal_mm
    result["displacement_3d_mm"] = displacement_3d_mm
    metadata = {
        "reference_x_m": float(reference[0]),
        "reference_y_m": float(reference[1]),
        "reference_z_m": float(reference[2]),
        "latitude_deg": latitude,
        "longitude_deg": longitude,
        "height_m": height,
        "reference_mode": "first_valid" if default_reference else "explicit",
        "reference_time": result["time"].iloc[0].isoformat() if default_reference else "",
    }
    return result, metadata
