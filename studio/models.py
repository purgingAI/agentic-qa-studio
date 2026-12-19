"""Database schema for OpenWallet Test Studio.

Design notes
------------
**What lives in MySQL and what stays on disk.** Everything structured lives here: test case
metadata, every run, every test result inside a run, every step, and app settings. Two
things deliberately do not:

* ``test_*.py`` -- the generated test code. pytest collects tests from the *filesystem*;
  it cannot import a test out of a database row. The code has to be on disk for the runner
  to work at all. The DB row carries the folder and filename so the two stay linked.
* ``report.html`` -- a rendered artefact, regenerated from the data at any time.

**Snapshots vs foreign keys.** ``run_tests`` holds a foreign key to ``test_cases`` *and*
copies the name, module, description and prompt as they were at the moment of the run.
That looks redundant but is deliberate: run history must stay truthful. If you rename a
test case next month, last month's report should still say what it said then, and deleting
a test case must not erase the history of it having run.

**Ordered text lists as JSON.** ``preconditions`` and ``expected`` are ordered lists that
are only ever displayed as a block, never filtered or joined on. A child table would add
two joins and an ordering column to buy nothing. Tags are different -- you genuinely want
to query "all smoke tests" -- so those get a real indexed table.

**Timestamps** are ``DATETIME(6)`` in UTC. Test runs are timed to the millisecond and
compared across machines, so second precision and local time are both wrong here.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import JSON, LONGBLOB, LONGTEXT, MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


#: Millisecond-precision timestamps. Plain DATETIME in MySQL truncates to whole seconds,
#: which is useless for runs measured in fractions of a second. ``with_variant`` keeps the
#: model portable: MySQL gets DATETIME(6), anything else gets a standard DateTime.
DT6 = DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    """All tables get InnoDB + utf8mb4.

    utf8mb4 rather than utf8 because MySQL's "utf8" is a three-byte subset that cannot
    store emoji or many symbols -- and prompts, test names and error messages are free text
    written by humans.
    """

    __table_args__ = {
        "mysql_engine": "InnoDB",
        "mysql_charset": "utf8mb4",
        "mysql_collate": "utf8mb4_unicode_ci",
    }


# --------------------------------------------------------------------- test cases


class TestCase(Base):
    __tablename__ = "test_cases"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    #: Human identifier, e.g. "TC_004". Unique so the UI can address a case by it.
    tc_id: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The folder under tests/ holding this case's code. The link between DB and disk.
    folder: Mapped[str] = mapped_column(String(255), nullable=False)
    code_filename: Mapped[str | None] = mapped_column(String(255))

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(MEDIUMTEXT)
    prompt: Mapped[str | None] = mapped_column(MEDIUMTEXT)

    module: Mapped[str] = mapped_column(String(64), nullable=False, default="Cross-cutting")
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P2")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")

    author: Mapped[str | None] = mapped_column(String(128))
    requirement: Mapped[str | None] = mapped_column(String(64))

    preconditions: Mapped[list | None] = mapped_column(JSON)
    expected: Mapped[list | None] = mapped_column(JSON)

    created_at: Mapped[datetime] = mapped_column(DT6, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DT6, default=utcnow, onupdate=utcnow, nullable=False
    )
    #: When this case last executed. Kept separate from updated_at so "when did I last edit
    #: this" and "when did it last run" are answerable independently.
    last_run_at: Mapped[datetime | None] = mapped_column(DT6)
    last_outcome: Mapped[str | None] = mapped_column(String(16))

    tags: Mapped[list["TestCaseTag"]] = relationship(
        back_populates="test_case", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        UniqueConstraint("tc_id", name="uq_test_cases_tc_id"),
        UniqueConstraint("folder", name="uq_test_cases_folder"),
        # The list view filters by module, priority and status, and sorts by tc_id.
        Index("ix_test_cases_module_priority", "module", "priority"),
        Index("ix_test_cases_status", "status"),
        Index("ix_test_cases_updated_at", "updated_at"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
         "mysql_collate": "utf8mb4_unicode_ci"},
    )


class TestCaseTag(Base):
    """Tags get their own indexed table because they are genuinely queried."""

    __tablename__ = "test_case_tags"

    test_case_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("test_cases.id", ondelete="CASCADE"), primary_key=True
    )
    tag: Mapped[str] = mapped_column(String(64), primary_key=True)

    test_case: Mapped[TestCase] = relationship(back_populates="tags")

    __table_args__ = (
        Index("ix_test_case_tags_tag", "tag"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
         "mysql_collate": "utf8mb4_unicode_ci"},
    )


# --------------------------------------------------------------------------- runs


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, default="studio")

    started_at: Mapped[datetime] = mapped_column(DT6, nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DT6)
    duration_s: Mapped[float | None] = mapped_column(Numeric(12, 3))
    exit_code: Mapped[int | None] = mapped_column(Integer)

    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    errored: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pass_rate: Mapped[float] = mapped_column(Numeric(5, 2), default=0, nullable=False)

    # Environment captured at run time, so an old report still explains itself.
    env_name: Mapped[str | None] = mapped_column(String(32))
    base_url: Mapped[str | None] = mapped_column(String(512))
    api_url: Mapped[str | None] = mapped_column(String(512))
    browser: Mapped[str | None] = mapped_column(String(64))
    headless: Mapped[bool | None] = mapped_column(Boolean)
    slow_mo_ms: Mapped[int | None] = mapped_column(Integer)
    python_version: Mapped[str | None] = mapped_column(String(32))
    platform: Mapped[str | None] = mapped_column(String(255))
    machine: Mapped[str | None] = mapped_column(String(128))

    command: Mapped[str | None] = mapped_column(Text)
    report_dir: Mapped[str | None] = mapped_column(String(512))

    tests: Mapped[list["RunTest"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("run_id", name="uq_runs_run_id"),
        # The reports list is "most recent first", which is this index read backwards.
        Index("ix_runs_started_at", "started_at"),
        Index("ix_runs_status_started", "status", "started_at"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
         "mysql_collate": "utf8mb4_unicode_ci"},
    )


class RunTest(Base):
    """One test case's result inside one run."""

    __tablename__ = "run_tests"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    #: SET NULL, not CASCADE: deleting a test case must not erase the history of it running.
    test_case_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("test_cases.id", ondelete="SET NULL")
    )

    # Snapshot of the case as it was when this run executed.
    tc_id: Mapped[str | None] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(255))
    module: Mapped[str | None] = mapped_column(String(64))
    priority: Mapped[str | None] = mapped_column(String(8))
    description: Mapped[str | None] = mapped_column(MEDIUMTEXT)
    prompt: Mapped[str | None] = mapped_column(MEDIUMTEXT)
    requirement: Mapped[str | None] = mapped_column(String(64))
    preconditions: Mapped[list | None] = mapped_column(JSON)
    expected: Mapped[list | None] = mapped_column(JSON)

    nodeid: Mapped[str] = mapped_column(String(512), nullable=False)
    folder: Mapped[str | None] = mapped_column(String(255))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    duration_s: Mapped[float | None] = mapped_column(Numeric(12, 3))
    error: Mapped[str | None] = mapped_column(LONGTEXT)
    console_errors: Mapped[list | None] = mapped_column(JSON)
    logs: Mapped[list | None] = mapped_column(JSON)

    run: Mapped[Run] = relationship(back_populates="tests")
    steps: Mapped[list["RunStep"]] = relationship(
        back_populates="run_test", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # nodeid is unique within a run; this also makes ingest idempotent.
        UniqueConstraint("run_pk", "nodeid", name="uq_run_tests_run_nodeid"),
        # "show me every result for TC_004 over time" -- the trend query.
        Index("ix_run_tests_tcid_outcome", "tc_id", "outcome"),
        Index("ix_run_tests_module", "module"),
        Index("ix_run_tests_case", "test_case_id"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
         "mysql_collate": "utf8mb4_unicode_ci"},
    )


