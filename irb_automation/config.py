"""애플리케이션 설정.

모든 값은 환경변수로 덮어쓸 수 있다. 병원 폐쇄망(망분리) 환경을 가정하여
외부 의존성 없이 동작하도록 기본값을 잡았다.
"""
from __future__ import annotations

import os
import secrets
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def load_env_file(path: Path | None = None) -> bool:
    """로컬 실행용: 작업 디렉터리의 .env를 읽는다. 이미 설정된 환경변수는 덮어쓰지 않는다.

    Docker는 env_file로 주입하므로 영향이 없다.
    """
    if not _env_bool("IRB_LOAD_DOTENV", True):
        return False
    path = path or Path(os.environ.get("IRB_ENV_FILE", ".env"))
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return False
    for line in lines:
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key or key.startswith("#"):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return True


def _weak_secret(value: str) -> bool:
    """비워 둔 값은 약하지 않다(자동 생성 대상). 예시 값이거나 16자 미만이면 약한 키로 본다."""
    return bool(value) and (value.strip().lower().startswith("change-me") or len(value.strip()) < 16)


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


@dataclass
class Settings:
    mvp_mode: bool = field(default_factory=lambda: _env_bool("IRB_MVP_MODE", True))
    public_irb_enabled: bool = field(default_factory=lambda: _env_bool("IRB_PUBLIC_IRB_ENABLED", True))
    institution_name: str = field(
        default_factory=lambda: os.environ.get("IRB_INSTITUTION_NAME", "○○대학교병원")
    )
    irb_name: str = field(
        default_factory=lambda: os.environ.get("IRB_COMMITTEE_NAME", "○○대학교병원 기관생명윤리위원회")
    )
    data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("IRB_DATA_DIR", str(Path.cwd() / "data")))
    )
    database_url: str = ""
    # 비우면 IRB_SECRET_KEY, 그것도 없으면 무작위 생성(PostgreSQL 사용 시 DB에 보관해 재배포 후에도 유지)
    secret_key: str = ""
    # 가명처리용 HMAC 비밀키 (추가정보) - 반드시 별도 보관. 운영 시 환경변수로 주입.
    pseudonym_secret: str = field(
        default_factory=lambda: os.environ.get("IRB_PSEUDONYM_SECRET", "")
    )
    ruleset_path: Path = field(
        default_factory=lambda: Path(
            os.environ.get("IRB_RULESET_PATH", str(BASE_DIR / "rules" / "default_ruleset.yaml"))
        )
    )
    # 서류 품질 점검 기준(기관용 사본). 비우면 irb_automation/qc/criteria.yaml
    qc_criteria_path: str = field(default_factory=lambda: os.environ.get("IRB_QC_CRITERIA_PATH", ""))
    approval_validity_days: int = field(
        default_factory=lambda: _env_int("IRB_APPROVAL_VALIDITY_DAYS", 365)
    )
    expiry_notice_days: tuple[int, ...] = (60, 30, 7)
    reviewer_due_days: int = field(default_factory=lambda: _env_int("IRB_REVIEWER_DUE_DAYS", 14))
    max_upload_mb: int = field(default_factory=lambda: _env_int("IRB_MAX_UPLOAD_MB", 50))
    password_iterations: int = field(
        default_factory=lambda: _env_int("IRB_PASSWORD_ITERATIONS", 310_000)
    )
    session_https_only: bool = field(
        default_factory=lambda: _env_bool("IRB_SESSION_HTTPS_ONLY", False)
    )
    scheduler_interval_seconds: int = field(
        default_factory=lambda: _env_int("IRB_SCHEDULER_INTERVAL", 3600)
    )
    scheduler_enabled: bool = field(default_factory=lambda: _env_bool("IRB_SCHEDULER_ENABLED", True))

    # AI 기능 (선택). 기본 비활성화 - 외부 API 전송이므로 기관 승인 후 활성화한다.
    # IRB_AI_ENABLED 또는 (하위 호환) IRB_AI_REVIEW_ENABLED 로 켠다.
    ai_review_enabled: bool = field(
        default_factory=lambda: _env_bool("IRB_AI_ENABLED", False) or _env_bool("IRB_AI_REVIEW_ENABLED", False)
    )
    ai_model: str = field(default_factory=lambda: os.environ.get("IRB_AI_MODEL", "claude-opus-5-5"))

    ai_provider: str = field(
        default_factory=lambda: (os.environ.get("IRB_AI_PROVIDER") or "anthropic").strip().lower()
    )
    # 관리자 계정이 쓰는 유료 Claude 모델과 Anthropic API 키(CLAUDE_API_KEY 또는 ANTHROPIC_API_KEY)
    ai_admin_model: str = field(default_factory=lambda: os.environ.get("IRB_AI_ADMIN_MODEL", "claude-sonnet-5-5"))
    claude_api_key: str = field(
        default_factory=lambda: (os.environ.get("CLAUDE_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or "").strip(),
        repr=False,
    )
    # 서버 시작 시 기본 계정(guest, admin)을 확인하고 없으면 만든다.
    builtin_accounts: bool = field(default_factory=lambda: _env_bool("IRB_BUILTIN_ACCOUNTS", True))
    guest_password: str = field(default_factory=lambda: os.environ.get("IRB_GUEST_PASSWORD", "guest"), repr=False)
    admin_password: str = field(
        default_factory=lambda: os.environ.get("IRB_ADMIN_PASSWORD", "medilux_admin"), repr=False
    )
    super_admin_password: str = field(default_factory=lambda: os.environ.get("IRB_SUPER_ADMIN_PASSWORD", ""), repr=False)
    openrouter_api_key: str = field(
        default_factory=lambda: os.environ.get("OPENROUTER_API_KEY", "").strip(), repr=False
    )
    ai_ocr_max_pages: int = field(default_factory=lambda: _env_int("IRB_AI_OCR_MAX_PAGES", 20))
    # AI 호출 1회의 전체 제한 시간(초). 넘기면 규칙 기반 결과만으로 계속한다.
    ai_timeout_seconds: int = field(default_factory=lambda: _env_int("IRB_AI_TIMEOUT", 420))

    # 테스트 전용: 값이 있으면 로그인 화면 없이 해당 아이디로 자동 로그인(운영에서는 비워 둘 것)
    auto_login_user: str = field(default_factory=lambda: os.environ.get("IRB_AUTO_LOGIN_USER", "").strip())

    # 문서 자동화 파이프라인
    # 업로드 시 자동 실행(로컬 단계는 항상, AI 단계는 AI 활성 시에만)
    ai_pipeline_auto: bool = field(default_factory=lambda: _env_bool("IRB_AI_PIPELINE_AUTO", True))
    # AI로 원본 파일(PDF·이미지)을 보낼 수 있는 서류 종류. 환자 자료가 들어가지 않는 서류만 허용한다.
    ai_doc_types_allowed: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            t.strip()
            for t in os.environ.get("IRB_AI_DOC_TYPES_ALLOWED", "protocol,application,crf,deid_plan").split(",")
            if t.strip()
        )
    )
    # LibreOffice 실행 파일(문서 → PDF 변환). 미지정 시 PATH에서 자동 탐지
    soffice_path: str = field(
        default_factory=lambda: os.environ.get("IRB_SOFFICE_PATH")
        or shutil.which("soffice")
        or shutil.which("libreoffice")
        or ""
    )
    # 파이프라인을 요청 스레드에서 동기 실행(테스트·디버그용)
    pipeline_sync: bool = field(default_factory=lambda: _env_bool("IRB_PIPELINE_SYNC", False))

    # 환경변수나 생성자로 받지 않고 이 프로세스에서 만든 비밀값 이름(DB 보관 대상)
    generated_secrets: set[str] = field(default_factory=set, repr=False)

    @property
    def ai_enabled(self) -> bool:
        return self.ai_review_enabled

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def __post_init__(self) -> None:
        if not self.database_url:
            self.database_url = resolve_database_url(self.data_dir)
        self.database_url = normalize_database_url(self.database_url)
        if not self.secret_key:
            self.secret_key = os.environ.get("IRB_SECRET_KEY", "")
        # .env.example의 자리표시자(change-me…)나 너무 짧은 키는 세션 위조에 쓰일 수 있으므로 무시하고 새로 만든다.
        if _weak_secret(self.secret_key):
            self.secret_key = ""
        if _weak_secret(self.pseudonym_secret):
            self.pseudonym_secret = ""
        if not self.secret_key:
            self.secret_key = secrets.token_hex(32)
            self.generated_secrets.add("secret_key")
        if not self.pseudonym_secret:
            self.generated_secrets.add("pseudonym_secret")
        if not self.pseudonym_secret and not self.is_sqlite:
            # 서버 디스크는 재배포 때 초기화되므로 키 파일을 새로 만들지 않는다. 앱 시작 시 DB에 보관된 값을
            # 불러오고, DB에 없으면 기존 키 파일(로컬에서 옮겨 온 경우) 또는 새 값을 DB에 저장한다.
            key_file = self.data_dir / "keys" / "pseudonym.key"
            self.pseudonym_secret = key_file.read_text().strip() if key_file.is_file() else secrets.token_hex(32)
        if not self.pseudonym_secret:
            # 개발 환경용: 데이터 디렉터리에 키를 생성해 둔다(운영에서는 HSM/별도 서버 보관 권장).
            key_file = self.data_dir / "keys" / "pseudonym.key"
            if key_file.exists():
                self.pseudonym_secret = key_file.read_text().strip()
            else:
                key_file.parent.mkdir(parents=True, exist_ok=True)
                self.pseudonym_secret = secrets.token_hex(32)
                key_file.write_text(self.pseudonym_secret)
                os.chmod(key_file, 0o600)

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def deid_dir(self) -> Path:
        return self.data_dir / "deid"

    @property
    def pipeline_dir(self) -> Path:
        """문서 자동화 파이프라인 작업 파일(가져오기 원본, 변환 결과)."""
        return self.data_dir / "pipeline"

    @property
    def mapping_dir(self) -> Path:
        """추가정보(매핑테이블) 저장소 - 가명정보와 분리 보관 (개인정보보호법 제28조의4)."""
        return self.data_dir / "keys" / "mappings"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.upload_dir, self.deid_dir, self.mapping_dir, self.pipeline_dir):
            path.mkdir(parents=True, exist_ok=True)


def resolve_database_url(data_dir: Path) -> str:
    """IRB_DATABASE_URL > DATABASE_URL > POSTGRES_URL(Vercel·Neon 연동 변수) > 로컬 SQLite."""
    for name in ("IRB_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return f"sqlite:///{data_dir / 'irb.db'}"


def normalize_database_url(url: str) -> str:
    """postgres://, postgresql:// 를 SQLAlchemy psycopg(v3) 드라이버 주소로 바꾼다."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        if "pytest" not in sys.modules:
            load_env_file()
        _settings = Settings()
        _settings.ensure_dirs()
    return _settings


def override_settings(settings: Settings) -> Settings:
    """테스트 등에서 설정을 교체할 때 사용."""
    global _settings
    _settings = settings
    settings.ensure_dirs()
    return settings
