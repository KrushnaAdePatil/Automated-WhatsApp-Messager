"""Tests for Selenium, PyWhatKit, and Mock engines."""

import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from whatsapp_messenger.config import AppConfig
from whatsapp_messenger.engines import (
    EngineRegistry,
    MessagePayload,
    MockWhatsAppEngine,
    PermanentDeliveryError,
    PyWhatKitEngine,
    SeleniumWhatsAppEngine,
    TransientDeliveryError,
)


def test_pywhatkit_engine_text_image_and_group(monkeypatch, tmp_path: Path):
    calls: list[tuple[str, dict]] = []

    fake_pwk = types.SimpleNamespace(
        sendwhatmsg_instantly=lambda **kw: calls.append(("instantly", kw)),
        sendwhats_image=lambda **kw: calls.append(("image", kw)),
        sendwhatmsg_to_group_instantly=lambda **kw: calls.append(("group", kw)),
    )
    monkeypatch.setitem(sys.modules, "pywhatkit", fake_pwk)

    cfg = AppConfig(base_dir=tmp_path)
    engine = PyWhatKitEngine(cfg)

    res1 = engine.send(MessagePayload(target="+14155552671", message="Hello!"))
    assert res1.success and res1.engine == "pywhatkit"

    res2 = engine.send(MessagePayload(target="TeamGroupId", message="Standup!", is_group_chat=True))
    assert res2.success

    img = tmp_path / "banner.jpg"
    img.write_bytes(b"jpg-data")
    res3 = engine.send(
        MessagePayload(target="+14155552671", message="Promo", media_path=img, media_type="image")
    )
    assert res3.success

    assert [c[0] for c in calls] == ["instantly", "group", "image"]

    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF")
    with pytest.raises(PermanentDeliveryError, match="only supports image"):
        engine.send(MessagePayload(target="+14155552671", media_path=pdf, media_type="document"))


def test_selenium_engine_dispatches_text_and_media_with_mocked_driver(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, login_timeout_sec=2, action_timeout_sec=2)
    engine = SeleniumWhatsAppEngine(cfg)

    fake_driver = MagicMock()
    fake_driver.current_url = "https://web.whatsapp.com"
    body_el = MagicMock()
    body_el.text = ""
    compose_el = MagicMock()
    send_el = MagicMock()
    attach_el = MagicMock()
    file_input = MagicMock()
    file_input.get_attribute.return_value = "image/*,video/mp4"

    def find_elements(_by, selector):
        if selector == "#pane-side":
            return [MagicMock()]
        if "contenteditable='true'][data-tab='10'" in selector:
            return [compose_el]
        if selector == "input[type='file']":
            return [file_input]
        return []

    fake_driver.find_elements.side_effect = find_elements
    fake_driver.find_element.return_value = body_el

    engine._get_driver = lambda: fake_driver
    engine._find_clickable = lambda _drv, sels, _t: attach_el if "Attach" in sels[0] else send_el
    engine._find_first = lambda _drv, _sels, _t: compose_el

    res = engine.send(MessagePayload(target="+14155552671", message="Hello via Selenium"))
    assert res.success
    assert res.engine == "selenium"
    assert any("phone=14155552671" in str(c.args[0]) for c in fake_driver.get.call_args_list)

    # Media dispatch
    img = tmp_path / "photo.png"
    img.write_bytes(b"png")
    res_media = engine.send(
        MessagePayload(target="+14155552671", message="Check this", media_path=img, media_type="image")
    )
    assert res_media.success
    file_input.send_keys.assert_called_once_with(str(img.resolve()))


def test_selenium_detects_invalid_phone_number(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, login_timeout_sec=2, action_timeout_sec=1)
    engine = SeleniumWhatsAppEngine(cfg)

    fake_driver = MagicMock()
    fake_driver.current_url = "https://web.whatsapp.com"
    bad_body = MagicMock()
    bad_body.text = "Phone number shared via url is invalid."
    fake_driver.find_element.return_value = bad_body
    fake_driver.find_elements.side_effect = lambda _by, sel: [MagicMock()] if sel == "#pane-side" else []

    engine._get_driver = lambda: fake_driver

    with pytest.raises(PermanentDeliveryError, match="not registered"):
        engine.send(MessagePayload(target="+14155550000", message="Hi"))


def test_mock_engine_and_registry(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, default_engine="mock")
    reg = EngineRegistry(cfg)
    mock: MockWhatsAppEngine = reg.get("mock")  # type: ignore[assignment]
    mock.fail_transient("+14155552671", times=1)

    with pytest.raises(TransientDeliveryError):
        mock.send(MessagePayload(target="+14155552671", message="Attempt 1"))

    res = mock.send(MessagePayload(target="+14155552671", message="Attempt 2"))
    assert res.success
    assert len(mock.sent_payloads) == 1
