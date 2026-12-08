import httpx


class PlanError(Exception):
    def __init__(self, message, status=None, error_type=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.error_type = error_type


class InvalidRequest(PlanError):
    pass


class BudgetExceeded(PlanError):
    pass


class RateLimited(PlanError):
    def __init__(self, message, status=None, error_type=None, retry_after=None):
        super().__init__(message, status, error_type)
        self.retry_after = retry_after


class PlanTimeout(PlanError):
    pass


class ServerError(PlanError):
    pass


class PlanConnectionError(PlanError):
    pass


ERRORS_BY_STATUS = {402: BudgetExceeded, 422: InvalidRequest, 429: RateLimited, 504: PlanTimeout}


def read_error_body(response):
    try:
        error = response.json()["error"]
        return error.get("type"), error.get("message", "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, response.text[:300]


def read_retry_after(response):
    try:
        return float(response.headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


def error_from_response(response):
    status = response.status_code
    error_type, message = read_error_body(response)
    if status == 429:
        return RateLimited(message, status, error_type, read_retry_after(response))
    cls = ERRORS_BY_STATUS.get(status) or (ServerError if status >= 500 else PlanError)
    return cls(message, status, error_type)


def error_from_transport(exc):
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return PlanConnectionError(f"cannot reach the planner service: {exc!r}", error_type="connection_error")
    if isinstance(exc, httpx.TimeoutException):
        return PlanTimeout(f"no reply from the planner service in time: {exc!r}", error_type="client_timeout")
    return PlanConnectionError(f"connection to the planner service failed: {exc!r}", error_type="connection_error")
