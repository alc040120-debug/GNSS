"""Interactive Streamlit interface for GNSS slope monitoring analysis."""

from __future__ import annotations

from datetime import datetime
import io

import pandas as pd
import streamlit as st

from web_service import MAX_TOTAL_UPLOAD_BYTES, MAX_UPLOAD_FILES, WebInputError, run_web_batch


st.set_page_config(
    page_title="GNSS 边坡形变监测",
    page_icon="📡",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    .stApp { background: #f4f7fb; color: #132238; }
    .block-container { max-width: 1180px; padding-top: 2rem; padding-bottom: 4rem; }
    .gnss-hero {
        padding: 2rem 2.2rem; border-radius: 22px; margin-bottom: 1.2rem;
        background: linear-gradient(125deg, #0a375f 0%, #0e6580 58%, #168f91 100%);
        color: white; box-shadow: 0 18px 45px rgba(15, 58, 88, .18);
    }
    .gnss-kicker { font-size: .9rem; letter-spacing: .13em; font-weight: 700; opacity: .78; }
    .gnss-hero h1 { color: white; margin: .45rem 0 .7rem; font-size: clamp(2rem, 5vw, 3.35rem); }
    .gnss-hero p { font-size: 1.05rem; line-height: 1.8; max-width: 760px; margin: 0; opacity: .92; }
    [data-testid="stForm"] { background: white; border: 1px solid #dbe5ef; border-radius: 18px; padding: 1.1rem; }
    [data-testid="stMetric"] { background: white; border: 1px solid #dbe5ef; border-radius: 14px; padding: .9rem 1rem; }
    div[data-testid="stDownloadButton"] button, div[data-testid="stFormSubmitButton"] button {
        min-height: 2.75rem; border-radius: 10px; font-weight: 700;
    }
    .gnss-note { color: #4a6075; font-size: .95rem; line-height: 1.7; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    """
    <section class="gnss-hero">
      <div class="gnss-kicker">GNSS · ECEF → ENU · 形变分析</div>
      <h1>公路边坡形变监测</h1>
      <p>上传监测 CSV，在线完成数据清洗、三模式滤波、位移统计和阈值告警，随后查看图表并下载完整分析成果。</p>
    </section>
    """,
    unsafe_allow_html=True,
)

st.caption(
    f"一次最多上传 {MAX_UPLOAD_FILES} 个 CSV，总大小不超过 "
    f"{MAX_TOTAL_UPLOAD_BYTES // (1024 * 1024)} MB。上传文件仅用于本次分析，处理完成后临时文件会自动清理。"
)


def optional_positive(enabled: bool, value: float) -> float | None:
    return float(value) if enabled else None


with st.form("analysis_form", clear_on_submit=False):
    uploads = st.file_uploader(
        "上传 GNSS 观测文件",
        type=["csv"],
        accept_multiple_files=True,
        help="列名、坐标单位和时间格式须符合项目 README 中的输入规范。",
    )

    basic_tab, filter_tab, alarm_tab = st.tabs(["基础设置", "滤波设置", "预警设置"])

    with basic_tab:
        left, middle, right = st.columns(3)
        with left:
            segment = st.text_input("统计分段", value="1D", help="例如 1D、6h、30min；all 表示只统计全时段。")
            invalid_label = st.selectbox("非法记录处理", ["停止并提示", "剔除并记录"])
            encoding = st.selectbox("CSV 编码", ["utf-8-sig", "gb18030"])
        with middle:
            sigma = st.number_input("粗差剔除倍数 σ", min_value=0.01, value=3.0, step=0.1)
            max_iterations = st.number_input("σ 剔除迭代次数", min_value=1, max_value=100, value=1, step=1)
            auto_reference = st.checkbox("每个文件使用首个有效点作为基准", value=True)
        with right:
            ref_x = st.number_input("固定基准 X（m）", value=6378137.0, format="%.6f")
            ref_y = st.number_input("固定基准 Y（m）", value=0.0, format="%.6f")
            ref_z = st.number_input("固定基准 Z（m）", value=0.0, format="%.6f")

        quality_left, quality_right = st.columns(2)
        with quality_left:
            use_min_satellites = st.checkbox("启用最小卫星数", value=False)
            min_satellites = st.number_input("最小卫星数", min_value=0, value=8, step=1)
        with quality_right:
            use_max_pdop = st.checkbox("启用最大 PDOP", value=False)
            max_pdop = st.number_input("最大 PDOP", min_value=0.01, value=3.0, step=0.1)

    with filter_tab:
        mode_labels = {
            "原始位移（不滤波）": "none",
            "滑动平均": "moving_average",
            "常速度卡尔曼": "kalman",
        }
        filter_label = st.selectbox("正式输出模式", list(mode_labels))
        filter_left, filter_right = st.columns(2)
        with filter_left:
            filter_window = st.number_input("滑动平均窗口（有效观测点）", min_value=1, value=5, step=1)
            kalman_q = st.number_input("卡尔曼过程噪声 q（mm²/day³）", min_value=0.0, value=0.01, format="%.6f")
        with filter_right:
            kalman_r = st.number_input("卡尔曼观测噪声 R（mm²）", min_value=0.000001, value=1.0, format="%.6f")
            kalman_pv = st.number_input("初始速度方差（mm/day）²", min_value=0.000001, value=1.0, format="%.6f")
        st.info("无论选择哪种正式输出，结果中都会保留原始、滑动平均和卡尔曼三组对比。")

    with alarm_tab:
        alarm_columns = st.columns(3)
        alarm_specs = [
            ("东向", 5.0),
            ("北向", 3.0),
            ("竖向", 1.5),
        ]
        alarm_values: list[tuple[bool, float]] = []
        for column, (label, default) in zip(alarm_columns, alarm_specs):
            with column:
                enabled = st.checkbox(f"启用{label}告警", value=False, key=f"alarm_{label}")
                threshold = st.number_input(
                    f"{label}阈值（mm）", min_value=0.000001, value=default, key=f"threshold_{label}"
                )
                alarm_values.append((enabled, threshold))
        st.caption("告警始终依据清洗后的未滤波位移，并按绝对值超过阈值判定。")

    submitted = st.form_submit_button("开始分析", type="primary", use_container_width=True)


if submitted:
    try:
        upload_payload = [(item.name, item.getvalue()) for item in uploads]
        options = {
            "reference_xyz": None if auto_reference else (ref_x, ref_y, ref_z),
            "segment": segment.strip(),
            "on_invalid": "raise" if invalid_label == "停止并提示" else "drop",
            "min_satellites": int(min_satellites) if use_min_satellites else None,
            "max_pdop": float(max_pdop) if use_max_pdop else None,
            "sigma": float(sigma),
            "max_iterations": int(max_iterations),
            "encoding": encoding,
            "filter_mode": mode_labels[filter_label],
            "filter_window": int(filter_window),
            "kalman_process_noise": float(kalman_q),
            "kalman_measurement_noise": float(kalman_r),
            "kalman_initial_velocity_variance": float(kalman_pv),
            "east_threshold": optional_positive(*alarm_values[0]),
            "north_threshold": optional_positive(*alarm_values[1]),
            "vertical_threshold": optional_positive(*alarm_values[2]),
        }
        with st.spinner("正在清洗数据、计算位移并生成报告…"):
            st.session_state["analysis_result"] = run_web_batch(upload_payload, options)
            st.session_state["analysis_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    except (WebInputError, ValueError, OSError, LookupError) as exc:
        st.error(str(exc))
    except Exception:
        st.error("分析未完成。请检查 CSV 格式和参数；若问题持续，请查看应用日志。")


result = st.session_state.get("analysis_result")
if result:
    report = result["report"]
    successes = int(report.get("success_count", 0))
    failures = int(report.get("failed_count", 0))
    alarm_count = sum(int(item.get("alarm_count", 0)) for item in report.get("results", []))

    st.subheader("分析结果")
    st.caption(f"完成时间：{st.session_state.get('analysis_time', '—')}")
    metric_columns = st.columns(4)
    metric_columns[0].metric("文件总数", report.get("total_files", 0))
    metric_columns[1].metric("成功", successes)
    metric_columns[2].metric("失败 / 跳过", failures)
    metric_columns[3].metric("告警事件", alarm_count)

    if failures:
        st.warning("部分文件未成功处理；错误明细已包含在下方和完整结果包中。")
        errors = report.get("errors", [])
        if errors:
            st.dataframe(pd.DataFrame(errors), use_container_width=True, hide_index=True)
    else:
        st.success("分析完成，报告和全部中间结果已准备好。")

    download_columns = st.columns(3)
    with download_columns[0]:
        st.download_button(
            "下载完整结果 ZIP",
            data=result["archive"],
            file_name="gnss_analysis_results.zip",
            mime="application/zip",
            use_container_width=True,
            type="primary",
        )
    with download_columns[1]:
        if result.get("document"):
            st.download_button(
                "下载 Word 分析报告",
                data=result["document"],
                file_name="gnss_monitoring_report.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                use_container_width=True,
            )
    with download_columns[2]:
        if result.get("summary"):
            st.download_button(
                "下载批次汇总 CSV",
                data=result["summary"],
                file_name="summary_total.csv",
                mime="text/csv",
                use_container_width=True,
            )

    if result.get("summary"):
        st.subheader("批次汇总")
        summary_frame = pd.read_csv(io.BytesIO(result["summary"]))
        st.dataframe(summary_frame, use_container_width=True, hide_index=True)

    plots = result.get("plots", {})
    if plots:
        st.subheader("位移与滤波对比图")
        preview_items = list(plots.items())[:12]
        if len(plots) > len(preview_items):
            st.caption(f"页面展示前 {len(preview_items)} 张；全部 {len(plots)} 张图片均已包含在 ZIP 中。")
        for name, image_bytes in preview_items:
            with st.expander(name, expanded=len(preview_items) <= 3):
                st.image(image_bytes, caption=name, use_container_width=True)

    with st.expander("查看完整生成文件清单"):
        st.code("\n".join(result.get("file_manifest", [])), language=None)


st.markdown(
    """
    <p class="gnss-note">
    结果用于工程分析辅助。正式监测应用中，请结合测点稳定性、仪器精度、现场巡查和经标定的阈值进行判断。
    </p>
    """,
    unsafe_allow_html=True,
)
