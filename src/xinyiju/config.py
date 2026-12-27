"""一处配置：全部待试验可调参数集中在此，值旁标明“待试验”：现在是暂定的数，还没有用足够多的书试出来。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final


# 唯一一处维护所有待试验可调参数的元数据，测试可覆写暂用值，但默认值只在此处定义。
PENDING_TRIAL_FIELDS: Final[dict[str, str]] = {
    "scout_first_pages": "待试验（识书首批页数）",
    "scout_more_pages": "待试验（识书追加页数上限）",
    "default_trial_pages": "待试验（试读默认页数）",
    "batch_size": "待试验（一批多大，单位是页）",
    "context_segments": "待试验（批外前后文两侧各给几段正文）",
    "read_through_chars": "待试验（译文多少字以内一次通读完，再长就按章分份）",
    "max_in_flight_orders": "待试验（同时在外派工单上限，全工序共用）",
    "uncertain_wait_seconds": "待试验（结果不明等多久，从发送起算只等一段，到上限准予补发）",
    "not_accepted_wait_seconds": "待试验（对方明说没受理等多久到上限，到上限全书暂停）",
    "not_accepted_retry_interval_seconds": "待试验（没受理后隔一会儿再试的间隔）",
    "consecutive_failure_limit": "待试验（连着几张记‘没办成’算失手并停止）",
    "notes_per_order": "待试验（同一章的题目，一组最多几道）",
    "audit_notes_per_order": "待试验（一次复审最多定几条注）",
    "whole_text_chars": "待试验（译文多少字以内，写导读、复审时直接给全书译文；和通读一次读完的数一致）",
    "lookup_segments": "待试验（在本书译文里查一次，最多给几段）",
    "batch_look_seconds": "待试验（交出去的批，至少隔几秒去问一次办完没有）",
    "batch_look_most_seconds": "待试验（交出去的批等得久了，最多隔几秒去问一次）",
    "page_image_long_side_px": "待试验（整页图长边像素，一律照此出，不判断原件够不够大）",
    "crop_scale_factor": "待试验（裁图清晰度，暂定整页图的 2 倍）",
    "zoom_min_side_ratio": "待试验（照录要求放大的框最少占整页宽、高的比例，太小的照这个放宽）",
    "figure_padding_ratio": "待试验（放插图四边各放宽整页宽、高的比例）",
    "review_zoom_overlap": "待试验（复看放大图上下两张的重叠占页高的比例）",
}


@dataclass(frozen=True)
class FoundationConfig:
    """派工和办书的配置（所有默认值均标“待试验”，测试可传入更短的暂用值）。"""

    # 一批几页原文（待试验）
    batch_size: int = 2  # 待试验
    # 同时在外的派工单上限，所有工序共用（待试验）
    max_in_flight_orders: int = 4  # 待试验
    # 结果不明等待上限（秒），从发送起算只等一段，到了上限准予补发（待试验）
    uncertain_wait_seconds: float = 120.0  # 待试验
    # 对方明说没受理的等待上限（秒），到了上限全书暂停（待试验）
    not_accepted_wait_seconds: float = 300.0  # 待试验
    # 对方明说没受理后的重试等待间隔（秒）（待试验）
    not_accepted_retry_interval_seconds: float = 5.0  # 待试验
    # 连着几张派工单记“没办成”即停止发送（待试验）
    consecutive_failure_limit: int = 3  # 待试验
    # 后添的字段只能按名字给，免得挪动上面各项的位置参数次序
    scout_first_pages: int = field(default=2, kw_only=True)  # 待试验
    scout_more_pages: int = field(default=6, kw_only=True)  # 待试验
    default_trial_pages: int = field(default=2, kw_only=True)  # 待试验
    # 批外前后文两侧各给几段正文（待试验）
    context_segments: int = field(default=1, kw_only=True)  # 待试验
    # 一份通读最多装多少字译文；一章不拆，一章就超过的自成一份（待试验）
    read_through_chars: int = field(default=60_000, kw_only=True)  # 待试验
    notes_per_order: int = field(default=6, kw_only=True)  # 待试验
    audit_notes_per_order: int = field(default=30, kw_only=True)  # 待试验
    whole_text_chars: int = field(default=60_000, kw_only=True)  # 待试验
    lookup_segments: int = field(default=12, kw_only=True)  # 待试验
    # 交出去的批，头一次隔几秒去问，等得久了最多隔几秒问一次
    batch_look_seconds: float = field(default=30.0, kw_only=True)  # 待试验
    batch_look_most_seconds: float = field(default=300.0, kw_only=True)  # 待试验

    def __post_init__(self) -> None:
        if min(self.scout_first_pages, self.scout_more_pages, self.default_trial_pages) < 1:
            raise ValueError("识书和试读页数必须为正")
        if min(self.notes_per_order, self.audit_notes_per_order, self.lookup_segments, self.whole_text_chars) < 1:
            raise ValueError("写注、复审一组的条数，查译文的段数和给全书译文的字数必须为正")
        if min(self.batch_look_seconds, self.batch_look_most_seconds) < 0:
            raise ValueError("隔几秒去问一次批的进度不能是负的")
        if self.batch_size < 1:
            raise ValueError("batch_size 必须 >= 1")
        if self.read_through_chars < 1:
            raise ValueError("read_through_chars 必须 >= 1")
        if self.context_segments < 0:
            raise ValueError("context_segments 必须 >= 0")
        if self.max_in_flight_orders < 1:
            raise ValueError("max_in_flight_orders 必须 >= 1")
        if self.uncertain_wait_seconds < 0:
            raise ValueError("uncertain_wait_seconds 必须 >= 0")
        if self.not_accepted_wait_seconds < 0:
            raise ValueError("not_accepted_wait_seconds 必须 >= 0")
        if self.not_accepted_retry_interval_seconds < 0:
            raise ValueError("not_accepted_retry_interval_seconds 必须 >= 0")
        if self.consecutive_failure_limit < 1:
            raise ValueError("consecutive_failure_limit 必须 >= 1")


@dataclass(frozen=True)
class PageImageConfig:
    """拆页、出页图与裁图配置（所有默认值均标“待试验”）。"""

    # 整页图长边像素（待试验）
    page_image_long_side_px: int = 2048  # 待试验
    # 裁图清晰度倍数，暂定整页图的 2 倍（待试验）
    crop_scale_factor: float = 2.0  # 待试验
    # 照录要求放大的框最少占整页宽、高的比例：框是模型估的，太小就照这个放宽，宁可留大（待试验）
    zoom_min_side_ratio: float = field(default=0.15, kw_only=True)  # 待试验
    # 放插图四边各放宽整页宽、高的比例（待试验）
    figure_padding_ratio: float = 0.03  # 待试验
    # 复看放大图上下两张的重叠占页高的比例（待试验）
    review_zoom_overlap: float = 0.1  # 待试验

    def __post_init__(self) -> None:
        if self.page_image_long_side_px < 1:
            raise ValueError("page_image_long_side_px 必须 >= 1")
        if self.crop_scale_factor < 1.0:
            raise ValueError("crop_scale_factor 必须 >= 1")
        if not (0.0 < self.zoom_min_side_ratio <= 1.0):
            raise ValueError("zoom_min_side_ratio 必须在 (0, 1] 内")
        if not (0.0 <= self.figure_padding_ratio < 0.5):
            raise ValueError("figure_padding_ratio 必须在 [0, 0.5) 内")
        if not (0.0 <= self.review_zoom_overlap < 0.5):
            raise ValueError("review_zoom_overlap 必须在 [0, 0.5) 内")


DEFAULT_CONFIG: Final[FoundationConfig] = FoundationConfig()
DEFAULT_PAGE_IMAGE_CONFIG: Final[PageImageConfig] = PageImageConfig()
