from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clients.cookies import OilChemCookiesManager


class _DummyResponse:
    def __init__(
        self,
        text: str,
        status_code: int = 200,
        url: str = "https://www.oilchem.net/a.html",
    ):
        self.text = text
        self.status_code = status_code
        self.url = url
        self.encoding = "utf-8"


def test_validate_session_rejects_waf_block_page(capsys) -> None:
    manager = OilChemCookiesManager("unused.json")
    manager.session.get = lambda *args, **kwargs: _DummyResponse(
        "您的请求可能存在威胁，已被拦截！EventID: abc123"
    )

    assert manager.validate_session() is False

    captured = capsys.readouterr()
    assert "访问被拦截" in captured.out


def test_validate_session_rejects_login_redirect(capsys) -> None:
    manager = OilChemCookiesManager("unused.json")
    manager.session.get = lambda *args, **kwargs: _DummyResponse(
        "<html><title>会员登录</title>请登录</html>",
        url="https://passport.oilchem.net/member/login/login",
    )

    assert manager.validate_session() is False

    captured = capsys.readouterr()
    assert "登录页" in captured.out


def test_validate_session_rejects_http_error(capsys) -> None:
    manager = OilChemCookiesManager("unused.json")
    manager.session.get = lambda *args, **kwargs: _DummyResponse(
        "Forbidden",
        status_code=403,
        url="https://www.oilchem.net/a.html",
    )

    assert manager.validate_session() is False

    captured = capsys.readouterr()
    assert "HTTP 403" in captured.out
