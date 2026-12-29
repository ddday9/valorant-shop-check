"""Ошибки работы с Riot. `code` уходит в Mini App, `message` видит пользователь."""


class RiotError(Exception):
    code = "riot_error"
    message = "Riot вернул неожиданный ответ. Попробуйте позже."
    status = 502

    def __init__(self, detail: str = "", message: str | None = None):
        super().__init__(detail or message or self.message)
        if message:
            self.message = message


class LoginFailed(RiotError):
    code = "login_failed"
    message = "Не получилось войти. Откройте страницу входа Riot ещё раз и вставьте новую ссылку."
    status = 400


class LoginExpired(LoginFailed):
    code = "login_expired"
    message = "Время на подтверждение вышло. Начните вход ещё раз."


class SessionExpired(RiotError):
    code = "session_expired"
    message = "Riot завершил сессию. Войдите в аккаунт ещё раз."
    status = 409


class RegionUnknown(RiotError):
    code = "region_unknown"
    message = "Не удалось определить регион. Выберите его вручную."
    status = 409


class ShopNotFound(RiotError):
    code = "shop_not_found"
    message = "Магазин не найден. Проверьте регион и что в VALORANT заходили с этого аккаунта хотя бы раз."
    status = 404


class RiotUnavailable(RiotError):
    code = "riot_unavailable"
    message = "Серверы Riot сейчас не отвечают. Попробуйте через несколько минут."
    status = 503
