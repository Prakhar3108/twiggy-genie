class Refusal(Exception):
    """A rule said no. `code` is for programs; `message` is written so an agent can pass it on."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.details}
