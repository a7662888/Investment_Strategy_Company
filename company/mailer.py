# -*- coding: utf-8 -*-
"""寄信登入的共用處理：把 Gmail 密碼失效說清楚，暫時性斷線則重試。

Gmail 對失效的應用程式密碼先回 535 再立刻斷線；smtplib.login() 會接著在同一條已斷的連線
試下一種驗證，最後只丟出 "Connection unexpectedly closed"，看起來像網路問題
（實例 2026-10-27、2026-12-29）。這裡只用一種驗證方式，讓 535 原樣浮出來。
"""
from __future__ import annotations

import smtplib
import ssl
import time

HOST, PORT = "smtp.gmail.com", 465
HELP = ("Gmail 拒絕登入（535）：應用程式密碼已失效。請到 https://myaccount.google.com/apppasswords 產生新的，"
        "再更新 GitHub Secret SMTP_APP_PASSWORD。")


class MailAuthError(RuntimeError):
    """密碼失效；重試沒有用，需要業主更新密碼。"""


def connect(address: str, password: str, *, attempts: int = 3, wait: float = 20.0) -> smtplib.SMTP_SSL:
    """回傳已登入的連線（呼叫端用 with 關閉）。只重試登入前的斷線，不會造成重複寄信。"""
    error: Exception | None = None
    for i in range(attempts):
        if i:
            time.sleep(wait)
        smtp = None
        try:
            smtp = smtplib.SMTP_SSL(HOST, PORT, context=ssl.create_default_context(), timeout=30)
            smtp.ehlo_or_helo_if_needed()
            smtp.user, smtp.password = address, password
            code, _ = smtp.auth("PLAIN", smtp.auth_plain)
            if code in (235, 503):
                return smtp
            raise smtplib.SMTPAuthenticationError(code, b"")
        except smtplib.SMTPAuthenticationError as exc:
            if smtp:
                smtp.close()
            if 500 <= exc.smtp_code < 600:
                raise MailAuthError(HELP) from None
            error = exc
        except (smtplib.SMTPException, OSError) as exc:
            if smtp:
                smtp.close()
            error = exc
    raise RuntimeError(f"mail server unavailable: {type(error).__name__}")
