"""Central configuration, driven entirely by environment variables.

Everything the framework needs to know about *where* it is running and *how* it should
behave lives here. Nothing else in the codebase reads os.environ directly -- that keeps
configuration in one place and makes it obvious what can be tuned.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

#: Which names were set in the REAL environment, captured before .env is read.
#:
#: The distinction matters because the two are not equally authoritative. A pipeline passes
#: configuration through the environment; .env is a file on somebody's machine describing
#: how they like to work. Keeping them apart is what lets a build ignore "show me a window"
#: without ignoring "here is the portal to test".
_REAL_ENV = frozenset(os.environ)

load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


#: The variables every major CI system sets. Checked so a pipeline behaves correctly
#: without anyone having to remember to configure it: a run that needs a visible browser on
#: a machine that has no display fails in a way that looks like the product.
_CI_VARIABLES = (
    "CI", "CONTINUOUS_INTEGRATION", "BUILD_ID", "BUILD_NUMBER",
    "GITHUB_ACTIONS", "GITLAB_CI", "JENKINS_URL", "TF_BUILD",
    "TEAMCITY_VERSION", "BITBUCKET_BUILD_NUMBER", "AZURE_HTTP_USER_AGENT",
)


def _operator_default(name: str, desk: str, build: str) -> str:
    """Resolve a setting that describes the OPERATOR rather than the target.

    Precedence, highest first:

      1. the real environment, because that is how a pipeline configures a run
      2. .env, but only at a desk -- a build has no operator for it to describe
      3. the default for wherever this is running

    Settings about the TARGET (base_url, credentials) do not go through this: those are
    equally true in a build, so .env is welcome to supply them.
    """
    if name in _REAL_ENV:
        return os.environ[name]
    if _pipeline():
        return build
    return os.getenv(name, desk)


def _pipeline() -> bool:
    """Whether this process is a build rather than somebody at a desk.

    P10_MODE wins if it is set, so a pipeline can be forced either way -- useful for
    reproducing a build failure locally, which is otherwise the one thing CI detection
    makes harder.
    """
    declared = os.getenv("P10_MODE", "").strip().lower()
    if declared in ("pipeline", "ci"):
        return True
    if declared in ("studio", "desk", "local"):
        return False
    return any(os.getenv(name) for name in _CI_VARIABLES)


@dataclass(frozen=True)
class Settings:
    # --- Target application -------------------------------------------------
    base_url: str = os.getenv("P10_BASE_URL", "https://uatmerchant.example.com").rstrip("/")
    api_url: str = os.getenv("P10_API_URL", "https://api.example.com").rstrip("/")
    env_name: str = os.getenv("P10_ENV", "UAT")

    # --- Credentials --------------------------------------------------------
    #: The merchant Admin, who can do everything. Every test ran as this account until
    #: role-scoped stories arrived, and most still should.
    username: str = os.getenv("P10_USER", "")
    password: str = os.getenv("P10_PASS", "")

    # --- Where this run is happening ----------------------------------------
    #: True in a build, False at a desk. Everything below that differs between the two
    #: reads this rather than being configured twice.
    pipeline: bool = _pipeline()

    # --- Browser ------------------------------------------------------------
    browser: str = os.getenv("P10_BROWSER", "chrome").lower()
    #: Headless by default in a pipeline, because a build agent has no display and a run
    #: that asks for a window there fails in a way that reads like the product being
    #: broken. P10_HEADLESS still overrides, in either direction.
    headless: bool = _operator_default("P10_HEADLESS", "false", "true").strip().lower() in (
        "1", "true", "yes", "on")
    #: How watchable a run should be. "fast" for CI, "normal" for everyday work,
    #: "presentation" when someone is watching over your shoulder.
    #:
    #: Pace is not decoration. A suite that finishes in four minutes is unreadable while it
    #: runs -- steps flash past before a viewer can tell what the test is doing, which
    #: makes it impossible to demo and hard to debug by eye.
    pace: str = _operator_default("P10_PACE", "normal", "fast").strip().lower()
    slow_mo_ms: int = int(_operator_default("P10_SLOW_MO", "250", "0") or 0)
    timeout: int = _int("P10_TIMEOUT", 30)
    window: str = os.getenv("P10_WINDOW", "1920,1080")

    # --- Paths --------------------------------------------------------------
    root: Path = ROOT
    tests_dir: Path = ROOT / "tests"
    reports_dir: Path = ROOT / "reports"
    downloads_dir: Path = ROOT / "downloads"

    # --- Test Studio web app ------------------------------------------------
    # These are read here, not with a bare os.getenv() at the call site. main() used to
    # read the environment before .env had ever been loaded, so the file was silently
    # ignored and the hardcoded fallback always won.
    studio_host: str = os.getenv("STUDIO_HOST", "127.0.0.1")
    studio_port: int = _int("STUDIO_PORT", 8012)

    # --- MySQL --------------------------------------------------------------
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = _int("DB_PORT", 3306)
    db_user: str = os.getenv("DB_USER", "root")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_name: str = os.getenv("DB_NAME", "openwallet_test_studio")
    db_charset: str = os.getenv("DB_CHARSET", "utf8mb4")

    #: Connection pool. 20 persistent connections as requested, plus a small overflow so a
    #: brief burst queues rather than erroring. pool_pre_ping costs one tiny round trip per
    #: checkout and removes the classic "MySQL server has gone away" after an idle period.
    db_pool_size: int = _int("DB_POOL_SIZE", 20)
    db_max_overflow: int = _int("DB_MAX_OVERFLOW", 10)
    db_pool_recycle: int = _int("DB_POOL_RECYCLE", 3600)
    db_pool_timeout: int = _int("DB_POOL_TIMEOUT", 30)
    db_echo: bool = _bool("DB_ECHO", False)

    # --- Derived ------------------------------------------------------------
    #: Per-pace timings: the pause after each action, and the pause the *step* holds so a
    #: viewer can read its caption before anything moves.
    #:
    #: The step pause is what actually makes a run followable. Slowing every individual
    #: action instead just makes the same blur take longer -- the eye needs a beat at the
    #: boundary between one intent and the next, not treacle throughout.
    PACES = {
        "fast":         {"action_ms": 0,   "step_ms": 0},
        "normal":       {"action_ms": 250, "step_ms": 0},
        "presentation": {"action_ms": 450, "step_ms": 1200},
    }

    @property
    def pace_settings(self) -> dict:
        return self.PACES.get(self.pace, self.PACES["normal"])

    @property
    def step_pause_ms(self) -> int:
        return self.pace_settings["step_ms"]

    @property
    def action_pause_ms(self) -> int:
        """The pause after each action.

        A pace chosen for THIS run wins over the ambient default. ``.env`` carries
        ``P10_SLOW_MO=250`` as the standing preference, so reading that first would mean a
        run explicitly launched at "fast" still paused 250ms after every single action --
        the setting would appear to do nothing. ``P10_PACE`` is only ever set deliberately,
        by the Studio or on the command line, so when it is present it decides.
        """
        if os.getenv("P10_PACE"):
            return self.pace_settings["action_ms"]
        return self.slow_mo_ms

    @property
    def login_url(self) -> str:
        return f"{self.base_url}/#/auth/login"

    #: Accounts for roles other than Admin, read from .env by name. Empty when not
    #: configured, and a test that needs one skips with that reason rather than failing.
    #:
    #: The portal allows one session per USER, so signing in as a Store Manager leaves the
    #: Admin's session alone -- they are different users. Two tests using the SAME role at
    #: once would fight, which is why the suite runs serially.
    ROLE_ACCOUNTS = {
        "sub_admin": ("P10_SUBADMIN_USER", "P10_SUBADMIN_PASS"),
        "sub_admin_2": ("P10_SUBADMIN2_USER", "P10_SUBADMIN2_PASS"),
        "sub_admin_3": ("P10_SUBADMIN3_USER", "P10_SUBADMIN3_PASS"),
        "store_manager": ("P10_STOREMGR_USER", "P10_STOREMGR_PASS"),
        "store_manager_2": ("P10_STOREMGR2_USER", "P10_STOREMGR2_PASS"),
        # Not a role within a merchant at all: a partner is a different KIND of account
        # that signs in at the same URL through the same form and lands on a different
        # dashboard. It lives here because the mechanism is identical -- its own context,
        # its own user, and therefore no effect on the merchant's single session -- and
        # because a second mechanism for "sign in as somebody else" would be one too many.
        "partner": ("P10_PARTNER_USER", "P10_PARTNER_PASS"),
    }

    def account_for(self, role: str) -> tuple[str, str]:
        """The username and password for a role, or ("", "") when not configured."""
        keys = self.ROLE_ACCOUNTS.get(role)
        if not keys:
            raise ValueError(
                f"Unknown role {role!r}. Configured roles: "
                f"{sorted(self.ROLE_ACCOUNTS)}"
            )
        return os.getenv(keys[0], ""), os.getenv(keys[1], "")

    def has_account_for(self, role: str) -> bool:
        user, password = self.account_for(role)
        return bool(user and password)

    def configured_roles(self) -> list[str]:
        """Which roles this machine can actually sign in as."""
        return [r for r in self.ROLE_ACCOUNTS if self.has_account_for(r)]

    @property
    def otp(self) -> str:
        """The one-time code these UAT accounts share, if the portal asks for one."""
        return os.getenv("P10_OTP", "")

    def route(self, hash_route: str) -> str:
        return f"{self.base_url}/#{'/' + hash_route.lstrip('/')}"

    @property
    def window_size(self) -> tuple[int, int]:
        try:
            w, h = self.window.split(",")
            return int(w), int(h)
        except ValueError:
            return 1920, 1080

    # --- Database URLs ------------------------------------------------------

    @property
    def db_url(self) -> str:
        """SQLAlchemy URL for the application schema."""
        from urllib.parse import quote_plus

        auth = self.db_user
        if self.db_password:
            auth += f":{quote_plus(self.db_password)}"
        return (
            f"mysql+pymysql://{auth}@{self.db_host}:{self.db_port}"
            f"/{self.db_name}?charset={self.db_charset}"
        )

    @property
    def db_server_url(self) -> str:
        """Same server, no schema selected.

        Needed for bootstrapping: you cannot connect *to* a database in order to create it,
        so the very first connection has to be to the server itself.
        """
        from urllib.parse import quote_plus

        auth = self.db_user
        if self.db_password:
            auth += f":{quote_plus(self.db_password)}"
        return (
            f"mysql+pymysql://{auth}@{self.db_host}:{self.db_port}"
            f"/?charset={self.db_charset}"
        )

    def require_credentials(self) -> None:
        """Fail fast and clearly, rather than mid-test with a confusing UI error."""
        if not self.username or not self.password:
            raise RuntimeError(
                "P10_USER / P10_PASS are not set.\n"
                f"Copy .env.example to .env (at {ROOT / '.env'}) and fill in the credentials."
            )


settings = Settings()
