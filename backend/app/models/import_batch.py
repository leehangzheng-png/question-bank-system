"""Durable batch-import ledger; per-file outcomes are facts, not scratch state.

设计要点：
  * 两张表都是**台账**而非队列：批次重启后必须能读出上一进程写到哪一份、每份的结论，
    因此状态、原因码与计数全部落列，不依赖内存。
  * `import_batch_items` 不建到 `questions` 的外键，题目数走计数字段。删除题目时
    台账必须继续存在并可解释（否则历史批次会被级联破坏或悬挂）。
  * `subject_id` 是批次创建时的目标科目快照，同样不建外键：科目被改名或删除不应
    让历史台账失效，但它必须能回答"当时投给了哪个科目"。
  * `sha256` 是断点续跑的键：`(sha256, status)` 索引用于跨批次查"这份原件是否
    已在别的批次成功入库且未变"。
"""
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer,
    JSON, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ImportBatch(Base):
    __tablename__ = 'import_batches'
    __table_args__ = (
        UniqueConstraint('user_id', 'request_id', name='uq_import_batch_user_request'),
        CheckConstraint(
            "status IN ('queued','running','cancelling','completed','failed','cancelled')",
            name='ck_import_batch_status'),
        CheckConstraint(
            "source_version_policy IN ('analysis_only','paper_only','pair_merge')",
            name='ck_import_batch_policy'),
        CheckConstraint(
            'total_items >= 0 AND succeeded_items >= 0 AND skipped_items >= 0 AND failed_items >= 0 '
            'AND succeeded_items + skipped_items + failed_items <= total_items',
            name='ck_import_batch_counts'),
        Index('ix_import_batch_queue', 'status', 'created_at', 'id'),
        Index('ix_import_batch_owner', 'user_id', 'created_at', 'id'),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    request_id: Mapped[str] = mapped_column(String(32), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='queued')
    corpus_root: Mapped[str] = mapped_column(String(500), nullable=False)
    source_version_policy: Mapped[str] = mapped_column(String(16), nullable=False,
                                                       default='analysis_only')
    dedup_scope: Mapped[str] = mapped_column(String(8), nullable=False, default='global')
    duplicate_policy: Mapped[str] = mapped_column(String(8), nullable=False, default='skip')
    subject_id: Mapped[int] = mapped_column(Integer, nullable=False)
    tag_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    succeeded_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_expected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_imported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    budget_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    runtime_generation: Mapped[str] = mapped_column(String(32), nullable=False)
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    auto_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 科目路由表：{"路径前缀": subject_id}，按 rel_path 做最长前缀匹配。
    # 空表就是旧行为（整批进 subject_id 一个科目）。见 c4e6a8b0d2f4。
    subject_map: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict,
                                                        server_default='{}')
    # 是否把「答案未知」的行也送进审核/入库（落 answer_status=unknown 的待补题）。
    # 默认 False = P3 语义：答案未知只进台账的待补清单、不入库。见 d5f7a9c1e3b2。
    import_unknown_answers: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default='0')


class ImportBatchItem(Base):
    __tablename__ = 'import_batch_items'
    __table_args__ = (
        UniqueConstraint('batch_id', 'ordinal', name='uq_import_batch_item_ordinal'),
        CheckConstraint(
            "status IN ('pending','running','imported','skipped','failed')",
            name='ck_import_batch_item_status'),
        CheckConstraint(
            "policy_decision IS NULL OR policy_decision IN "
            "('include','skip_version','pair_target','skip_container','duplicate_bytes')",
            name='ck_import_batch_item_decision'),
        CheckConstraint('ordinal > 0', name='ck_import_batch_item_ordinal_positive'),
        Index('ix_import_batch_item_queue', 'batch_id', 'status', 'ordinal'),
        Index('ix_import_batch_item_sha', 'sha256', 'status'),
        # 同一批次里允许两份逐字节相同的原件各占一行（副本要被看见，不能被唯一键炸掉），
        # 因此这里只是普通索引；续跑判定按 sha256 反查 ImportRecord，不依赖唯一键。
        Index('ix_import_batch_item_digest', 'batch_id', 'sha256'),
    )

    batch_id: Mapped[str] = mapped_column(
        ForeignKey('import_batches.id', ondelete='CASCADE'), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    rel_path: Mapped[str] = mapped_column(String(500), nullable=False)
    abs_path: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    container: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default='pending')
    skip_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 24 装不下 pair_merge_not_implemented（26 字符）：SQLite 忽略长度，
    # 但本项目按「SQLite 开发 / MySQL 部署」口径验收，宽度必须真实够用。
    skip_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    policy_decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    paired_with: Mapped[str | None] = mapped_column(String(500), nullable=True)
    preview_questions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    imported_questions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_questions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unknown_answer_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    blocked_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    numbering_markers: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    split_blocks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    elapsed_sec: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    import_record_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    backup_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    row_skip_codes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False,
                                                    default=dict)
    error_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 该件实际归入的科目（由批次 subject_map 在创建时算出并落台账）。
    # 落下来而不是每次现算：续跑与报告要能复现「当初进了哪个科目」，
    # 映射表后来改了也不该改写历史。NULL = 沿用批次默认科目（或该件根本没执行）。
    subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
