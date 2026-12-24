import logging
import os
import re
import secrets
from collections.abc import Mapping
from urllib.parse import parse_qs, urlparse

from .docmost import DocmostError

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
URL_PATTERN = re.compile(r"https?://", re.IGNORECASE)
DOMAIN_PATTERN = re.compile(r"(?:^|[^\w])(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.IGNORECASE)
TRUE_VALUES = {"1", "true", "yes", "on"}

logger = logging.getLogger(__name__)


class RegistrationError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "registration_failed",
        field: str | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.field = field


def _enabled(env: Mapping[str, str]) -> bool:
    return env.get("REGISTRATION_ENABLED", "").strip().lower() in TRUE_VALUES


def get_registration_config(env: Mapping[str, str] | None = None) -> dict:
    env = os.environ if env is None else env
    code = env.get("REGISTRATION_CODE", "").strip()
    return {"enabled": _enabled(env), "requiresCode": bool(code)}


def verify_registration_code(submitted: str, env: Mapping[str, str] | None = None) -> None:
    env = os.environ if env is None else env
    expected = env.get("REGISTRATION_CODE", "").strip()
    if not expected:
        return
    if not isinstance(submitted, str) or not secrets.compare_digest(
        submitted.strip().encode("utf-8"), expected.encode("utf-8")
    ):
        raise RegistrationError(
            "注册邀请码无效", 403, code="invalid_code", field="code"
        )


def _contains_url(value: str) -> bool:
    if URL_PATTERN.search(value):
        return True
    for token in value.split():
        if "@" in token:
            continue
        if DOMAIN_PATTERN.search(token):
            return True
    return False


def _validation_error(field: str, message: str) -> RegistrationError:
    return RegistrationError(message, 400, code="validation_failed", field=field)


def validate_registration_payload(payload: object) -> dict:
    if not isinstance(payload, Mapping):
        raise _validation_error("form", "注册信息格式不正确")

    raw_name = payload.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if len(name) < 2 or len(name) > 60:
        raise _validation_error("name", "姓名长度需为 2-60 个字符")
    if _contains_url(name):
        raise _validation_error("name", "姓名不能包含网址或域名")

    raw_email = payload.get("email")
    email = raw_email.strip().lower() if isinstance(raw_email, str) else ""
    if not email or len(email) > 254 or not EMAIL_PATTERN.match(email):
        raise _validation_error("email", "请输入有效的邮箱地址")

    password = payload.get("password")
    if not isinstance(password, str) or len(password) < 8 or len(password) > 70:
        raise _validation_error("password", "密码长度需为 8-70 个字符")

    confirm_password = payload.get("confirmPassword")
    if not isinstance(confirm_password, str) or not secrets.compare_digest(
        confirm_password.encode("utf-8"), password.encode("utf-8")
    ):
        raise _validation_error("confirmPassword", "两次输入的密码不一致")

    return {"name": name, "email": email, "password": password}


def _parse_invite_link(link: object, fallback_invitation_id: str) -> tuple[str, str]:
    if not isinstance(link, str) or not link.strip():
        raise RegistrationError("注册失败，请稍后重试", 502, code="registration_failed")
    parsed = urlparse(link.strip())
    token = (parse_qs(parsed.query).get("token") or [""])[0]
    parts = [part for part in parsed.path.split("/") if part]
    invitation_id = fallback_invitation_id
    if "invites" in parts:
        index = parts.index("invites")
        if index + 1 < len(parts):
            invitation_id = parts[index + 1]
    if not token or not invitation_id:
        raise RegistrationError("注册失败，请稍后重试", 502, code="registration_failed")
    return invitation_id, token


class RegistrationService:
    def __init__(self, docmost, env: Mapping[str, str] | None = None):
        self.docmost = docmost
        self._env_override = env
        self._admin_session = ""

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._env_override is None else self._env_override

    def config(self) -> dict:
        return get_registration_config(self._env())

    def _login(self, force: bool = False) -> str:
        if self._admin_session and not force:
            return self._admin_session
        env = self._env()
        email = env.get("DOCMOST_ADMIN_EMAIL", "").strip()
        password = env.get("DOCMOST_ADMIN_PASSWORD", "")
        if not email or not password:
            raise RegistrationError(
                "注册服务暂不可用，请稍后重试", 503, code="registration_unavailable"
            )
        try:
            session, _ = self.docmost.login(email, password)
        except Exception as exc:
            logger.warning(
                "registration admin login failed: %s", type(exc).__name__
            )
            raise RegistrationError(
                "注册服务暂不可用，请稍后重试", 503, code="registration_unavailable"
            ) from exc
        if not session:
            raise RegistrationError(
                "注册服务暂不可用，请稍后重试", 503, code="registration_unavailable"
            )
        self._admin_session = session
        return session

    def _upstream_error(self, exc: Exception) -> RegistrationError:
        logger.warning(
            "registration upstream error: status=%s type=%s",
            getattr(exc, "status_code", None),
            type(exc).__name__,
        )
        return RegistrationError(
            "注册服务暂不可用，请稍后重试", 502, code="registration_unavailable"
        )

    def _admin_call(self, method_name: str, *args, **kwargs):
        method = getattr(self.docmost, method_name)
        session = self._login()
        try:
            return method(*args, session_token=session, **kwargs)
        except DocmostError as exc:
            if exc.status_code != 401:
                raise self._upstream_error(exc) from exc
        session = self._login(force=True)
        try:
            return method(*args, session_token=session, **kwargs)
        except DocmostError as exc:
            raise self._upstream_error(exc) from exc

    def _cleanup_invitation(self, invitation_id: str) -> None:
        if not invitation_id:
            return
        try:
            self._admin_call("revoke_invitation", invitation_id)
        except Exception as exc:
            logger.warning(
                "registration invite cleanup failed: %s", type(exc).__name__
            )

    def _accept_error(self, exc: DocmostError) -> RegistrationError:
        if exc.status_code == 409:
            return RegistrationError(
                "该邮箱已注册，请直接登录或找回密码",
                409,
                code="email_exists",
                field="email",
            )
        if exc.status_code == 400:
            return RegistrationError(
                "注册失败，请检查填写信息或联系管理员",
                400,
                code="registration_failed",
            )
        logger.warning(
            "registration accept failed: status=%s", getattr(exc, "status_code", None)
        )
        return RegistrationError(
            "注册服务暂不可用，请稍后重试", 502, code="registration_unavailable"
        )

    def register(self, payload: object) -> dict:
        env = self._env()
        if not get_registration_config(env)["enabled"]:
            raise RegistrationError(
                "注册功能未开放", 403, code="registration_disabled"
            )
        submitted_code = payload.get("code") if isinstance(payload, Mapping) else ""
        verify_registration_code(
            submitted_code if isinstance(submitted_code, str) else "", env
        )
        fields = validate_registration_payload(payload)
        email = fields["email"]
        name = fields["name"]
        password = fields["password"]

        if self._admin_call("find_member_by_email", email):
            raise RegistrationError(
                "该邮箱已注册，请直接登录或找回密码",
                409,
                code="email_exists",
                field="email",
            )

        invitation_id = ""
        try:
            self._admin_call("invite_user", email, role="member", group_ids=[])
            invitation = self._admin_call("find_invitation_by_email", email)
            if not invitation:
                if self._admin_call("find_member_by_email", email):
                    raise RegistrationError(
                        "该邮箱已注册，请直接登录或找回密码",
                        409,
                        code="email_exists",
                        field="email",
                    )
                raise RegistrationError(
                    "注册失败，请稍后重试", 502, code="registration_failed"
                )
            invitation_id = str(invitation.get("id") or "")
            if not invitation_id:
                raise RegistrationError(
                    "注册失败，请稍后重试", 502, code="registration_failed"
                )
            link_body = self._admin_call("get_invite_link", invitation_id)
            link = link_body.get("inviteLink") if isinstance(link_body, dict) else ""
            parsed_id, token = _parse_invite_link(link, invitation_id)
            invitation_id = parsed_id or invitation_id

            try:
                result = self.docmost.accept_invitation(
                    invitation_id, name, password, token
                )
            except DocmostError as exc:
                raise self._accept_error(exc) from exc
            except Exception as exc:
                logger.warning(
                    "registration accept failed: %s", type(exc).__name__
                )
                raise RegistrationError(
                    "注册服务暂不可用，请稍后重试",
                    502,
                    code="registration_unavailable",
                ) from exc

            requires_login = (
                bool(result.get("requiresLogin")) if isinstance(result, dict) else False
            )
            return {"ok": True, "email": email, "requiresLogin": requires_login}
        except RegistrationError:
            self._cleanup_invitation(invitation_id)
            raise
        except Exception as exc:
            logger.warning("registration failed: %s", type(exc).__name__)
            self._cleanup_invitation(invitation_id)
            raise RegistrationError(
                "注册失败，请稍后重试", 502, code="registration_failed"
            ) from exc
