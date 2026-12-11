"""Selenium WebDriver WhatsApp Web engine with persistent session & media support."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..config import AppConfig
from ..validators import detect_media_type
from .base import (
    MessagePayload,
    PermanentDeliveryError,
    SendResult,
    TransientDeliveryError,
    WhatsAppEngine,
)

logger = logging.getLogger(__name__)


class SeleniumWhatsAppEngine(WhatsAppEngine):
    """Automates WhatsApp Web via Chrome WebDriver with persistent QR login."""

    name = "selenium"

    # Multi-selector fallbacks accommodate WhatsApp Web DOM updates across versions.
    _SIDE_PANE_SELECTORS = (
        "#pane-side",
        "div[aria-label='Chat list']",
        "div[data-testid='chat-list']",
    )
    _QR_SELECTORS = (
        "canvas[aria-label*='Scan']",
        "div[data-ref]",
        "canvas",
    )
    _SEARCH_BOX_SELECTORS = (
        "div[contenteditable='true'][data-tab='3']",
        "div[role='textbox'][aria-label='Search input textbox']",
        "div[aria-label='Search']",
    )
    _COMPOSE_BOX_SELECTORS = (
        "div[contenteditable='true'][data-tab='10']",
        "footer div[contenteditable='true'][role='textbox']",
        "div[aria-label='Type a message']",
    )
    _SEND_BTN_SELECTORS = (
        "button[aria-label='Send']",
        "span[data-icon='send']",
        "div[aria-label='Send']",
    )
    _ATTACH_BTN_SELECTORS = (
        "button[title='Attach']",
        "button[aria-label='Attach']",
        "div[title='Attach']",
        "span[data-icon='plus']",
        "span[data-icon='clip']",
    )
    _CAPTION_BOX_SELECTORS = (
        "div[contenteditable='true'][aria-label='Add a caption']",
        "div[contenteditable='true'][data-tab='10']",
        "div[role='textbox'][aria-placeholder*='caption']",
    )

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._driver: Any = None

    def _create_driver(self) -> Any:
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.chrome.service import Service
            from webdriver_manager.chrome import ChromeDriverManager
        except ImportError as exc:
            raise PermanentDeliveryError(
                "Selenium dependencies are missing. Install selenium and webdriver-manager."
            ) from exc

        self.config.ensure_directories()
        options = Options()
        options.add_argument(f"--user-data-dir={self.config.chrome_profile_dir}")
        options.add_argument("--profile-directory=Default")
        options.add_argument("--disable-notifications")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--start-maximized")
        if self.config.headless:
            options.add_argument("--headless=new")

        try:
            service = Service(ChromeDriverManager().install())
            driver = webdriver.Chrome(service=service, options=options)
            driver.set_page_load_timeout(max(30, self.config.login_timeout_sec))
            return driver
        except Exception as exc:
            raise TransientDeliveryError(
                f"Failed to launch Chrome WebDriver: {exc}"
            ) from exc

    def _get_driver(self) -> Any:
        if self._driver is None:
            self._driver = self._create_driver()
        else:
            try:
                _ = self._driver.current_url
            except Exception:
                self._driver = self._create_driver()
        return self._driver

    def _find_first(self, driver: Any, selectors: tuple[str, ...], timeout: float) -> Any:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            for css in selectors:
                try:
                    el = WebDriverWait(driver, 1.0).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, css))
                    )
                    if el is not None:
                        return el
                except Exception as exc:
                    last_err = exc
            time.sleep(0.25)
        raise TransientDeliveryError(
            f"Timed out waiting for WhatsApp Web element ({selectors[0]}): {last_err}"
        )

    def _find_clickable(self, driver: Any, selectors: tuple[str, ...], timeout: float) -> Any:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            for css in selectors:
                try:
                    el = WebDriverWait(driver, 1.0).until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, css))
                    )
                    if el is not None:
                        return el
                except Exception as exc:
                    last_err = exc
            time.sleep(0.25)
        raise TransientDeliveryError(
            f"Timed out waiting for clickable WhatsApp element ({selectors[0]}): {last_err}"
        )

    def ensure_logged_in(self) -> None:
        """Open WhatsApp Web and wait until the authenticated chat list appears."""
        driver = self._get_driver()
        if "web.whatsapp.com" not in (driver.current_url or ""):
            driver.get("https://web.whatsapp.com")

        deadline = time.monotonic() + self.config.login_timeout_sec
        qr_logged = False
        from selenium.webdriver.common.by import By

        while time.monotonic() < deadline:
            for css in self._SIDE_PANE_SELECTORS:
                if driver.find_elements(By.CSS_SELECTOR, css):
                    return
            if not qr_logged:
                for qr_css in self._QR_SELECTORS:
                    if driver.find_elements(By.CSS_SELECTOR, qr_css):
                        logger.info(
                            "WhatsApp Web QR code detected. Please scan it in the Chrome window."
                        )
                        qr_logged = True
                        break
            time.sleep(1.0)

        raise TransientDeliveryError(
            "Timed out waiting for WhatsApp Web login. Scan the QR code in Chrome and retry."
        )

    def _type_multiline(self, element: Any, text: str) -> None:
        from selenium.webdriver.common.keys import Keys

        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if line:
                element.send_keys(line)
            if idx < len(lines) - 1:
                element.send_keys(Keys.SHIFT, Keys.ENTER)

    def _open_chat_by_phone(self, driver: Any, phone: str, prefill_text: str = "") -> None:
        from selenium.webdriver.common.by import By

        digits = "".join(ch for ch in phone if ch.isdigit())
        if not digits:
            raise PermanentDeliveryError(f"Invalid phone target: {phone}")

        url = f"https://web.whatsapp.com/send?phone={digits}"
        if prefill_text:
            url += f"&text={quote(prefill_text)}"

        driver.get(url)

        deadline = time.monotonic() + self.config.action_timeout_sec
        while time.monotonic() < deadline:
            page_text = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
            if "phone number shared via url is invalid" in page_text:
                raise PermanentDeliveryError(
                    f"WhatsApp reports phone number '{phone}' is not registered on WhatsApp."
                )
            for css in self._COMPOSE_BOX_SELECTORS:
                if driver.find_elements(By.CSS_SELECTOR, css):
                    return
            time.sleep(0.5)

        raise TransientDeliveryError(f"Timed out opening WhatsApp chat for {phone}.")

    def _open_chat_by_search(self, driver: Any, title: str) -> None:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys

        self.ensure_logged_in()
        search_box = self._find_clickable(
            driver, self._SEARCH_BOX_SELECTORS, self.config.action_timeout_sec
        )
        search_box.click()
        search_box.send_keys(Keys.CONTROL, "a")
        search_box.send_keys(Keys.BACKSPACE)
        search_box.send_keys(title)
        time.sleep(1.5)

        xpath = f"//span[@title={self._xpath_literal(title)}]"
        matches = driver.find_elements(By.XPATH, xpath)
        if not matches:
            # Fallback to partial case-insensitive match inside side pane
            matches = driver.find_elements(
                By.XPATH,
                f"//div[@id='pane-side']//span[contains(translate(@title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), {self._xpath_literal(title.lower())})]",
            )
        if not matches:
            raise PermanentDeliveryError(
                f"Could not find WhatsApp chat or group named '{title}'."
            )
        matches[0].click()
        self._find_first(driver, self._COMPOSE_BOX_SELECTORS, self.config.action_timeout_sec)

    @staticmethod
    def _xpath_literal(value: str) -> str:
        if "'" not in value:
            return f"'{value}'"
        parts = value.split("'")
        return "concat(" + ", \"'\", ".join(f"'{p}'" for p in parts) + ")"

    def _attach_and_send_media(
        self, driver: Any, media_path: Path, media_type: str, caption: str
    ) -> None:
        from selenium.webdriver.common.by import By

        attach_btn = self._find_clickable(
            driver, self._ATTACH_BTN_SELECTORS, self.config.action_timeout_sec
        )
        attach_btn.click()
        time.sleep(0.6)

        file_inputs = driver.find_elements(By.CSS_SELECTOR, "input[type='file']")
        if not file_inputs:
            raise TransientDeliveryError("WhatsApp Web file upload input did not appear.")

        selected_input = None
        if media_type in {"image", "video"}:
            for inp in file_inputs:
                accept = (inp.get_attribute("accept") or "").lower()
                if "image" in accept or "video" in accept:
                    selected_input = inp
                    break
        if selected_input is None:
            for inp in file_inputs:
                accept = (inp.get_attribute("accept") or "").lower()
                if accept == "*" or ("image" not in accept and "video" not in accept):
                    selected_input = inp
                    break
        if selected_input is None:
            selected_input = file_inputs[0]

        selected_input.send_keys(str(media_path.resolve()))
        time.sleep(1.5)

        if caption:
            try:
                caption_box = self._find_first(driver, self._CAPTION_BOX_SELECTORS, 6.0)
                caption_box.click()
                self._type_multiline(caption_box, caption)
            except TransientDeliveryError:
                logger.warning("Caption box not found; sending media without caption text.")

        send_btn = self._find_clickable(
            driver, self._SEND_BTN_SELECTORS, self.config.action_timeout_sec
        )
        send_btn.click()
        time.sleep(2.0)

    def _send_text_message(self, driver: Any, text: str, already_prefilled: bool) -> None:
        from selenium.webdriver.common.keys import Keys

        compose = self._find_clickable(
            driver, self._COMPOSE_BOX_SELECTORS, self.config.action_timeout_sec
        )
        if not already_prefilled and text:
            compose.click()
            self._type_multiline(compose, text)
            time.sleep(0.4)

        try:
            send_btn = self._find_clickable(driver, self._SEND_BTN_SELECTORS, 5.0)
            send_btn.click()
        except TransientDeliveryError:
            compose.send_keys(Keys.ENTER)
        time.sleep(1.2)

    def send(self, payload: MessagePayload) -> SendResult:
        with self._lock:
            driver = self._get_driver()
            self.ensure_logged_in()

            has_media = payload.media_path is not None
            media_type = payload.media_type
            if has_media and not media_type:
                media_type = detect_media_type(payload.media_path)  # type: ignore[arg-type]

            if payload.is_group_chat or not payload.target.lstrip("+").isdigit():
                self._open_chat_by_search(driver, payload.target)
                prefilled = False
            else:
                prefill = payload.message if (not has_media and "\n" not in payload.message) else ""
                self._open_chat_by_phone(driver, payload.target, prefill_text=prefill)
                prefilled = bool(prefill)

            if has_media:
                self._attach_and_send_media(
                    driver,
                    payload.media_path,  # type: ignore[arg-type]
                    media_type,
                    payload.message,
                )
            elif payload.message:
                self._send_text_message(driver, payload.message, already_prefilled=prefilled)
            else:
                raise PermanentDeliveryError("Cannot send an empty message without media.")

            return SendResult(
                success=True,
                engine=self.name,
                target=payload.target,
                details="Dispatched via Selenium WhatsApp Web",
            )

    def health_check(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "ready": True,
            "profile_dir": str(self.config.chrome_profile_dir),
            "headless": self.config.headless,
            "active_session": self._driver is not None,
        }

    def close(self) -> None:
        with self._lock:
            if self._driver is not None:
                try:
                    self._driver.quit()
                except Exception:
                    pass
                self._driver = None
