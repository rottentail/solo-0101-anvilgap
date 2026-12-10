class Problem(Exception):
    """An expected failure visible at the HTTP boundary."""

    def __init__(self, status, code, message, **details):
        super().__init__(message)
        self.status = status
        self.payload = {"error": code, "message": message, **details}


def integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise Problem(422, "invalid_integer", f"{label}须为 {low} 至 {high} 的整数。")
    return value
