"""Tests for setup.py, statusline.py, hook_promemoria.py, browser_login.py, and agent templates."""
from __future__ import annotations

import datetime as dt
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REPO_ROOT, SCRIPTS_DIR, build_test_config, write_config

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    """Isolate HOME and USERPROFILE in a temporary directory."""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _list_tree(root: Path) -> set[str]:
    if not root.exists():
        return set()
    items = set()
    for p in root.rglob("*"):
        items.add(str(p.relative_to(root)))
    return items


def test_setup_dry_run_writes_nothing(temp_home, capsys):
    setup = importlib.import_module("setup")
    before = _list_tree(temp_home)

    rc = setup.main(["--hosts", "claude,agy,codex", "--dry-run"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "Dry-run" in out
    assert _list_tree(temp_home) == before


def test_setup_claude_install_idempotent_backup_and_uninstall(temp_home, capsys):
    setup = importlib.import_module("setup")
    claude_dir = temp_home / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    settings_path = claude_dir / "settings.json"

    initial_settings = {
        "theme": "dark",
        "customFlag": True,
        "statusLine": {
            "type": "command",
            "command": "python3 /custom/my_status.py --compact",
        },
        "hooks": {
            "PreToolUse": [{"hooks": [{"type": "command", "command": "echo pre"}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo existing-hook"}]}],
        },
    }
    settings_path.write_text(json.dumps(initial_settings, indent=2) + "\n", encoding="utf-8")

    # 1) Install with --yes
    rc = setup.main(["--hosts", "claude", "--claude-dir", str(claude_dir), "--yes"])
    out1 = capsys.readouterr().out
    assert rc == 0
    assert "Setup complete" in out1

    # Skill symlink or copy created
    skill_dest = claude_dir / "skills" / "claudeberg"
    assert skill_dest.exists() or skill_dest.is_symlink()
    if skill_dest.is_symlink():
        assert os.path.realpath(skill_dest) == os.path.realpath(REPO_ROOT)

    # Agent templates copied
    assert (claude_dir / "agents" / "worker.md").is_file()
    assert (claude_dir / "agents" / "worker-opus.md").is_file()

    # Backup created
    backups = sorted(claude_dir.glob("settings.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == initial_settings

    # settings.json merged non-destructively and chains existing statusLine
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["theme"] == "dark"
    assert merged["customFlag"] is True
    assert merged["hooks"]["PreToolUse"] == initial_settings["hooks"]["PreToolUse"]
    assert "scripts/statusline.py" in merged["statusLine"]["command"]
    assert "--chain" in merged["statusLine"]["command"]
    assert "my_status.py" in merged["statusLine"]["command"]

    ups_cmds = [
        h["command"]
        for entry in merged["hooks"]["UserPromptSubmit"]
        for h in entry.get("hooks", [])
    ]
    assert "echo existing-hook" in ups_cmds
    assert any("scripts/hook_promemoria.py" in c for c in ups_cmds)

    # 2) Second execution must be idempotent (no modifications, no new backup)
    before_second = settings_path.read_text(encoding="utf-8")
    rc2 = setup.main(["--hosts", "claude", "--claude-dir", str(claude_dir), "--yes"])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert "No changes needed" in out2
    assert settings_path.read_text(encoding="utf-8") == before_second
    assert len(list(claude_dir.glob("settings.json.bak-*"))) == 1

    # 3) Uninstall restores existing settings and removes managed items
    rc3 = setup.main(["--hosts", "claude", "--claude-dir", str(claude_dir), "--yes", "--uninstall"])
    out3 = capsys.readouterr().out
    assert rc3 == 0
    assert "Uninstall complete" in out3

    assert not skill_dest.exists() and not skill_dest.is_symlink()
    assert not (claude_dir / "agents" / "worker.md").exists()
    assert not (claude_dir / "agents" / "worker-opus.md").exists()

    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert restored == initial_settings


def test_setup_claude_fresh_settings_and_uninstall_removes_keys(temp_home, capsys):
    setup = importlib.import_module("setup")
    claude_dir = temp_home / ".claude-fresh"
    claude_dir.mkdir(parents=True, exist_ok=True)
    settings_path = claude_dir / "settings.json"
    settings_path.write_text('{"theme": "light"}\n', encoding="utf-8")

    assert setup.main(["--hosts", "claude", "--claude-dir", str(claude_dir), "--yes"]) == 0
    capsys.readouterr()
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "statusLine" in merged and "--chain" not in merged["statusLine"]["command"]
    assert "UserPromptSubmit" in merged["hooks"]

    assert setup.main(["--hosts", "claude", "--claude-dir", str(claude_dir), "--yes", "--uninstall"]) == 0
    capsys.readouterr()
    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert restored == {"theme": "light"}


def test_setup_statusline_chain_roundtrip_with_windows_path():
    setup = importlib.import_module("setup")
    win_cmd = r'python "C:\Tools\my status.py" --flag'
    wrapped = setup._build_statusline_command(chain_cmd=win_cmd)
    assert setup._is_our_statusline(wrapped)
    assert setup._extract_chained_command(wrapped) == win_cmd


def test_setup_agy_and_codex_markers_idempotent_and_uninstall(temp_home, capsys):
    setup = importlib.import_module("setup")
    gemini_md = temp_home / ".gemini" / "GEMINI.md"
    codex_md = temp_home / ".codex" / "AGENTS.md"
    gemini_md.parent.mkdir(parents=True, exist_ok=True)
    codex_md.parent.mkdir(parents=True, exist_ok=True)

    user_gemini = "# My Gemini Rules\nKeep answers concise.\n"
    user_codex = "# My Codex Rules\nAlways run unit tests.\n"
    gemini_md.write_text(user_gemini, encoding="utf-8")
    codex_md.write_text(user_codex, encoding="utf-8")

    # Install
    rc = setup.main(["--hosts", "agy,codex", "--yes"])
    capsys.readouterr()
    assert rc == 0

    agy_skill = temp_home / ".gemini" / "antigravity-cli" / "skills" / "claudeberg"
    assert (agy_skill / "SKILL.md").is_file()
    assert (agy_skill / setup.MANAGED_MARKER_FILE).is_file()

    g_text = gemini_md.read_text(encoding="utf-8")
    c_text = codex_md.read_text(encoding="utf-8")
    assert user_gemini.strip() in g_text
    assert setup.MARKER_BEGIN in g_text and setup.MARKER_END in g_text
    assert user_codex.strip() in c_text
    assert setup.MARKER_BEGIN in c_text and setup.MARKER_END in c_text

    # Idempotent second run
    rc2 = setup.main(["--hosts", "agy,codex", "--yes"])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert "No changes needed" in out2
    assert gemini_md.read_text(encoding="utf-8") == g_text
    assert codex_md.read_text(encoding="utf-8") == c_text

    # Uninstall removes only claudeberg block and skill copy, keeping user content
    rc3 = setup.main(["--hosts", "agy,codex", "--yes", "--uninstall"])
    capsys.readouterr()
    assert rc3 == 0
    assert not agy_skill.exists()
    assert gemini_md.read_text(encoding="utf-8") == user_gemini
    assert codex_md.read_text(encoding="utf-8") == user_codex


def test_hook_promemoria_slash_and_normal_prompt(monkeypatch, capsys):
    hook = importlib.import_module("hook_promemoria")

    # Slash command -> silent exit 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "/x"})))
    assert hook.main([]) == 0
    assert capsys.readouterr().out == ""

    # Empty prompt -> silent exit 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "   "})))
    assert hook.main([]) == 0
    assert capsys.readouterr().out == ""

    # Normal prompt -> valid hookSpecificOutput JSON
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "ciao"})))
    assert hook.main([]) == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "references/method.md" in parsed["hookSpecificOutput"]["additionalContext"]


def test_bin_regista_promemoria_wrapper():
    # Windows cannot execute the bash script directly (WinError 193): use the .cmd twin.
    wrapper = REPO_ROOT / "bin" / ("regista-promemoria.cmd" if os.name == "nt" else "regista-promemoria")
    res_slash = subprocess.run(
        [str(wrapper)],
        input=json.dumps({"prompt": "/status"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res_slash.returncode == 0
    assert res_slash.stdout == ""

    res_msg = subprocess.run(
        [str(wrapper)],
        input=json.dumps({"prompt": "ciao"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res_msg.returncode == 0
    data = json.loads(res_msg.stdout)
    assert data["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"


def test_statusline_writes_quota_readable_by_regista(temp_home, tmp_path, monkeypatch, capsys):
    cfg = build_test_config(tmp_path)
    cfg["fornitori"]["claude2"]["env"] = {"CLAUDE_CONFIG_DIR": str(temp_home / ".claude-2")}
    config_path = write_config(tmp_path / "config.json", cfg)
    monkeypatch.setenv("REGISTA_CONFIG", str(config_path))
    monkeypatch.delenv("REGISTA_FORNITORE_CLAUDE", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    regista = importlib.import_module("regista")
    statusline = importlib.import_module("statusline")
    monkeypatch.setattr(regista, "CONFIG", str(config_path))

    now = dt.datetime.now(dt.timezone.utc)
    reset_5h = int((now + dt.timedelta(hours=3)).timestamp())
    reset_wk = int((now + dt.timedelta(days=4)).timestamp())
    payload = {
        "model": {"id": "claude-opus", "display_name": "Opus"},
        "context_window": {
            "used_percentage": 22.5,
            "context_window_size": 200000,
            "total_input_tokens": 40000,
            "total_output_tokens": 5000,
        },
        "rate_limits": {
            "five_hour": {"used_percentage": 30.0, "resets_at": reset_5h},
            "seven_day": {"used_percentage": 42.5, "resets_at": reset_wk},
        },
    }

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    rc = statusline.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[Opus]" in out
    assert "5h 30%" in out
    assert "Wk 42%" in out or "Wk 43%" in out

    # Must be readable by regista._leggi_claude_quota
    quota = regista._leggi_claude_quota(cfg, "claude-principale")
    assert quota is not None
    assert quota["rimanente"] == pytest.approx(57.5)
    assert quota["usato_settimana"] == pytest.approx(42.5)
    assert quota["finestre"]["5h"]["rimanente"] == pytest.approx(70.0)
    assert quota["finestre"]["weekly"]["rimanente"] == pytest.approx(57.5)

    # Deduce second account from CLAUDE_CONFIG_DIR
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(temp_home / ".claude-2"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert statusline.main([]) == 0
    capsys.readouterr()
    quota2 = regista._leggi_claude_quota(cfg, "claude2")
    assert quota2 is not None
    assert quota2["usato_settimana"] == pytest.approx(42.5)

    # Override via REGISTA_FORNITORE_CLAUDE + --chain concatenation
    monkeypatch.setenv("REGISTA_FORNITORE_CLAUDE", "claude-principale")
    chain_cmd = f'"{sys.executable}" -c "import sys; print(\'USER-STATUS\')"'
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert statusline.main(["--chain", chain_cmd]) == 0
    chained_out = capsys.readouterr().out
    assert "USER-STATUS |" in chained_out
    assert "[Opus]" in chained_out


def test_browser_login_discovery_and_missing_message(temp_home, tmp_path, monkeypatch, capsys):
    bl = importlib.import_module("browser_login")

    # Missing Playwright Chromium -> exit 1 with install hint
    empty_cache = tmp_path / "empty-pw"
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(empty_cache))
    # Never look at the real host caches (Windows: %LOCALAPPDATA%/ms-playwright, Linux: $XDG_CACHE_HOME).
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    rc = bl.main(["--profile", "claude"])
    err = capsys.readouterr().err
    assert rc == 1
    assert "npx -y playwright install chromium" in err

    # Simulate Linux, macOS, and Windows caches and verify newest revision is picked
    linux_cache = tmp_path / "linux-pw"
    old_bin = linux_cache / "chromium-1100" / "chrome-linux" / "chrome"
    new_bin = linux_cache / "chromium-1200" / "chrome-linux" / "chrome"
    old_bin.parent.mkdir(parents=True)
    new_bin.parent.mkdir(parents=True)
    old_bin.write_text("", encoding="utf-8")
    new_bin.write_text("", encoding="utf-8")
    found_linux = bl.find_chromium(env={"PLAYWRIGHT_BROWSERS_PATH": str(linux_cache)}, platform="linux")
    assert found_linux == new_bin

    win_cache = tmp_path / "win-pw"
    win_exe = win_cache / "chromium-1205" / "chrome-win" / "chrome.exe"
    win_exe.parent.mkdir(parents=True)
    win_exe.write_text("", encoding="utf-8")
    found_win = bl.find_chromium(env={"PLAYWRIGHT_BROWSERS_PATH": str(win_cache)}, platform="win32")
    assert found_win == win_exe

    # Chrome for Testing layout (chrome-win64) in the default %LOCALAPPDATA%/ms-playwright cache.
    local_app = tmp_path / "win-localappdata"
    win64_exe = local_app / "ms-playwright" / "chromium-1300" / "chrome-win64" / "chrome.exe"
    win64_exe.parent.mkdir(parents=True)
    win64_exe.write_text("", encoding="utf-8")
    found_win64 = bl.find_chromium(
        env={"LOCALAPPDATA": str(local_app), "USERPROFILE": str(tmp_path / "nohome")}, platform="win32"
    )
    assert found_win64 == win64_exe

    mac_cache = tmp_path / "mac-pw"
    mac_app = mac_cache / "chromium-1210" / "chrome-mac-arm64" / "Google Chrome for Testing.app"
    mac_app.mkdir(parents=True)
    found_mac = bl.find_chromium(env={"PLAYWRIGHT_BROWSERS_PATH": str(mac_cache)}, platform="darwin")
    assert found_mac == mac_app

    # Profile dirs match ~/.cache/playwright-claudeberg[-agy|-codex]
    assert bl.profile_dir("claude") == temp_home / ".cache" / "playwright-claudeberg"
    assert bl.profile_dir("agy") == temp_home / ".cache" / "playwright-claudeberg-agy"
    assert bl.profile_dir("codex") == temp_home / ".cache" / "playwright-claudeberg-codex"

    # Dry-run with mocked cache prints command without launching
    if sys.platform == "darwin":
        host_cache = mac_cache
    elif sys.platform.startswith("win"):
        host_cache = win_cache
    else:
        host_cache = linux_cache
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(host_cache))
    rc_dry = bl.main(["--profile", "agy", "--dry-run", "https://example.com"])
    out_dry = capsys.readouterr().out
    assert rc_dry == 0
    assert "playwright-claudeberg-agy" in out_dry
    assert out_dry.split()[-1].strip("'\"") == "https://example.com"


def test_agent_templates_have_valid_frontmatter():
    for name, expected_model, expected_name in (
        ("worker.md", "sonnet", "worker"),
        ("worker-opus.md", "opus", "worker-opus"),
    ):
        path = REPO_ROOT / "templates" / "agents" / name
        text = path.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert f"name: {expected_name}\n" in text
        assert "description: " in text
        assert f"model: {expected_model}\n" in text
        assert "effort: low\n" in text
