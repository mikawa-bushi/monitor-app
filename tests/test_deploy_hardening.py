"""デプロイの堅牢化: API キーの生成・設定ファイルの確認・Windows のタスク・配布物と CI。

- ``monitor-app deploy`` / ``startproject --deploy`` は、.env に API キーが無ければ生成して書く
  (手元で試すだけの ``startproject`` ではキーは作らない)
- systemd・Windows の起動ファイルは、config.py の無いフォルダには生成しない(--force で生成)。
  ``--config`` で設定ファイルを指定でき、起動ファイルの runserver に渡る
- Windows の起動時のタスクは、既定で SYSTEM ではなく登録したユーザーの権限で動く
- ワークフローのアクションは SHA で固定する
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
from cli_runner import CliRunner
from contract import helpers

from monitor_app import deploy as deploy_mod
from monitor_app.cli import app
from monitor_app.deploy import DeployError, ensure_api_key, plan_deploy_files
from monitor_app.settings.envfile import read_env_file

ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    helpers.isolate_from_host(monkeypatch, tmp_path)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def project(tmp_path) -> Path:
    path = tmp_path / "proj"
    path.mkdir()
    (path / "config.py").write_text("# proj\n", encoding="utf-8")
    return path


def _key(project: Path) -> str | None:
    return read_env_file(project / ".env").get("MONITOR_API_KEY")


# ---------------------------------------------------------------------------
# API キー(#D6-17)
# ---------------------------------------------------------------------------
def test_deploy_generates_an_api_key_into_a_new_env(project, runner):
    result = runner.invoke(app, ["deploy", "systemd", "--project", str(project)])
    assert result.exit_code == 0, result.output
    key = _key(project)
    assert key and len(key) >= 32
    assert key not in result.output  # キーそのものは表示しない
    assert str(project.resolve() / ".env") in result.output
    assert "ログイン" in result.output
    if os.name != "nt":
        assert stat.S_IMODE((project / ".env").stat().st_mode) == 0o600
    # 生成したキーで警告は出ない
    from monitor_app.settings.runtime import AppSettings

    os.chdir(project)
    assert AppSettings().api_key == key


def test_deploy_keeps_an_existing_key(project, runner):
    (project / ".env").write_text("MONITOR_API_KEY='" + "x" * 40 + "'\n", "utf-8")
    result = runner.invoke(app, ["deploy", "systemd", "--project", str(project)])
    assert result.exit_code == 0, result.output
    assert _key(project) == "x" * 40
    assert "キーを生成" not in result.output


def test_deploy_warns_about_a_placeholder_key_without_changing_it(project, runner):
    (project / ".env").write_text("MONITOR_API_KEY=change-me\n", encoding="utf-8")
    result = runner.invoke(app, ["deploy", "systemd", "--project", str(project)])
    assert result.exit_code == 0, result.output
    assert "説明用の例の値" in result.output
    assert _key(project) == "change-me"


def test_blank_key_line_gets_a_generated_key_after_it(project):
    (project / ".env").write_text(
        "MONITOR_PORT=9991\nMONITOR_API_KEY=", encoding="utf-8"
    )
    result = ensure_api_key(project)
    assert result.generated and result.path == project.resolve() / ".env"
    values = read_env_file(project / ".env")
    assert values["MONITOR_PORT"] == "9991"  # 既存の設定は残す
    assert values["MONITOR_API_KEY"] and len(values["MONITOR_API_KEY"]) >= 32
    assert ensure_api_key(project).generated is False  # 2 回目は何もしない


def test_unreadable_env_is_reported(project):
    (project / ".env").write_bytes(b"MONITOR_API_KEY=\xff\xfe\n")
    with pytest.raises(DeployError, match=r"\.env を読めません"):
        ensure_api_key(project)


def test_startproject_without_deploy_stays_keyless(tmp_path, runner):
    result = runner.invoke(app, ["startproject", "local"])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "local" / ".env").exists()


def test_startproject_with_deploy_writes_a_key(tmp_path, runner):
    result = runner.invoke(app, ["startproject", "srv", "--deploy", "systemd"])
    assert result.exit_code == 0, result.output
    assert _key(tmp_path / "srv")
    assert ".env" in (tmp_path / "srv" / ".gitignore").read_text(encoding="utf-8")


def test_env_example_no_longer_suggests_change_me():
    text = (ROOT / "monitor_app" / "scaffold" / "env.example").read_text("utf-8")
    assert "MONITOR_API_KEY=change-me" not in text
    assert "secrets.token_urlsafe" in text


# ---------------------------------------------------------------------------
# 設定ファイル(#D5-10)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("target", ["systemd", "windows"])
def test_native_targets_refuse_a_folder_without_config(tmp_path, runner, target):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = runner.invoke(app, ["deploy", target, "--project", str(empty)])
    assert result.exit_code == 1
    assert "config.py がありません" in result.output
    assert "--force" in result.output
    assert not any(empty.iterdir())  # 何も書かない

    forced = runner.invoke(app, ["deploy", target, "--project", str(empty), "--force"])
    assert forced.exit_code == 0, forced.output


def test_config_option_is_passed_to_every_target(tmp_path, runner):
    legacy = tmp_path / "legacy"
    (legacy / "config").mkdir(parents=True)
    (legacy / "config" / "config.py").write_text("# 0.1.x\n", encoding="utf-8")
    result = runner.invoke(
        app,
        ["deploy", "all", "--project", str(legacy), "--config", "config/config.py"],
    )
    assert result.exit_code == 0, result.output
    unit = (legacy / "monitor-app.service").read_text(encoding="utf-8")
    assert re.search(r"^ExecStart=.* --config config/config\.py$", unit, re.M)
    bat = (legacy / "start-monitor.bat").read_bytes().decode("ascii")
    assert ' --config "config/config.py" >> logs\\monitor.log' in bat


def test_missing_config_option_file_is_an_error(project, runner):
    result = runner.invoke(
        app, ["deploy", "systemd", "--project", str(project), "--config", "nope.py"]
    )
    assert result.exit_code == 1
    assert "設定ファイルが見つかりません" in result.output


def test_config_paths_are_escaped_for_systemd_and_batch(project):
    files = {
        f.path.name: f
        for f in plan_deploy_files(
            project,
            ["systemd", "windows"],
            python="/opt/venv/bin/python",
            config="my conf/100%.py",
        )
    }
    unit = files["monitor-app.service"].content
    assert '--config "my conf/100%%.py"' in unit
    assert '--config "my conf/100%%.py"' in files["start-monitor.bat"].content
    with pytest.raises(DeployError):
        plan_deploy_files(project, ["windows"], config='a"b.py')


# ---------------------------------------------------------------------------
# Windows・systemd の起動(#D6-06)
# ---------------------------------------------------------------------------
def test_windows_task_runs_as_the_installing_user_by_default(project):
    script = {f.path.name: f.content for f in plan_deploy_files(project, ["windows"])}[
        "install-task.ps1"
    ]
    assert "-LogonType S4U -RunLevel Limited" in script
    assert "[switch]$AsSystem" in script
    # SYSTEM は -AsSystem を付けたときだけ
    system_line = next(
        line for line in script.splitlines() if "-UserId 'SYSTEM'" in line
    )
    before = script[: script.index(system_line)].rstrip().splitlines()
    assert before[-2].strip() == "if ($AsSystem) {"
    assert before[-1].strip().startswith("Write-Host")  # 注意を表示してから
    assert "Test-WritableByEveryone" in script


def test_bat_and_unit_do_not_import_modules_from_the_project_folder(project):
    files = {
        f.path.name: f.content
        for f in plan_deploy_files(
            project, ["systemd", "windows"], python="/opt/venv/bin/python"
        )
    }
    assert "set PYTHONSAFEPATH=1" in files["start-monitor.bat"].splitlines()
    env_line = next(
        line
        for line in files["monitor-app.service"].splitlines()
        if line.startswith("Environment=")
    )
    assert "PYTHONSAFEPATH=1" in env_line.split()


def _powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


@pytest.mark.skipif(_powershell() is None, reason="PowerShell が無い")
def test_install_task_script_parses(project):
    deploy_mod.render_deploy_files(project, ["windows"])
    script = project / "install-task.ps1"
    command = (
        "$errors = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile("
        f"'{script}', [ref]$null, [ref]$errors) | Out-Null; "
        "if ($errors) { $errors | ForEach-Object { $_.Message }; exit 1 }"
    )
    proc = subprocess.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# 配布物・依存・CI(#D1-02・#D6-14・#D6-15)
# ---------------------------------------------------------------------------
def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_jinja2_floor_excludes_versions_with_known_vulnerabilities():
    spec = next(
        d for d in _pyproject()["project"]["dependencies"] if d.startswith("jinja2")
    )
    floor = re.search(r">=([0-9.]+)", spec).group(1)
    assert tuple(int(p) for p in floor.split(".")) >= (3, 1, 6)


WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def _yaml_text(path: Path) -> str:
    """YAML の文字列。コメントと空行は除く。"""
    text = re.sub(r"(^| +)#.*", "", path.read_text(encoding="utf-8"), flags=re.M)
    return re.sub(r"^\s*\n", "", text, flags=re.M)


def _yaml_block(text: str, key: str) -> str:
    """``key:`` の行に続く、それより深く字下げした行(YAML を読むための依存は足さない)。"""
    found = re.search(rf"^( *){key}:\n((?:\1 +.*\n)+)", text, re.M)
    assert found, f"{key}: が無い"
    return found[2]


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_actions_are_pinned_to_commit_shas(workflow):
    for line in workflow.read_text(encoding="utf-8").splitlines():
        match = re.search(r"uses:\s*(\S+)", line)
        if not match or match.group(1).startswith("./"):
            continue
        ref = match.group(1).split("@", 1)[1]
        assert re.fullmatch(r"[0-9a-f]{40}", ref), line
        assert re.search(r"#\s*v\d", line), f"版のコメントが無い: {line}"


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_checkouts_do_not_persist_credentials(workflow):
    jobs = _yaml_block(_yaml_text(workflow), "jobs")
    for step in re.split(r"^ *- ", jobs, flags=re.M):
        if "actions/checkout@" in step:
            assert "persist-credentials: false\n" in _yaml_block(step, "with")


def test_trusted_publisher_contract_is_kept():
    build = ROOT / ".github" / "workflows" / "build.yml"
    if not build.is_file():
        pytest.skip("ワークフローが無い(sdist などリポジトリの外で実行している)")
    publish = _yaml_block(_yaml_text(build), "publish")
    assert "name: pypi\n" in _yaml_block(publish, "environment")
    assert _yaml_block(publish, "permissions").strip() == "id-token: write"
    assert "uses: pypa/gh-action-pypi-publish@" in publish
    # アクションの SHA 固定を Dependabot が更新し、Python の依存(uv.lock)も見張る。
    updates = _yaml_block(_yaml_text(ROOT / ".github" / "dependabot.yml"), "updates")
    ecosystems = set(re.findall(r"package-ecosystem: *(\S+)", updates))
    assert ecosystems == {"github-actions", "uv"}
