"""実行時設定。環境変数 ``MONITOR_*`` または ``.env`` で与える。

DB 接続情報やポートなど「環境ごとに変わる値」をここに集約し、宣言的設定
(:class:`~monitor_app.settings.declarative.MonitorConfig`)から切り離す。
これにより DB パスワードを ``config.py`` に直書きせずに済む。
"""

from __future__ import annotations

import difflib
import json
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .envfile import read_env_file

#: 設定の環境変数の接頭辞(``MONITOR_PORT`` は ``port``)。
ENV_PREFIX = "MONITOR_"
#: 既定で読む .env(作業フォルダからの相対パス)。
ENV_FILE = ".env"
#: SQLite の PRAGMA journal_mode に指定できる値。
SQLITE_JOURNAL_MODES = ("wal", "delete", "truncate", "persist", "memory", "off")
#: SQLite の PRAGMA synchronous に指定できる値。
SQLITE_SYNCHRONOUS_MODES = ("off", "normal", "full", "extra")
#: ログのレベルに指定できる値(大文字・小文字は問わない。詳しい順に debug・trace まで)。
LOG_LEVELS = ("critical", "error", "warning", "info", "debug", "trace")
#: 従来どおり受け付ける Python の logging の別名(warning・critical・trace と同じ)。
_LOG_LEVEL_ALIASES = ("warn", "fatal", "notset")

#: AppSettings のフィールド以外で monitor-app が読む変数。
#: - MONITOR_CONFIG_PATH … app_factory が読む config.py の場所(runserver が設定する)
#: - MONITOR_DEBUG … CLI のエラーでトレースバックを表示する
EXTRA_ENV_KEYS = frozenset({"MONITOR_CONFIG_PATH", "MONITOR_DEBUG"})
#: この接頭辞で始まる変数は未知として扱わない(テスト用の DB 接続先など)。
EXTRA_ENV_PREFIXES = ("MONITOR_TEST_",)
#: monitor-app は読まないが、このリポジトリの git フック(.pre-commit-config.yaml)が読む
#: 変数。開発の手順(README)でシェルに export するため、未知として扱わない。ただし
#: 設定の綴りの誤りに見える名前(正しい変数名の候補がある名前)は知らせる。
#: - MONITOR_ALLOWED_EMAILS … scripts/check_commit_identity.py が許可するメールアドレス
#: - MONITOR_AI_TRACE_EXTRA … scripts/check_ai_traces.py が追加で探すツールの名前
GIT_HOOK_ENV_KEYS = frozenset({"MONITOR_ALLOWED_EMAILS", "MONITOR_AI_TRACE_EXTRA"})
#: 認証に関わる設定(変数名 → AppSettings のフィールド名)。綴りを誤ると認証が無効の
#: まま起動するため、check はエラーとして扱う。
_AUTH_ENV_KEYS = {
    "MONITOR_API_KEY": "api_key",
    "MONITOR_PROTECT_READS": "protect_reads",
    "MONITOR_ADMIN_KEY": "admin_key",
}
#: ``MONITOR_`` で始まらないキーを「綴りの誤り」とみなす類似度(.env のみ対象)。
_NEAR_MISS_CUTOFF = 0.85
#: 未知の ``MONITOR_*`` の綴りの誤りとみなす類似度。共通の接頭辞 ``MONITOR_`` を除いた
#: 名前どうしで比べる(接頭辞まで比べると、MONITOR_NAME → MONITOR_API_KEY のように
#: 無関係な変数にも提案してしまうため)。
_SUFFIX_CUTOFF = 0.7
#: 似ていないがよく使われる別名(接頭辞を除いた名前 → 正しい変数名)。
_ENV_ALIASES = {
    "DB_URL": "MONITOR_DATABASE_URL",
    "DB": "MONITOR_DATABASE_URL",
    "DATABASE": "MONITOR_DATABASE_URL",
}