class RunStep(Base):
    """One ``with step(...)`` block, with its evidence."""

    __tablename__ = "run_steps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_test_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("run_tests.id", ondelete="CASCADE"), nullable=False
    )

    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="passed")
    duration_s: Mapped[float | None] = mapped_column(Numeric(12, 3))
    url: Mapped[str | None] = mapped_column(String(1024))
    detail: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(LONGTEXT)

    #: The screenshot as raw bytes, not the base64 text. Decoding on the way in saves
    #: about a third of the storage, and the report re-encodes on the way out.
    screenshot: Mapped[bytes | None] = mapped_column(LONGBLOB)
    screenshot_mime: Mapped[str | None] = mapped_column(String(32))

    run_test: Mapped[RunTest] = relationship(back_populates="steps")

    __table_args__ = (
        UniqueConstraint("run_test_id", "idx", name="uq_run_steps_test_idx"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4",
         "mysql_collate": "utf8mb4_unicode_ci"},
    )


# ----------------------------------------------------------------------- settings


class AppSetting(Base):
    """Small key/value store for anything else the app needs to remember.

    Used for bookkeeping such as "the one-time filesystem import has already happened",
    which is exactly the kind of fact that must survive a restart.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DT6, default=utcnow, onupdate=utcnow, nullable=False
    )