class AppSettings(BaseModel):
    """実行時設定。引数、環境変数、``.env``、既定値の順に優先する。

    環境変数の名前は大文字・小文字を問わない。``_env_file`` は読む .env(複数なら
    後ろのファイルが優先。None なら読まない)。
    """

    # 値にはパスワードを含む URL もあるので、エラーの文に入れない。残りの 2 つは、継承した
    # クラスのため(書き直した既定値も確かめる。どの型の欄も足せる)。
    model_config = ConfigDict(
        hide_input_in_errors=True, validate_default=True, arbitrary_types_allowed=True
    )

    def __init__(
        self,
        *,
        _env_file: str | os.PathLike | Iterable[str | os.PathLike] | None = ENV_FILE,
        **values: object,
    ) -> None:
        for name in values:
            if name.startswith("_"):
                raise TypeError(f"AppSettings に {name} という引数はありません")
        # 継承したクラスに書いてあっても効かないもの(どれも、pydantic-settings では使えた)。
        # 黙って読み飛ばすと、API キーが無いまま動く
        options = self.model_config.keys() - ConfigDict.__annotations__.keys()
        if self.model_config.get("extra", "ignore") != "ignore":
            options.add("extra")  # .env の知らない名前には効かない
        unused = [f"model_config の {option}" for option in sorted(options)]
        fields = type(self).model_fields.values()
        if any(field.alias or field.validation_alias for field in fields):
            unused.append("項目の別名(alias)")
        if hasattr(type(self), "settings_customise_sources"):
            unused.append("settings_customise_sources")
        if unused:
            raise TypeError(
                f"AppSettings を継承したクラスで、{'、'.join(unused)} は使えません。"
                "MONITOR_ で始まる環境変数と .env のほかから読む値は、引数で渡します"
                "(.env の場所は _env_file)"
            )
        if _env_file is None:
            _env_file = ()
        elif isinstance(_env_file, (str, os.PathLike)):
            _env_file = (_env_file,)
        found: dict[str, str | None] = {}
        for path in _env_file:
            path = Path(path).expanduser()
            # 秘密の値を渡すツールには、.env を名前付きパイプで作るものがある
            if path.is_file() or path.is_fifo():
                found |= {k.lower(): v for k, v in read_env_file(path).items()}
        found |= {k.lower(): v for k, v in os.environ.items()}
        for name in type(self).model_fields:
            value = found.get(f"{ENV_PREFIX}{name}".lower())
            if value is not None:
                values.setdefault(name, value)
        super().__init__(**values)

    #: SQLAlchemy 接続 URL。例:
    #:   sqlite:///instances/database.db
    #:   mysql+pymysql://user:pass@localhost:3306/monitor_app
    #:   postgresql+pg8000://user:pass@localhost:5432/monitor_app
    database_url: str = "sqlite:///instances/database.db"

    # --- SQLite のチューニング(ファイル DB のみ。MySQL/PostgreSQL には効かない)---
    #: ジャーナルモード。wal は読み取りと書き込みが互いを待たず、書き込みごとの
    #: fsync も大幅に減る。ネットワーク共有(SMB/NFS)上の DB では delete を指定する。
    sqlite_journal_mode: str = "wal"
    #: 同期モード。wal + normal は電源断で直近のコミットが失われ得るが DB は壊れない。
    #: 厳密な永続性が必要なら full。
    sqlite_synchronous: str = "normal"
    #: ロック待ちの上限(ミリ秒)。
    sqlite_busy_timeout_ms: int = 5000
    #: サーバー DB(MySQL/PostgreSQL)に接続できるまで起動時に待つ最大秒数。
    #: OS の起動時など、DB サーバーと同時に起動してアプリが先に接続しにいく場合に
    #: 備える。0 で待たない。
    db_wait_timeout: float = 15.0

    host: str = "127.0.0.1"
    port: int = 9990

    #: 設定されている場合のみ API キー認証が有効になる。
    api_key: str | None = None
    #: True なら読み取り系エンドポイントも API キーで保護する。
    protect_reads: bool = False
    #: 管理の機能(画面での設定の編集・CSV のアップロード)の鍵。設定すると、管理の
    #: 機能はこの鍵でだけ使える(API キーを渡した作業者・閲覧者は設定を変えられない)。
    #: 未設定なら API キーで使える(API キーも無ければ、この PC からだけ使える)。
    admin_key: str | None = None

    #: CORS を許可するオリジン。空ならクロスオリジンを許可しない(同一オリジンのみ)。
    cors_origins: list[str] = Field(default_factory=list)

    #: ログのレベル(critical / error / warning / info / debug / trace)。
    log_level: str = "INFO"
    csv_dir: Path = Path("csv")
    #: CSV 取り込み時の文字エンコーディング。既定の "auto" は UTF-8(BOM の有無は
    #: 問わない)として読み、読めなければ ``csv_encoding_fallback`` の文字コード
    #: (既定: cp932 = Excel の「CSV(コンマ区切り)」)で読み直す。"utf-8-sig" や
    #: "cp932" などを指定すると、その文字コードだけで読む(自動判別しない)。
    csv_encoding: str = "auto"
    #: ``csv_encoding="auto"`` で UTF-8 として読めなかったときに順に試す文字コード
    #: (カンマ区切り)。
    csv_encoding_fallback: str = "cp932"

    # --- ビュー共有キャッシュ(#18)---
    #: ビュー結果を共有キャッシュする TTL(ミリ秒)。SSE/ダッシュボードの
    #: 多重クエリを抑える。書き込み時は無効化される。0 でキャッシュ無効。
    view_cache_ttl_ms: int = 1000
    #: データが変わっていない(変更を検知できる)間、キャッシュを使い続ける最大時間
    #: (ミリ秒)。``now`` などの時刻依存の SQL があっても表示が古くなりすぎない上限。
    view_cache_max_age_ms: int = 15000
    #: ビューのキャッシュが使うメモリのおおよその上限(MB)。超えたら最近使っていない
    #: 結果から捨てる。0 以下で上限なし(件数の上限 256 件だけ)。
    view_cache_max_mb: int = 256

    # --- データ取り込み(フェーズ1・C)---
    #: csv/ フォルダを監視し、変更されたファイルを自動で取り込む。
    ingest_watch: bool = False
    #: フォルダ監視のポーリング間隔(秒)。
    ingest_interval: float = 5.0
    #: 自動取り込みのモード。replace=置換 / append=追記(時系列向き)。
    ingest_mode: Literal["replace", "append"] = "replace"

    # --- 監査ログ(フェーズ4・G)---
    audit_enabled: bool = False

    # --- バックアップ・保持期間 ---
    #: 定期バックアップの保存先ディレクトリ(SQLite のみ)。未設定なら定期実行しない。
    backup_dir: Path | None = None
    #: 定期バックアップの間隔(時間)。0 以下で無効。
    backup_interval_hours: float = 24.0
    #: 残すバックアップの世代数。
    backup_keep: int = 7
    #: ``TableDef.retention`` による古い行の削除を実行する間隔(分)。
    retention_interval_minutes: float = 10.0

    # --- Web 配信(リバースプロキシ・圧縮・ログ)---
    #: リバースプロキシ配下で公開するときのサブパス(例: ``/monitor``)。
    root_path: str = ""
    #: プロキシヘッダ(X-Forwarded-*)を信頼する送信元 IP(カンマ区切り、``*`` で全て)。
    #: 未設定なら uvicorn の既定(環境変数 FORWARDED_ALLOW_IPS、なければ 127.0.0.1)。
    forwarded_allow_ips: str | None = None
    #: 大きなレスポンス(ビューの JSON・静的ファイル)を gzip 圧縮する。
    compress_responses: bool = True
    #: uvicorn のアクセスログ(1 リクエスト 1 行)を出す。
    access_log: bool = True
    #: ログの形式。text(人が読む)/ json(ログ収集基盤向け)。
    log_format: Literal["text", "json"] = "text"

    # --- 通知チャネル(フェーズ1・A)。未設定のチャネルは無効 ---
    webhook_url: str | None = None  # Slack/Teams/汎用 JSON POST
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    alert_email_to: str | None = None  # カンマ区切り可
    #: SMTP の暗号化方式。starttls(587 番)/ ssl(SMTPS・465 番)/ none(社内リレー等)。
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    #: 通知の送信に失敗したときの再試行回数(間隔は指数的に伸ばす)。
    notify_retries: int = 2
    #: SMTP(starttls / ssl)でサーバーの証明書を検証する。社内の自己署名証明書の
    #: 中継サーバーなら、CA を SSL_CERT_FILE で指定するか false にする。
    smtp_tls_verify: bool = True

    # --- 公開範囲・API ドキュメント ---
    #: 受け付ける Host ヘッダの名前(カンマ区切り。``*.example.com`` でサブドメイン、
    #: ``*`` で確かめない)。未設定なら、127.0.0.1 などこの PC だけで待ち受けるときに
    #: localhost・IP アドレス以外の名前を断る(DNS リバインディング対策)。
    allowed_hosts: str | None = None
    #: API ドキュメント(/docs・/redoc・/openapi.json)を公開する。
    #: ``protect_reads`` が有効ならログインが必要。
    api_docs: bool = True

    @field_validator("api_key", mode="before")
    @classmethod
    def _blank_api_key_is_unset(cls, value: object) -> object:
        # 空の MONITOR_API_KEY(.env の「MONITOR_API_KEY=」や空の値を入れた環境変数)は
        # 未設定と同じにする。空のキーは認証が有効に見えても、誰でも作れるセッション
        # Cookie が通ってしまうため(#D6-01)。
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_list(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            origins = json.loads(value)
            return [] if origins is None else origins
        except ValueError:
            raise ValueError(
                "リストは JSON 形式で指定します。"
                '例: ["http://a.example", "http://b.example"]'
            ) from None

    @field_validator("sqlite_journal_mode", "sqlite_synchronous", mode="before")
    @classmethod
    def _lower(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("sqlite_journal_mode")
    @classmethod
    def _check_journal_mode(cls, value: str) -> str:
        if value not in SQLITE_JOURNAL_MODES:
            raise ValueError(
                f"sqlite_journal_mode は {', '.join(SQLITE_JOURNAL_MODES)} のいずれかです"
            )
        return value

    @field_validator("sqlite_synchronous")
    @classmethod
    def _check_synchronous(cls, value: str) -> str:
        if value not in SQLITE_SYNCHRONOUS_MODES:
            raise ValueError(
                "sqlite_synchronous は "
                f"{', '.join(SQLITE_SYNCHRONOUS_MODES)} のいずれかです"
            )
        return value

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, value: str) -> str:
        # 不正な名前はログの設定(dictConfig)や uvicorn の起動で長いトレースバックに
        # なるため、ここで短いメッセージにする(書かれた大文字・小文字はそのまま使う)。
        if value.strip().lower() not in LOG_LEVELS + _LOG_LEVEL_ALIASES:
            raise ValueError(f"log_level は {', '.join(LOG_LEVELS)} のいずれかです")
        return value.strip()

    @field_validator("root_path")
    @classmethod
    def _normalize_root_path(cls, value: str) -> str:
        # "/monitor/" や "monitor" も受け付け、"/monitor" 形式(末尾スラッシュなし)に揃える。
        value = value.strip().rstrip("/")
        if value and not value.startswith("/"):
            value = "/" + value
        return value


# ---------------------------------------------------------------------------
# プロジェクトのフォルダの .env(作業フォルダの外の config.py を使うとき)
# ---------------------------------------------------------------------------
def same_path(a: Path, b: Path) -> bool:
    """同じファイル・フォルダか(無いものは絶対パスの表記で比べる)。"""
    try:
        return a.samefile(b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(
            os.path.abspath(b)
        )


def project_env_files(
    config_path: str | os.PathLike | None,
) -> tuple[Path, ...] | None:
    """config.py のフォルダの ``.env`` も読むときの ``_env_file``(DX-06)。

    ``--config`` などで作業フォルダの外の config.py を使うとき、そのフォルダの .env が
    作業フォルダの .env と別のファイルなら ``(<config.py のフォルダ>/.env, .env)`` を
    返す(後ろのファイルほど優先するため、作業フォルダの .env が優先。環境変数は
    どちらよりも優先)。読み足すファイルが無ければ None(既定の .env だけを読む)。
    """
    if config_path is None:
        return None
    default = Path(ENV_FILE)
    project_env = Path(os.path.abspath(Path(config_path).expanduser())).parent / ".env"
    if not project_env.is_file() or same_path(project_env, default):
        return None
    return (project_env, default)


def load_app_settings(
    config_path: str | os.PathLike | None = None, **values: object
) -> AppSettings:
    """実行時設定を読み込む(config.py のフォルダの .env も読む。:func:`project_env_files`)。

    ``values`` は AppSettings にそのまま渡す値(.env・環境変数より優先)。
    """
    env_files = project_env_files(config_path)
    if env_files is None:
        return AppSettings(**values)
    return AppSettings(_env_file=env_files, **values)


# ---------------------------------------------------------------------------
# 未知の MONITOR_* 変数(綴りの誤り)の検出
# ---------------------------------------------------------------------------
class UnknownEnvKey(NamedTuple):
    """設定として読まれない ``MONITOR_*`` 変数(綴りの誤りの可能性)。"""

    key: str
    #: 見つかった場所。``"環境変数"`` または .env ファイルのパス。
    source: str
    #: 最も近い正しい変数名(見つからなければ None)。
    suggestion: str | None


def known_env_keys() -> frozenset[str]:
    """monitor-app が読む ``MONITOR_*`` 変数名(大文字)。"""
    return frozenset({_env_name(name) for name in AppSettings.model_fields}) | (
        EXTRA_ENV_KEYS
    )


def _env_file_keys(path: Path) -> list[str]:
    """.env のキー一覧(読めないファイルは空)。"""
    try:
        return list(read_env_file(path)) if path.is_file() else []
    except (OSError, UnicodeDecodeError):
        return []


def find_unknown_env_keys(
    environ: Mapping[str, str] | None = None,
    env_files: Iterable[str | os.PathLike] | None = None,
) -> list[UnknownEnvKey]:
    """環境変数と .env にある、設定として読まれない ``MONITOR_*`` を列挙する。

    AppSettings は未知の変数を黙って無視するため、``MONITOR_API_KYE`` のような
    綴りの誤りで認証が無効のまま起動してしまう(#CRIT-04)。それを見つけて正しい
    変数名を提案する。.env では ``MONTOR_API_KEY`` のように接頭辞の綴りを誤った
    キーも対象にする(環境変数は他のツールの変数が多いため ``MONITOR_`` 始まりのみ)。

    ``environ`` の既定は ``os.environ``、``env_files`` の既定は AppSettings が読む
    ``.env``(カレントディレクトリからの相対パス)。
    """
    known = known_env_keys()
    candidates = sorted(known)
    prefix = ENV_PREFIX
    found: list[UnknownEnvKey] = []

    by_suffix = {
        name[len(prefix) :]: name for name in candidates if name.startswith(prefix)
    }

    def suggest(key: str) -> str | None:
        suffix = key.upper()[len(prefix) :]
        if suffix in _ENV_ALIASES:
            return _ENV_ALIASES[suffix]
        matches = difflib.get_close_matches(
            suffix, list(by_suffix), n=1, cutoff=_SUFFIX_CUTOFF
        )
        return by_suffix[matches[0]] if matches else None

    def unknown(key: str) -> bool:
        upper = key.upper()
        return (
            upper.startswith(prefix)
            and upper not in known
            and not upper.startswith(EXTRA_ENV_PREFIXES)
            and (upper not in GIT_HOOK_ENV_KEYS or suggest(key) is not None)
        )

    environ = os.environ if environ is None else environ
    for key in sorted(environ):
        if unknown(key):
            found.append(UnknownEnvKey(key, "環境変数", suggest(key)))

    for path in map(Path, [ENV_FILE] if env_files is None else env_files):
        for key in _env_file_keys(path):
            if unknown(key):
                found.append(UnknownEnvKey(key, str(path), suggest(key)))
            elif not key.upper().startswith(prefix):
                near = difflib.get_close_matches(
                    key.upper(), candidates, n=1, cutoff=_NEAR_MISS_CUTOFF
                )
                if near:
                    found.append(UnknownEnvKey(key, str(path), near[0]))
    return found


class UnknownEnvProblem(NamedTuple):
    """未知の ``MONITOR_*`` 1 件の説明(``check`` の問題・起動時の警告に使う)。"""

    message: str
    hint: str
    #: 認証の設定(MONITOR_API_KEY など)の綴りの誤りで、その設定が効いていない
    #: (``check`` はエラーにする)。
    auth_unset: bool


def unknown_env_problems(
    settings: AppSettings, env_files: Iterable[str | os.PathLike] | None = None
) -> list[UnknownEnvProblem]:
    """:func:`find_unknown_env_keys` が見つけた変数を、利用者に見せる文にする。

    ``settings`` は実際に使う実行時設定、``env_files`` はそれを読んだ .env(既定:
    作業フォルダの .env)。認証の設定の綴りを誤っていても、正しい名前でも設定して
    あれば認証は効いているため、``settings`` の値で見分ける。
    """
    problems: list[UnknownEnvProblem] = []
    for found in find_unknown_env_keys(env_files=env_files):
        field = _AUTH_ENV_KEYS.get(found.suggestion or "")
        auth_unset = field is not None and not getattr(settings, field)
        # 「環境変数の MONITOR_X」・「/path/.env の MONITOR_X」(ファイルのパスの後だけ空ける)
        place = found.source if found.source == "環境変数" else f"{found.source} "
        message = f"{place}の {found.key} は monitor-app の設定ではありません"
        if auth_unset:
            message += "(このままでは認証が有効になりません)"
        hint = (
            f"{found.suggestion} の誤りではありませんか?"
            if found.suggestion
            else "設定の一覧は .env.example を参照してください"
        )
        problems.append(UnknownEnvProblem(message, hint, auth_unset))
    return problems


# ---------------------------------------------------------------------------
# 実行時設定の値の誤り(MONITOR_PORT=abc など)の短い説明
# ---------------------------------------------------------------------------
#: 値を表示しない設定(パスワード・キー・URL などの秘密を含み得る)。
_SECRET_FIELD = re.compile(r"pass|pwd|secret|token|key|url|origins", re.IGNORECASE)
#: 1 つのメッセージに並べる誤りの数の上限。
_MAX_LISTED_ERRORS = 3
#: 表示する値の長さの上限。
_MAX_SHOWN_VALUE = 40
#: pydantic のエラーの種類 → 直し方。
_ERROR_REASONS = {
    "int_parsing": "整数を指定してください",
    "int_from_float": "整数を指定してください",
    "int_type": "整数を指定してください",
    "float_parsing": "数値を指定してください",
    "float_type": "数値を指定してください",
    "bool_parsing": "true / false のいずれかを指定してください",
    "bool_type": "true / false のいずれかを指定してください",
    "missing": "値を指定してください",
}


def _env_name(field: str) -> str:
    return f"{ENV_PREFIX}{field}".upper()


def _describe_validation_error(error: Mapping) -> str:
    loc = error.get("loc") or ()
    field = str(loc[0]) if loc else ""
    name = _env_name(field) if field in AppSettings.model_fields else "MONITOR_*"
    kind = str(error.get("type", ""))
    ctx = error.get("ctx") or {}
    if kind == "literal_error":
        allowed = re.findall(r"'([^']*)'", str(ctx.get("expected", "")))
        reason = (
            f"{' / '.join(allowed)} のいずれかを指定してください"
            if allowed
            else "指定できる値ではありません"
        )
    elif kind == "value_error" and ctx.get("error") is not None:
        reason = str(ctx["error"])
    else:
        reason = _ERROR_REASONS.get(kind, "値の形式が正しくありません")
    value = error.get("input")
    if isinstance(value, str) and not _SECRET_FIELD.search(field):
        if len(value) > _MAX_SHOWN_VALUE:
            value = value[: _MAX_SHOWN_VALUE - 3] + "..."
        return f"{name}='{value}'({reason})"
    return f"{name}({reason})"


def settings_error_message(exc: BaseException) -> str | None:
    """実行時設定(:class:`AppSettings`)を作るときの値の誤りを、1 行の説明にする。

    ``MONITOR_PORT=abc`` や ``MONITOR_LOG_FORMAT=xml`` のような誤りで、pydantic の
    長いエラーやトレースバックの代わりに、変数名と指定できる値を示す。対象外の例外なら
    None。値も示すが、秘密を含み得る設定(パスワード・キー・URL)の値は出さない。
    """
    from pydantic import ValidationError

    if not isinstance(exc, ValidationError) or exc.title != AppSettings.__name__:
        return None
    errors = exc.errors()
    parts = [_describe_validation_error(e) for e in errors[:_MAX_LISTED_ERRORS]]
    if len(errors) > _MAX_LISTED_ERRORS:
        parts.append(f"ほか {len(errors) - _MAX_LISTED_ERRORS} 件")
    return "実行時設定(環境変数・.env)の値が正しくありません: " + "、".join(parts)


# ---------------------------------------------------------------------------
# 接続 URL(MONITOR_DATABASE_URL)の誤りの短い説明
# ---------------------------------------------------------------------------
#: DB ドライバのモジュール名(この import に失敗したら URL のドライバ指定を案内する)。
_DB_DRIVER_MODULES = frozenset(
    {
        "MySQLdb",
        "pymysql",
        "mysql",  # mysql.connector
        "mariadb",
        "psycopg2",
        "psycopg",
        "pg8000",
        "asyncpg",
        "aiomysql",
        "aiosqlite",
        "pyodbc",
        "oracledb",
        "cx_Oracle",
    }
)
#: 接続 URL の例(psycopg があるときの案内に表示する)。
_DB_URL_EXAMPLES = (
    "sqlite:///instances/database.db、"
    "postgresql+psycopg://ユーザー:パスワード@ホスト:5432/DB名、"
    "mysql+pymysql://ユーザー:パスワード@ホスト:3306/DB名"
)
#: 接続 URL の書き方の案内(psycopg(monitor-app[postgres])があるとき)。
_DB_URL_HINT = (
    f"MONITOR_DATABASE_URL は {_DB_URL_EXAMPLES} の形で指定してください"
    "(postgres:// で始まる接続文字列は postgresql+psycopg:// に書き換えます。"
    "パスワードの @ : / などの記号は @ → %40 のように URL エンコードします)"
)
#: psycopg(monitor-app[postgres])が無いときの接続 URL の案内(同梱の pg8000 を使う)。
_DB_URL_HINT_PG8000 = (
    "MONITOR_DATABASE_URL は sqlite:///instances/database.db、"
    "postgresql+pg8000://ユーザー:パスワード@ホスト:5432/DB名、"
    "mysql+pymysql://ユーザー:パスワード@ホスト:3306/DB名 の形で指定してください"
    "(postgres:// で始まる接続文字列は postgresql+pg8000://(同梱のドライバ)に"
    "書き換えます。postgresql+psycopg:// を使うには "
    'pip install "monitor-app[postgres]" が必要です。'
    "パスワードの @ : / などの記号は @ → %40 のように URL エンコードします)"
)


def _db_url_hint() -> str:
    """接続 URL の書き方の案内。PostgreSQL の例は、使えるドライバに合わせる。"""
    import importlib.util

    if importlib.util.find_spec("psycopg") is not None:
        return _DB_URL_HINT
    return _DB_URL_HINT_PG8000


#: URL に書いたドライバが入っていないときの案内(同梱のドライバを勧める)。
_DB_DRIVER_HINT = (
    "同梱のドライバを URL に書いてください: MySQL は mysql+pymysql://、"
    "PostgreSQL は postgresql+pg8000:// か postgresql+psycopg://"
    '(pip install "monitor-app[postgres]" が必要)'
)


def _is_db_driver_module(name: str | None) -> bool:
    return bool(name) and name.split(".")[0] in _DB_DRIVER_MODULES


def database_url_error(exc: BaseException) -> tuple[str, str] | None:
    """接続 URL の誤りでエンジンを作れない例外を、(メッセージ, ヒント) にする。

    SQLAlchemy の知らない種類(``postgres://`` など)・入っていないドライバ・解釈できない
    URL。CLI のエラーの表示と ``monitor-app check`` が同じ説明を使う。メッセージに URL
    (パスワードを含み得る)は入れない。対象外の例外なら None。
    """
    if isinstance(exc, ModuleNotFoundError) and _is_db_driver_module(exc.name):
        # 例: mysql:// は同梱していない mysqlclient(MySQLdb)を使う。
        return (
            f"データベースのドライバ {exc.name} がインストールされていません",
            _DB_DRIVER_HINT,
        )
    from sqlalchemy.exc import ArgumentError, NoSuchModuleError

    if isinstance(exc, NoSuchModuleError):
        # 例: postgres://(Heroku などの接続文字列)は SQLAlchemy の名前ではない。
        return (
            f"MONITOR_DATABASE_URL のデータベースの種類を読み取れません: {exc}",
            _db_url_hint(),
        )
    if isinstance(exc, ArgumentError) and "URL" in str(exc):
        # SQLAlchemy 2.0 の文言は URL(パスワードを含む)をそのまま含むため表示しない。
        return "MONITOR_DATABASE_URL の形式が正しくありません", _db_url_hint()
    return None
